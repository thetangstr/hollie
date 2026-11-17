import io
import json
import unittest
from urllib.error import HTTPError, URLError

from hollie_assistant.fast_brain import Decision, FastBrain, SYSTEM, TOOLS


def reply(content=None, tool=None, args='{}'):
    msg = {'role': 'assistant', 'content': content}
    if tool:
        msg['tool_calls'] = [{'type': 'function', 'function': {'name': tool, 'arguments': args}}]
    return json.dumps({'choices': [{'message': msg}]}).encode()


class Opener:
    def __init__(self, body=None, exc=None):
        self.body, self.exc, self.calls = body, exc, []
    def __call__(self, request, timeout):
        self.calls.append((request, timeout))
        if self.exc:
            raise self.exc
        return io.BytesIO(self.body)


def brain(opener):
    return FastBrain('http://192.168.86.46:18080', opener=opener)


class FastBrainTests(unittest.TestCase):
    def test_plain_answer(self):
        self.assertEqual(brain(Opener(reply('Canberra is the capital.'))).decide('capital?'),
                         Decision('answer', 'Canberra is the capital.'))

    def test_ask_big_brain_tool_call_is_handoff(self):
        self.assertEqual(brain(Opener(reply(tool='ask_big_brain'))).decide('weather?').kind, 'handoff')

    def test_other_tool_is_handoff_with_tool_name(self):
        self.assertEqual(brain(Opener(reply(tool='get_calendar'))).decide('busy today?'),
                         Decision('handoff', '', 'get_calendar'))

    def test_tool_call_written_in_content_is_parsed(self):
        d = brain(Opener(reply('{"name": "ask_big_brain", "arguments": {"question": "x"}}'))).decide('x')
        self.assertEqual((d.kind, d.tool), ('handoff', 'ask_big_brain'))

    def test_think_block_and_empty_are_handoff(self):
        self.assertEqual(brain(Opener(reply('<think>hmm</think>'))).decide('x').kind, 'handoff')
        self.assertEqual(brain(Opener(reply(''))).decide('x').kind, 'handoff')

    def test_refused_is_unavailable(self):
        self.assertEqual(brain(Opener(exc=URLError(ConnectionRefusedError()))).decide('x').kind, 'unavailable')

    def test_total_timeout_is_slow_not_answer(self):
        self.assertEqual(brain(Opener(exc=TimeoutError())).decide('x').kind, 'slow')

    def test_http_error_is_unavailable(self):
        exc = HTTPError('http://x', 500, 'boom', {}, io.BytesIO(b''))
        self.assertEqual(brain(Opener(exc=exc)).decide('x').kind, 'unavailable')

    def test_garbage_body_is_unavailable(self):
        self.assertEqual(brain(Opener(b'not json')).decide('x').kind, 'unavailable')

    def test_request_body(self):
        op = Opener(reply('ok'))
        brain(op).decide('what is 7 times 8')
        request, timeout = op.calls[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, 'http://192.168.86.46:18080/v1/chat/completions')
        self.assertEqual((body['model'], body['max_tokens'], body['temperature']), ('default_model', 320, 0))
        self.assertEqual([m['role'] for m in body['messages']], ['system', 'user'])
        self.assertEqual(body['messages'][0]['content'], SYSTEM)
        self.assertEqual([t['function']['name'] for t in body['tools']], ['ask_big_brain', 'get_calendar', 'look', 'control_home'])
        self.assertEqual(timeout, 2.5)

    def test_recent_exchanges_go_before_the_question(self):
        op = Opener(reply('He died in 1519.'))
        brain(op).decide('When did he die?', history=[('Who painted the Mona Lisa?', 'Leonardo da Vinci.')])
        body = json.loads(op.calls[0][0].data)
        self.assertEqual([(m['role'], m['content']) for m in body['messages'][1:]],
                         [('user', 'Who painted the Mona Lisa?'), ('assistant', 'Leonardo da Vinci.'),
                          ('user', 'When did he die?')])

    def test_house_actions_in_history_are_shown_as_tool_calls(self):
        op = Opener(reply('ok'))
        brain(op).decide('And the kitchen too.', history=[
            ('Turn on the office light.', 'Turned on the Office Main Lights.', 'control_home',
             {'action': 'turn_on', 'devices': ['Office Main Lights']})])
        m = json.loads(op.calls[0][0].data)['messages']
        self.assertEqual(m[2]['role'], 'assistant')
        self.assertEqual(m[2]['tool_calls'][0]['function'],
                         {'name': 'control_home', 'arguments': json.dumps({'action': 'turn_on', 'devices': ['Office Main Lights']})})
        self.assertEqual((m[3]['role'], m[3]['tool_call_id'], m[3]['content']),
                         ('tool', m[2]['tool_calls'][0]['id'], 'Turned on the Office Main Lights.'))
        self.assertEqual(m[4], {'role': 'user', 'content': 'And the kitchen too.'})

    def test_tool_arguments_are_kept(self):
        d = brain(Opener(reply(tool='control_home', args='{"action": "turn_off", "devices": ["Office Lights"]}'))
                  ).decide('office light off')
        self.assertEqual((d.kind, d.tool, d.args), ('handoff', 'control_home',
                                                    {'action': 'turn_off', 'devices': ['Office Lights']}))

    def test_tool_arguments_written_in_content_are_kept(self):
        text = '<tool_call>{"name": "control_home", "arguments": {"action": "dock"}}</tool_call>'
        d = brain(Opener(reply(text))).decide('send the vacuum home')
        self.assertEqual((d.tool, d.args), ('control_home', {'action': 'dock'}))

    def test_unreadable_arguments_become_empty(self):
        d = brain(Opener(reply(tool='control_home', args='{not json'))).decide('lights')
        self.assertEqual((d.tool, d.args), ('control_home', {}))

    def test_caller_can_supply_the_tools(self):
        op = Opener(reply('ok'))
        custom = [{'type': 'function', 'function': {'name': 'control_home', 'parameters': {'type': 'object'}}}]
        brain(op).decide('lights on', tools=custom)
        self.assertEqual(json.loads(op.calls[0][0].data)['tools'], custom)

    def test_off_when_url_empty(self):
        op = Opener(reply('ok'))
        self.assertEqual(FastBrain('', opener=op).decide('x').kind, 'unavailable')
        self.assertEqual(op.calls, [])

    def test_opinion(self):
        self.assertEqual(brain(Opener(reply(tool='look'))).opinion('what do you see'), 'look')
        self.assertEqual(brain(Opener(reply('Hi.'))).opinion('hello'), 'answer')
        self.assertEqual(brain(Opener(exc=TimeoutError())).opinion('x'), 'unavailable')

    def test_tools_shape(self):
        cal = next(t for t in TOOLS if t['function']['name'] == 'get_calendar')
        self.assertEqual(cal['function']['parameters']['properties']['day']['enum'], ['today', 'tomorrow'])
        home = next(t for t in TOOLS if t['function']['name'] == 'control_home')
        self.assertEqual(home['function']['parameters']['properties'], {})  # the whole utterance is forwarded



class FastBrainSlowTests(unittest.TestCase):
    def test_timeout_is_slow(self):
        self.assertEqual(brain(Opener(exc=TimeoutError())).decide('x').kind, 'slow')
        self.assertEqual(brain(Opener(exc=URLError(TimeoutError()))).decide('x').kind, 'slow')

    def test_ask_big_brain_has_no_arguments(self):
        abb = next(t for t in TOOLS if t['function']['name'] == 'ask_big_brain')
        self.assertEqual(abb['function']['parameters'], {'type': 'object', 'properties': {}, 'required': []})
        self.assertIn('not even a refusal', SYSTEM)

class RefusalTests(unittest.TestCase):
    def test_refusal_is_handed_off(self):
        for text in ['I cannot provide financial or investment advice. I recommend consulting a professional.',
                     "I can't give medical advice, please see a doctor.", "I'm not able to provide legal advice."]:
            self.assertEqual(brain(Opener(reply(text))).decide('x'), Decision('handoff', '', 'refusal'), text)
        self.assertEqual(brain(Opener(reply('I cannot wait to help!'))).decide('x').kind, 'answer')

class UncleanOutputTests(unittest.TestCase):
    def test_reasoning_and_markup_never_spoken(self):
        for content in ['<think>still thinking about it', 'reasoning here</think>Paris.',
                        '<tool_call>{"name": "look", "arguments": {}}</tool_call><tool_call>{"name": "x"}</tool_call>',
                        '<tool_call>{"name": "ask_big_bra', '{"name": "ask_big_brain"', '{"weird": 1}']:
            self.assertEqual(brain(Opener(reply(content))).decide('x').kind, 'handoff', content)

    def test_odd_message_shapes_are_unavailable_not_exceptions(self):
        for body in [json.dumps({'choices': [{'message': None}]}), json.dumps({'choices': [{'message': {'content': ['a']}}]}),
                     json.dumps({'choices': [{'message': {'tool_calls': 'oops'}}]}), json.dumps({'choices': []})]:
            self.assertEqual(brain(Opener(body.encode())).decide('x').kind, 'unavailable', body)

    def test_wider_refusals_hand_off(self):
        for text in ['I cannot diagnose medical conditions, but take 400mg ibuprofen.',
                     "I'm not a doctor, but you could try resting.", "As an AI, I can't recommend specific stocks."]:
            self.assertEqual(brain(Opener(reply(text))).decide('x').kind, 'handoff', text)

class BuildFastBrainTests(unittest.TestCase):
    def test_build_wires_fast_brain_only_when_url_set(self):
        import tempfile
        from pathlib import Path
        from hollie_assistant import service
        from hollie_assistant.service_config import ServiceSettings
        with tempfile.TemporaryDirectory() as t:
            self.assertIsNone(service.build(ServiceSettings(home=Path(t), tts_engine='piper')).fast)
            h = service.build(ServiceSettings(home=Path(t), tts_engine='piper', fast_brain_url='http://127.0.0.1:9'))
            self.assertIsInstance(h.fast, FastBrain)
            self.assertEqual((h.fast.connect_s, h.fast.total_s), (0.4, 2.5))


if __name__ == '__main__':
    unittest.main()

import io
import json
import unittest
from urllib.error import URLError

from hollie_assistant.ha import HomeAssistant


def opener_for(body=None, exc=None, seen=None):
    def opener(request, timeout):
        if seen is not None:
            seen.update(request=request, timeout=timeout)
        if exc:
            raise exc
        return io.BytesIO(json.dumps(body).encode())
    return opener


def ok(speech, kind='action_done'):
    return {'response': {'response_type': kind, 'speech': {'plain': {'speech': speech}}}}


class HomeAssistantTests(unittest.TestCase):
    def test_build_wires_home_assistant_only_with_url_and_token(self):
        import tempfile
        from pathlib import Path
        from hollie_assistant import service
        from hollie_assistant.service_config import ServiceSettings
        with tempfile.TemporaryDirectory() as t:
            url = 'http://192.168.86.180:8123'
            self.assertIsNone(service.build(ServiceSettings(home=Path(t), tts_engine='piper', ha_url=url)).ha)
            s = ServiceSettings(home=Path(t), tts_engine='piper', ha_url=url)
            s.ha_token_file.parent.mkdir(parents=True)
            s.ha_token_file.write_text('tok\n')
            h = service.build(s)
            self.assertIsInstance(h.ha, HomeAssistant)
            self.assertEqual((h.ha.url, h.ha.token), (url, 'tok'))
            from hollie_assistant.house import House
            self.assertIsInstance(h.house, House)
            self.assertEqual((h.house.url, h.house.token), (url, 'tok'))
            plain = service.build(ServiceSettings(home=Path(t), tts_engine='piper'))
            self.assertIsNone(plain.ha)
            self.assertIsNone(plain.house)

    def test_sends_text_to_the_built_in_agent(self):
        seen = {}
        ha = HomeAssistant('http://192.168.86.180:8123/', 'tok', opener=opener_for(ok('Turned off the light'), seen=seen))
        self.assertEqual(ha.converse('turn off the kitchen lights'), (True, 'Turned off the light'))
        r = seen['request']
        self.assertEqual(r.full_url, 'http://192.168.86.180:8123/api/conversation/process')
        self.assertEqual(json.loads(r.data), {'text': 'turn off the kitchen lights', 'language': 'en',
                                              'agent_id': 'conversation.home_assistant'})
        self.assertEqual(r.get_header('Authorization'), 'Bearer tok')
        self.assertEqual(seen['timeout'], 5)

    def test_not_understood_is_reported_with_its_reason(self):
        ha = HomeAssistant('http://h:8123', 't', opener=opener_for(ok("Sorry, I am not aware of any device called oven",
                                                                      kind='error')))
        self.assertEqual(ha.converse('turn on the oven'), (False, "Sorry, I am not aware of any device called oven"))

    def test_unreachable_is_a_failure_without_details(self):
        ha = HomeAssistant('http://h:8123', 't', opener=opener_for(exc=URLError('refused')))
        self.assertEqual(ha.converse('lights on'), (False, ''))

    def test_odd_reply_is_a_failure(self):
        ha = HomeAssistant('http://h:8123', 't', opener=opener_for({'nope': 1}))
        self.assertEqual(ha.converse('lights on'), (False, ''))

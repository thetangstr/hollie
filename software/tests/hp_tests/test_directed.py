import json
import unittest

from pipecat.frames.frames import TranscriptionFrame, TTSSpeakFrame
from pipecat.tests.utils import run_test

from hollie_pipecat.directed import DirectedGate, judge, studio_classifier


def never(text, previous):
    raise AssertionError('classify should not be called')


class JudgeTests(unittest.TestCase):
    def j(self, text, follow_up, classify=never, nsp=0.1, alp=-0.3, previous=None):
        return judge(text, follow_up, nsp, alp, previous, classify)

    def test_woken_answer(self):
        self.assertEqual(self.j('Whales.', False), 'answer')

    def test_woken_fragment_asks(self):
        for text in ('Um...', 'uh', 'Yeah, so...', '嗯'):
            self.assertEqual(self.j(text, False), 'ask', text)

    def test_follow_up_not_directed(self):
        self.assertEqual(self.j('Bye-bye.', True, lambda t, p: False), 'silent')

    def test_follow_up_directed(self):
        seen = []

        def classify(text, previous):
            seen.append(previous)
            return True
        prev = ("What's on today?", 'Soccer at four.')
        self.assertEqual(self.j('And tomorrow?', True, classify, previous=prev), 'answer')
        self.assertEqual(seen, [prev])

    def test_follow_up_stt_noise(self):
        self.assertEqual(self.j('Thank you.', True), 'silent')

    def test_follow_up_low_confidence(self):
        self.assertEqual(self.j('Mom?', True, nsp=0.7), 'silent')
        self.assertEqual(self.j('Mom?', True, alp=-1.2), 'silent')

    def test_follow_up_classify_fails(self):
        def boom(text, previous):
            raise TimeoutError
        self.assertEqual(self.j('Is it raining?', True, boom), 'silent')

    def test_follow_up_by_name_is_for_her(self):
        # the wake-word model can miss a second "Hey Hollie"; the name in the transcript still counts
        for text in ('Hey Holly, what are the biggest cities in China?', 'Hollie, and tomorrow?', 'OK Holly stop the timer'):
            self.assertEqual(self.j(text, True), 'answer', text)

    def test_follow_up_name_alone_asks(self):
        for text in ('Hey Hollie.', 'Holly?', 'Hey Holly, um...'):
            self.assertEqual(self.j(text, True), 'ask', text)

    def test_talk_about_someone_called_holly_is_not_for_her(self):
        for text in ("Holly's mum is picking them up at three.", 'Holly said she would call back.'):
            self.assertEqual(self.j(text, True, lambda t, p: False), 'silent', text)

    def test_follow_up_name_inside_is_not_enough(self):
        self.assertEqual(self.j('I told Holly already.', True, lambda t, p: False), 'silent')

    def test_follow_up_empty(self):
        self.assertEqual(self.j('  ', True), 'silent')


class GateTests(unittest.IsolatedAsyncioTestCase):
    async def test_silent_transcripts_are_dropped(self):
        gate = DirectedGate(follow_up=lambda: True, classify=lambda t, p: False, last_exchange=lambda: None)
        down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame('Bye-bye.', '', '')])
        self.assertFalse(any(isinstance(f, TranscriptionFrame) for f in down))
        self.assertEqual(gate.last_verdict, 'silent')

    async def test_verdict_reported(self):
        seen = []
        gate = DirectedGate(follow_up=lambda: True, classify=lambda t, p: False, last_exchange=lambda: None)
        gate.on_verdict = lambda verdict, text: seen.append((verdict, text))
        await run_test(gate, frames_to_send=[TranscriptionFrame('Bye-bye.', '', '')])
        self.assertEqual(seen, [('silent', 'Bye-bye.')])

    async def test_fragment_gets_yes(self):
        gate = DirectedGate(follow_up=lambda: False, classify=never, last_exchange=lambda: None)
        down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame('Um...', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['Yes?'])
        self.assertFalse(any(isinstance(f, TranscriptionFrame) for f in down))

    async def test_answer_passes(self):
        gate = DirectedGate(follow_up=lambda: False, classify=never, last_exchange=lambda: None)
        down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame('Whales.', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['Whales.'])

    async def test_stop_always_passes_in_follow_up(self):  # review: the classifier could swallow "stop"
        for text in ('Stop.', '停', 'Hollie, stop talking'):
            gate = DirectedGate(follow_up=lambda: True, classify=never, last_exchange=lambda: None)
            holds = []
            gate.on_verdict = lambda verdict, t: holds.append(verdict)
            down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame(text, '', '')])
            self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], [text])
            self.assertEqual(holds, [])  # nothing will be spoken: the room must not be held

    async def test_while_she_speaks_only_stop_gets_through(self):
        from pipecat.frames.frames import BotStartedSpeakingFrame, BotStoppedSpeakingFrame
        gate = DirectedGate(follow_up=lambda: False, classify=never, last_exchange=lambda: None)
        seen = []
        gate.on_verdict = lambda verdict, t: seen.append(t)
        from pipecat.tests.utils import SleepFrame
        frames = [BotStartedSpeakingFrame(), TranscriptionFrame('yeah', '', ''),
                  TranscriptionFrame('set a timer for an hour', '', ''), TranscriptionFrame('stop', '', ''),
                  BotStoppedSpeakingFrame(), TranscriptionFrame('Whales.', '', '')]
        down, _ = await run_test(gate, frames_to_send=[x for f in frames for x in (f, SleepFrame(sleep=0.02))])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['stop', 'Whales.'])
        self.assertFalse([f for f in down if isinstance(f, TTSSpeakFrame)])  # no "Yes?" to an overheard "yeah"
        self.assertEqual(seen, ['Whales.'])

    async def test_turn_remembers_whether_it_was_woken(self):  # review: tools read the live flag, which can change
        live = [True]
        gate = DirectedGate(follow_up=lambda: live[0], classify=lambda t, p: True, last_exchange=lambda: None)
        await run_test(gate, frames_to_send=[TranscriptionFrame('Turn the heat up.', '', '')])
        live[0] = False  # someone says the wake word while the model is thinking
        self.assertTrue(gate.turn_follow_up)


class ClassifierTests(unittest.TestCase):
    def test_asks_studio_yes_no(self):
        sent = {}

        class Reply:
            def __init__(self, text): self.body = json.dumps({'choices': [{'message': {'content': text}}]}).encode()
            def __enter__(self): import io; return io.BytesIO(self.body)
            def __exit__(self, *a): return False

        def opener(request, timeout):
            sent['body'], sent['timeout'] = json.loads(request.data), timeout
            sent['auth'] = request.get_header('Authorization')
            return Reply('Yes')
        classify = studio_classifier('http://studio:18080', token='t0k', opener=opener)
        self.assertTrue(classify('And tomorrow?', ("What's on today?", 'Soccer at four.')))
        self.assertEqual(sent['timeout'], 1.0)
        self.assertEqual(sent['auth'], 'Bearer t0k')
        self.assertLessEqual(sent['body']['max_tokens'], 2)
        self.assertIn('Soccer at four.', json.dumps(sent['body']))

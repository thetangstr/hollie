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
        # Room log 2026-12-01/06: with the Studio check failing, every overheard line got "Yes?", and each "Yes?"
        # reopened the window. Speech we cannot judge, in the follow-up window, gets no reply.
        def boom(text, previous):
            raise TimeoutError
        for text in ('Is it raining?', 'Mom, can you pass me the salt?', '你先去洗手吧'):
            self.assertEqual(self.j(text, True, boom), 'silent', text)

    def test_follow_up_by_name_is_for_her(self):
        # the wake-word model can miss a second "Hey Hollie"; the name in the transcript still counts
        for text in ('Hey Holly, what are the biggest cities in China?', 'Hollie, and tomorrow?', 'OK Holly stop the timer'):
            self.assertEqual(self.j(text, True), 'answer', text)

    def test_follow_up_name_alone_asks(self):
        for text in ('Hey Hollie.', 'Holly?', 'Hey Holly, um...'):
            self.assertEqual(self.j(text, True), 'ask', text)

    def test_talk_about_someone_called_holly_is_not_for_her(self):
        for text in ("Holly's mum is picking them up at three.", 'Holly said she would call back.',
                     "Hey Holly's mom said to clean the office.", 'Hi Holly’s mother asked to clean the kitchen.'):
            self.assertEqual(self.j(text, True, lambda t, p: False), 'silent', text)

    def test_follow_up_name_inside_is_not_enough(self):
        self.assertEqual(self.j('I told Holly already.', True, lambda t, p: False), 'silent')

    def test_follow_up_empty(self):
        self.assertEqual(self.j('  ', True), 'silent')


class GateTests(unittest.IsolatedAsyncioTestCase):
    async def test_classifier_failure_stays_quiet_and_is_reported(self):
        def boom(text, previous):
            raise TimeoutError
        errors = []
        gate = DirectedGate(follow_up=lambda: True, classify=boom, last_exchange=lambda: None)
        gate.on_error = errors.append
        down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame('Is it going to rain tomorrow?', '', '')])
        self.assertTrue(gate.last_follow_up)
        self.assertEqual(gate.last_verdict, 'silent')
        self.assertFalse(any(isinstance(f, (TranscriptionFrame, TTSSpeakFrame)) for f in down))
        self.assertEqual(errors, ['follow-up check failed: TimeoutError'])

    async def test_named_clarification_cannot_authorize_an_existing_unwoken_turn(self):
        gate = DirectedGate(follow_up=lambda: True, classify=lambda t, p: True, last_exchange=lambda: None)
        await run_test(gate, frames_to_send=[TranscriptionFrame('Clean the office.', '', ''),
                                           TranscriptionFrame('Hey Hollie, um...', '', '')])
        self.assertEqual(gate.last_verdict, 'ask')
        self.assertTrue(gate.turn_follow_up)

    async def test_queued_vacuum_turns_keep_their_own_authority(self):
        import asyncio
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.tests.utils import SleepFrame
        from hollie_pipecat.guards import FastPaths
        seen = []

        async def vacuum(text, follow_up):
            await asyncio.sleep(0.03)  # let later transcripts queue while the action path is busy
            seen.append((text, follow_up))
            return 'Checked without motion.'

        gate = DirectedGate(follow_up=lambda: True, classify=lambda t,p: True, last_exchange=lambda: None)
        texts = ('Hey Holly, vacuum the office.', 'Vacuum the kitchen.', 'Hey Holly, vacuum the bathroom.')
        await run_test(Pipeline([gate, FastPaths(None, vacuum=vacuum)]), frames_to_send=[
            *[TranscriptionFrame(text, '', '') for text in texts], SleepFrame(sleep=0.15)])
        self.assertEqual(seen, [(texts[0], False), (texts[1], True), (texts[2], False)])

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

    async def test_named_follow_up_carries_wake_authority_to_tools(self):
        for text in ('Hey Holly, clean the office.',
                     'Sorry, hey Holly, what I mean is send the Roborock to clean the kids bathroom.'):
            gate = DirectedGate(follow_up=lambda: True, classify=never, last_exchange=lambda: None)
            authority_at_verdict = []
            gate.on_verdict = lambda verdict, text: authority_at_verdict.append(gate.turn_follow_up)
            down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame(text, '', '')])
            self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], [text])
            self.assertFalse(gate.turn_follow_up, text)
            self.assertEqual(authority_at_verdict, [False])

    async def test_mentioning_holly_does_not_authorize_a_vacuum_run(self):
        gate = DirectedGate(follow_up=lambda: True, classify=lambda t, p: True, last_exchange=lambda: None)
        await run_test(gate, frames_to_send=[TranscriptionFrame('I told Holly to clean the office.', '', '')])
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


class OverheardTests(unittest.IsolatedAsyncioTestCase):
    """Room log 2026-12-08 15:31-15:36: the owner dictating to a computer inside her follow-up window. Each fragment
    was judged alone and the old prompt let most through ("Okay, help me.", "Until...", "Get it done."): she broke in
    four times. Now the classifier is strict, and the first line it judges not for her closes the window."""

    async def test_classifier_no_reports_overheard(self):
        heard = []
        gate = DirectedGate(follow_up=lambda: True, classify=lambda t, p: False, last_exchange=lambda: None)
        gate.on_overheard = lambda: heard.append(True)
        await run_test(gate, frames_to_send=[TranscriptionFrame('We want to do this for real now.', '', '')])
        self.assertEqual(heard, [True])

    async def test_noise_and_answers_do_not(self):
        heard = []
        for classify, text in ((never, 'Thank you.'), (never, 'Um...'), (lambda t, p: True, 'And tomorrow?')):
            gate = DirectedGate(follow_up=lambda: True, classify=classify, last_exchange=lambda: None)
            gate.on_overheard = lambda: heard.append(text)
            await run_test(gate, frames_to_send=[TranscriptionFrame(text, '', '')])
        self.assertEqual(heard, [])

    def test_prompt_says_most_speech_is_not_for_her(self):
        from hollie_pipecat.directed import CLASSIFY
        self.assertIn('most speech near her is not for her', CLASSIFY)
        self.assertIn('unfinished fragments', CLASSIFY)


class WakeTailTests(unittest.TestCase):
    """Eval 2026-12-08: the wake word fired during "Hey Hollie", the rest ("Dee Hollie.") became a turn of its own,
    and she answered it ("Hey there, Dee!") while the real question came. Only the wake phrase: say nothing and keep
    listening (the chime already answered it)."""

    def test_wake_phrase_alone_is_silent(self):
        from hollie_pipecat.directed import judge
        no = lambda text, previous: self.fail('the classifier is not asked about a woken turn')
        for text in ('Dee Hollie.', 'Hey Hollie.', 'Hollie.', 'Hi, Holly!', 'hey holly', '嘿 Hollie。', 'A Hollie?',
                     'Holly Hollie.', 'Hollie, Hollie'):
            self.assertEqual(judge(text, False, .1, -.3, None, no), 'silent', text)
        for text in ('Hollie, what time is it?', 'Hey Hollie, turn on the lights.', 'Holly Jolly Christmas'):
            self.assertEqual(judge(text, False, .1, -.3, None, no), 'answer', text)


class ClassifierDownTests(unittest.TestCase):
    """Eval round 3 (Studio GPU shared): 4 follow-ups ("那后天呢?", "那德国呢?") went unanswered because the
    follow-up check timed out at 1 s. When the check can't answer, only unmistakable follow-up forms get through."""

    def test_unmistakable_follow_ups_get_through(self):
        def down(text, previous):
            raise TimeoutError
        for text in ('那后天呢?', '那德国呢？', '那明天呢', 'And tomorrow?', 'What about Germany?', 'How about Saturday?'):
            self.assertEqual(judge(text, True, .1, -.3, ('q', 'a'), down), 'answer', text)
        for text in ('需要带什么?', 'Did you call your mother?', '那个人是谁', 'And then he left.', '你吃饭了吗？'):
            self.assertEqual(judge(text, True, .1, -.3, ('q', 'a'), down), 'silent', text)


class WakeTailWordTests(unittest.IsolatedAsyncioTestCase):
    """Live 2026-12-14 19:54: the half second kept from before the wake (the end of "Hey Hollie") was transcribed
    alone as "cari" 0.4 s after the wake. She answered it ("I'm here. What's up?") and the real question, "what is your
    favorite game", was spoken over her and dropped. One stray word that close to the wake is the wake phrase: say
    nothing and keep listening for the question (the unheard-wake apology still covers a wake with nothing after)."""

    async def verdicts(self, text, since_wake):
        gate = DirectedGate(follow_up=lambda: False, classify=never, last_exchange=lambda: None,
                            since_wake=lambda: since_wake)
        seen = []
        gate.on_verdict = lambda verdict, t: seen.append(verdict)
        down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame(text, '', '')])
        passed = [f.text for f in down if isinstance(f, TranscriptionFrame)]
        said = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
        return seen, passed, said

    async def test_one_stray_word_right_after_the_wake_is_silent(self):
        for text in ('cari', 'Hi.', 'It.', 'Um.', 'Enterprise.'):
            self.assertEqual(await self.verdicts(text, 0.4), (['silent'], [], []), text)

    async def test_a_real_question_right_after_the_wake_is_answered(self):
        for text in ('Hi, are you there?', "What's your favorite game?", '你最喜欢什么游戏？', '关灯', 'Timer.'):
            seen, passed, _ = await self.verdicts(text, 0.4)
            self.assertEqual((seen, passed), (['answer'], [text]), text)

    async def test_one_word_said_later_is_still_taken_up(self):
        self.assertEqual(await self.verdicts('Whales.', 3.0), (['answer'], ['Whales.'], []))
        self.assertEqual(await self.verdicts('Um.', 3.0), (['ask'], [], ['Yes?']))

    async def test_follow_up_speech_is_unaffected(self):
        gate = DirectedGate(follow_up=lambda: True, classify=lambda t, p: True, last_exchange=lambda: None,
                            since_wake=lambda: 0.4)
        down, _ = await run_test(gate, frames_to_send=[TranscriptionFrame('Why?', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['Why?'])

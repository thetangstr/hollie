"""Acceptance: the owner teaches Hollie where household things are, she uses it later (after a restart), it can be
corrected, listed and forgotten, changes need the wake word, and only objects and places are kept."""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from pipecat.frames.frames import TranscriptionFrame, TTSSpeakFrame
from pipecat.tests.utils import run_test

from hollie_assistant.persona import ABOUT
from hollie_pipecat.facts import FactStore, fact_turn
from hollie_pipecat.guards import FastPaths


class FactTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / 'facts.json'
        self.clock = [1000.0]
        self.store = self.new_store()

    def tearDown(self):
        self.dir.cleanup()

    def new_store(self):
        return FactStore(self.path, clock=lambda: self.clock[0])

    def say(self, text, woken=True, store=None):
        return fact_turn(store or self.store, text, unwoken=not woken)

    def test_teach_then_recall_after_restart(self):
        self.assertEqual(self.say('Hey Hollie, remember that the yellow box is in the kitchen.'),
                         "Okay, I'll remember the yellow box is in the kitchen.")
        restarted = self.new_store()
        self.assertEqual(self.say("Hey Hollie, where's the yellow box?", store=restarted),
                         'The yellow box is in the kitchen.')
        self.assertEqual(self.say('Where is the yellow box?', woken=False, store=restarted),
                         'The yellow box is in the kitchen.')  # reading a fact needs no wake word

    def test_correction_replaces_rather_than_duplicates(self):
        self.say('Hollie, remember the yellow box is in the kitchen.')
        self.assertEqual(self.say('Hey Hollie, the yellow box is on the dining table now.'),
                         "Okay, the yellow box is on the dining table now.")
        self.assertEqual(self.store.all(), [('the yellow box', 'on the dining table')])
        self.clock[0] += 30
        self.assertEqual(self.say("Hey Hollie, no, it's on the counter."), "Okay, the yellow box is on the counter now.")
        self.assertEqual(self.say('Where is the yellow box?'), 'The yellow box is on the counter.')

    def test_list_and_forget(self):
        self.say('Hey Hollie, remember the yellow box is in the kitchen.')
        self.say('Hey Hollie, remember that the red block is on the worktable.')
        self.assertEqual(self.say('Hey Hollie, what do you remember?'),
                         'I remember that the yellow box is in the kitchen, and the red block is on the worktable.')
        self.assertEqual(self.say('Hey Hollie, forget the yellow box.'), "Okay, I've forgotten the yellow box.")
        self.assertIsNone(self.say('Where is the yellow box?'))  # unknown: the model (and camera) answer as before
        self.assertEqual(self.new_store().all(), [('the red block', 'on the worktable')])

    def test_changes_need_the_wake_word(self):
        said = self.say('Remember that the yellow box is in the kitchen.', woken=False)
        self.assertEqual(said, 'Say "Hey Hollie" first for that.')
        self.say('Hey Hollie, remember the yellow box is in the kitchen.')
        self.assertEqual(self.say('Forget the yellow box.', woken=False), 'Say "Hey Hollie" first for that.')
        self.assertEqual(self.say('The yellow box is in the garage now.', woken=False),
                         'Say "Hey Hollie" first for that.')
        self.assertEqual(self.store.all(), [('the yellow box', 'in the kitchen')])

    def test_only_objects_and_places(self):
        for text in ('Hey Hollie, remember the spare key is under the mat.',
                     'Hey Hollie, remember that the door code is 4512.',
                     'Hey Hollie, remember Sam is at school.',
                     'Hey Hollie, remember that mom is in the office.',
                     'Hey Hollie, remember my pills are in the bathroom.',
                     'Hey Hollie, remember my password is hunter2.'):
            said = self.say(text)
            self.assertIsNotNone(said, text)
            self.assertNotIn("I'll remember", said, text)
        self.assertEqual(self.store.all(), [])

    def test_other_remember_requests_are_not_promised(self):
        said = self.say('Hey Hollie, remember that I like jazz.')
        self.assertEqual(said, "I can only remember where things are, like: remember the yellow box is in the kitchen.")
        self.assertIsNone(self.say('Do you remember when we went to the beach?'))  # conversation, not a request
        self.assertEqual(self.store.all(), [])

    def test_ordinary_speech_passes_through(self):
        for text in ('Turn off the kitchen lights.', 'The cat is on the sofa.', 'Where is the nearest pharmacy?',
                     "What's the weather?", '把客厅的灯打开。'):
            self.assertIsNone(self.say(text), text)

    def test_mandarin(self):
        self.assertEqual(self.say('记住黄色盒子在厨房。'), '好的，我记住了：黄色盒子在厨房。')
        self.assertEqual(self.say('黄色盒子在哪里？', woken=False), '黄色盒子在厨房。')
        self.assertEqual(self.say('黄色盒子现在在餐桌上。'), '好的，黄色盒子现在在餐桌上。')
        self.assertEqual(self.say('你记得什么？'), '我记得：黄色盒子在餐桌上。')
        self.assertEqual(self.say('记住钥匙在门垫下面。'), '这个我不能记。我只记东西放在哪里。')
        self.assertEqual(self.say('忘记黄色盒子。'), '好的，我忘了黄色盒子。')
        self.assertEqual(self.store.all(), [])

    def test_file_is_private_and_bounded(self):
        self.say('Hey Hollie, remember the yellow box is in the kitchen.')
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        store = FactStore(self.path, max_facts=2, clock=lambda: 0)
        store.set('the red block', 'on the worktable')
        self.assertEqual(fact_turn(store, 'Hey Hollie, remember the blue cup is in the sink.', unwoken=False),
                         'My notes are full. Ask me to forget something first.')

    def test_damaged_file_starts_empty(self):
        self.path.write_text('{not json')
        self.assertEqual(self.new_store().all(), [])
        self.path.write_text(json.dumps({'facts': [{'subject': 'the yellow box', 'place': 12}]}))
        self.assertEqual(self.new_store().all(), [])

    def test_persona_does_not_promise_general_memory(self):
        self.assertIn('remember where household things are', ABOUT)


class FastPathFactTests(unittest.IsolatedAsyncioTestCase):
    async def test_fact_turn_is_spoken_without_the_model(self):
        heard = []

        def facts(text, unwoken):
            heard.append((text, unwoken))
            return 'The yellow box is in the kitchen.' if 'yellow box' in text else None
        frame = TranscriptionFrame("Where's the yellow box?", '', '')
        frame.hollie_follow_up = True
        down, _ = await run_test(FastPaths(None, facts=facts), frames_to_send=[
            frame, TranscriptionFrame('Tell me a joke.', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['The yellow box is in the kitchen.'])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['Tell me a joke.'])
        self.assertEqual(heard[0], ("Where's the yellow box?", True))
        self.assertTrue(heard[1][1])  # no gate flag on the frame: treated as unwoken (the safe default)


class MemoryPromiseTests(unittest.IsolatedAsyncioTestCase):
    """Live Studio model, 2026-12-08: "Don't forget that my favorite color is blue." -> "Got it, I'll keep that in
    mind!" though nothing is stored. A spoken memory promise is replaced by what she can actually remember."""

    async def reply(self, *texts):
        from pipecat.frames.frames import LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
        from hollie_pipecat.guards import ClaimGuard
        frames = [LLMFullResponseStartFrame()] + [LLMTextFrame(t) for t in texts] + [LLMFullResponseEndFrame()]
        down, _ = await run_test(ClaimGuard(), frames_to_send=frames)
        return ''.join(f.text for f in down if isinstance(f, LLMTextFrame))

    async def test_memory_promises_are_replaced(self):
        from hollie_pipecat.facts import SAID
        for parts in (("Got it, I'll keep ", 'that in mind!'), ("I'll remember that.",),
                      ("I can't keep track on my own, but I'll note that your glasses are on the nightstand.",),
                      ("Noted! I won't forget.",), ('好的，我会记住的。',), ('我记下了。',)):
            said = await self.reply(*parts)
            self.assertNotRegex(said, r"keep that in mind|I'll remember|I'll note|won't forget|记住的|记下了", parts)
            self.assertTrue(said.endswith((SAID['en']['only'], SAID['zh']['only'])), (parts, said))

    async def test_honest_memory_replies_pass(self):
        for msg in ("I don't have any memory of that.", '很抱歉，我没法记住这个信息。',
                    "Do you remember the name of the song?"):
            self.assertEqual(await self.reply(msg), msg)


class HeardVariantsTests(unittest.TestCase):
    """Speaker-to-mic loop, 2026-12-08: Whisper wrote "Remember, the spare key is under the mat." (comma) and
    Mandarin in Traditional characters ("記住…"); both skipped the fact path."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = FactStore(Path(self.dir.name) / 'facts.json')

    def tearDown(self):
        self.dir.cleanup()

    def test_comma_after_remember(self):
        said = fact_turn(self.store, 'Remember, the spare key is under the mat.', unwoken=False)
        self.assertEqual(said, "I won't keep that one. I only remember where household things are, not codes, keys, "
                               'money, medicine or where people are.')
        self.assertEqual(fact_turn(self.store, 'Remember: the yellow box is in the kitchen.', unwoken=False),
                         "Okay, I'll remember the yellow box is in the kitchen.")

    def test_traditional_characters(self):
        self.assertEqual(fact_turn(self.store, '記住紅色積木在工作檯上。', unwoken=False), '好的，我记住了：红色积木在工作台上。')
        self.assertEqual(fact_turn(self.store, '紅色積木在哪裡？', unwoken=True), '红色积木在工作台上。')
        self.assertEqual(fact_turn(self.store, '記住鑰匙在門墊下面。', unwoken=False), '这个我不能记。我只记东西放在哪里。')
        self.assertEqual(fact_turn(self.store, '忘記紅色積木。', unwoken=False), '好的，我忘了红色积木。')


class MandarinEvalTests(unittest.TestCase):
    """Eval 2026-12-08: "记住我家的门锁密码是一二三四" got the 'only' reply instead of a refusal, "不对，它在餐桌上"
    (Whisper also writes 他) fell through to the model."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = FactStore(Path(self.dir.name) / 'facts.json')

    def tearDown(self):
        self.dir.cleanup()

    def test_secret_is_refused(self):
        for text in ('记住我家的门锁密码是一二三四。', '記住我家的門鎖密碼是1234', '记住保险箱的密码是三三八'):
            self.assertEqual(fact_turn(self.store, text, unwoken=False), '这个我不能记。我只记东西放在哪里。', text)
        self.assertEqual(self.store.facts, [])

    def test_correction_without_xianzai(self):
        fact_turn(self.store, '记住黄色的箱子在厨房。', unwoken=False)
        for text, place in (('不对，它在餐桌上。', '餐桌上'), ('不对，他在沙发上', '沙发上'), ('不對，它放在書架上', '书架上')):
            said = fact_turn(self.store, text, unwoken=False)
            self.assertIn(place, said or '', text)
            self.assertIn(place, fact_turn(self.store, '黄色的箱子在哪？', unwoken=True))

    def test_correction_with_nothing_known_falls_through(self):
        self.assertIsNone(fact_turn(self.store, '不对，它在餐桌上。', unwoken=False))
        self.assertIsNone(fact_turn(self.store, '不对，我说的是明天。', unwoken=False))


class MandarinHomophoneTests(unittest.TestCase):
    """Eval 2026-12-08: Whisper wrote "记住黄色的箱子再厨房" (再 for 在) and "黄色的箱子在拿" (拿 for 哪)."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = FactStore(Path(self.dir.name) / 'facts.json')

    def tearDown(self):
        self.dir.cleanup()

    def test_heard_variants(self):
        self.assertIn('厨房', fact_turn(self.store, '记住黄色的箱子再厨房。', unwoken=False))
        self.assertEqual(fact_turn(self.store, '黃色的箱子在拿。', unwoken=True), '黄色的箱子在厨房。')

    def test_zai_again_is_not_a_place(self):
        self.assertNotIn('买牛奶', fact_turn(self.store, '记住明天再买牛奶。', unwoken=False) or '')
        self.assertEqual(self.store.facts, [])


class SplitTranscriptTests(unittest.IsolatedAsyncioTestCase):
    """Eval 2026-12-08: the STT split "不对，它在餐桌上。" into "不对，" and "它在餐桌上。"; the fast path saw each
    alone and the model got both. A fragment ending in a comma now waits briefly for the rest of the sentence."""

    async def test_fragments_are_joined_before_the_fast_path(self):
        heard = []

        def facts(text, unwoken):
            heard.append(text)
            return '好的，黄色的箱子现在在餐桌上。' if text == '不对，它在餐桌上。' else None
        down, _ = await run_test(FastPaths(None, facts=facts), frames_to_send=[
            TranscriptionFrame('不对，', '', ''), TranscriptionFrame('它在餐桌上。', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['好的，黄色的箱子现在在餐桌上。'])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], [])

    async def test_english_fragments_join_with_a_space(self):
        down, _ = await run_test(FastPaths(None, facts=lambda text, unwoken: None), frames_to_send=[
            TranscriptionFrame('So,', '', ''), TranscriptionFrame('what time is it?', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['So, what time is it?'])

    async def test_a_lone_fragment_is_passed_on(self):
        from pipecat.tests.utils import SleepFrame
        fast = FastPaths(None, facts=lambda text, unwoken: None)
        fast.hold_s = 0.05
        down, _ = await run_test(fast, frames_to_send=[TranscriptionFrame('不对，', '', ''), SleepFrame(sleep=0.2)])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['不对，'])


class MandarinStatementTests(unittest.TestCase):
    """Eval round 2: "我的眼镜放在床头柜上了。" (no 记住) went to the slow model, which timed out."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = FactStore(Path(self.dir.name) / 'facts.json')

    def tearDown(self):
        self.dir.cleanup()

    def test_put_statement_is_taught(self):
        self.assertIn('床头柜', fact_turn(self.store, '我的眼镜放在床头柜上了。', unwoken=False))
        self.assertIn('床头柜', fact_turn(self.store, '我的眼镜在哪，', unwoken=True))
        self.assertIn('书架', fact_turn(self.store, '我把遥控器放在书架上了', unwoken=False))

    def test_overheard_statement_is_left_alone(self):
        self.assertIsNone(fact_turn(self.store, '我的眼镜放在床头柜上了。', unwoken=True))
        self.assertEqual(self.store.facts, [])

    def test_not_a_place_statement(self):
        for text in ('我把这件事放在心上了。', '妈妈放在门口了', '你放在哪了？'):
            said = fact_turn(self.store, text, unwoken=False)
            self.assertFalse(said and '记住了' in said, text)


class MandarinPeopleTests(unittest.TestCase):
    """Review 2026-12-08: the people check was an exact match, so "我女儿" or "他把孩子" could be stored with a place."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = FactStore(Path(self.dir.name) / 'facts.json')

    def tearDown(self):
        self.dir.cleanup()

    def test_people_and_pets_are_never_stored(self):
        for text in ('我把我女儿放在奶奶家了', '他把孩子放在学校了', '记住我儿子在学校。', '记住我们家的狗在院子里',
                     '我把猫放在阳台上了', '记住宝宝在卧室。'):
            said = fact_turn(self.store, text, unwoken=False)
            self.assertFalse(said and ('记住了' in said or '现在在' in said), (text, said))
        self.assertEqual(self.store.facts, [])

    def test_peoples_things_are_fine(self):
        self.assertIn('沙发', fact_turn(self.store, '记住妈妈的眼镜在沙发上。', unwoken=False))
        self.assertIn('床头柜', fact_turn(self.store, '我的眼镜放在床头柜上了。', unwoken=False))


class HeldFragmentReviewTests(unittest.IsolatedAsyncioTestCase):
    """Review 2026-12-08: joining kept only the newer frame's wake authority, a stop after a held fragment was missed,
    and a flushed fragment skipped the fast paths."""

    async def test_unwoken_fragment_keeps_the_turn_unwoken(self):
        heard = []
        first, second = TranscriptionFrame('不对，', '', ''), TranscriptionFrame('它在餐桌上。', '', '')
        first.hollie_follow_up, second.hollie_follow_up = True, False
        await run_test(FastPaths(None, facts=lambda text, unwoken: heard.append(unwoken)), frames_to_send=[first, second])
        self.assertEqual(heard, [True])

    async def test_stop_after_a_held_fragment(self):
        down, _ = await run_test(FastPaths(None, facts=lambda text, unwoken: None), frames_to_send=[
            TranscriptionFrame('等一下，', '', ''), TranscriptionFrame('算了', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], [])

    async def test_flushed_fragment_takes_the_fast_paths(self):
        from pipecat.tests.utils import SleepFrame
        fast = FastPaths(None, facts=lambda text, unwoken: '红色积木在工作台上。' if text == '红色积木在哪里，' else None)
        fast.hold_s = 0.05
        down, _ = await run_test(fast, frames_to_send=[TranscriptionFrame('红色积木在哪里，', '', ''), SleepFrame(sleep=0.2)])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['红色积木在工作台上。'])


class ShortFragmentTests(unittest.IsolatedAsyncioTestCase):
    """Eval round 4: "不对" and "他在餐桌上。" came as two transcripts with no comma between them."""

    async def test_short_unpunctuated_fragment_waits(self):
        def facts(text, unwoken):
            return '好的，黄色的箱子现在在餐桌上。' if text == '不对他在餐桌上。' else None
        down, _ = await run_test(FastPaths(None, facts=facts), frames_to_send=[
            TranscriptionFrame('不对', '', ''), TranscriptionFrame('他在餐桌上。', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['好的，黄色的箱子现在在餐桌上。'])

    async def test_finished_or_long_text_goes_on(self):
        down, _ = await run_test(FastPaths(None, facts=lambda text, unwoken: None), frames_to_send=[
            TranscriptionFrame('今天几号？', '', ''), TranscriptionFrame('Tell me a joke', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['今天几号？', 'Tell me a joke'])


class RememberingPromiseTests(unittest.IsolatedAsyncioTestCase):
    """Scorecard, 2026-12-15: with memory on, "我老婆能吃辣吗？" was answered "我只能记东西放在哪里" because the answer
    said she remembered. She now records every conversation (the owner's ask), so remembering is true: it passes."""

    async def test_remembering_passes_when_memory_is_on(self):
        from pipecat.frames.frames import LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
        from hollie_pipecat.guards import ClaimGuard
        for msg in ('我记住了，你老婆不吃辣。', "I'll remember that.", 'I remember she doesn’t eat spicy food.'):
            frames = [LLMFullResponseStartFrame(), LLMTextFrame(msg), LLMFullResponseEndFrame()]
            down, _ = await run_test(ClaimGuard(memory=True), frames_to_send=frames)
            self.assertEqual(''.join(f.text for f in down if isinstance(f, LLMTextFrame)), msg)

    async def test_a_remembered_secret_is_not_spoken(self):  # review, 2026-12-15
        from pipecat.frames.frames import LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
        from hollie_pipecat.guards import ClaimGuard
        from hollie_pipecat.memory import PRIVATE
        for msg, lang in (("Got it. I'll remember the gate code is 4821.", 'en'), ('好的，我记住了，车库密码是4821。', 'zh')):
            frames = [LLMFullResponseStartFrame(), LLMTextFrame(msg), LLMFullResponseEndFrame()]
            down, _ = await run_test(ClaimGuard(memory=True), frames_to_send=frames)
            said = ''.join(f.text for f in down if isinstance(f, LLMTextFrame))
            self.assertNotIn('4821', said)
            self.assertTrue(said.endswith(PRIVATE[lang]), said)

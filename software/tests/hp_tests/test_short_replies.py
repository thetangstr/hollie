"""Short replies (owner, 2026-12-18: "it just keeps on going and going"). Unless the person asked for detail, Hollie
stops after about twelve seconds of speech, at the end of a sentence, and still asks a closing question if the reply
had one. The model's notes to itself ("The user is sharing...") are never spoken (heard on 2026-12-18)."""
import unittest

from pipecat.frames.frames import LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
from pipecat.tests.utils import run_test

from hollie_pipecat.guards import GO_ON, NARRATION_FALLBACK, ClaimGuard, short_reply, wants_detail

# Replies Hollie gave in December 2026, from her memory of the conversations (no names or places).
LONG_EN = ("That's a sensible read — the orchestration layer's getting commoditised by the big platforms, but the "
           "chief-of-staff framing survives because it's about someone's job, not someone's tech. Making the product "
           "into the back office, with the agent factory and ephemeral agents, is a nice fit for that: the boring "
           "plumbing becomes an asset instead of a product you have to defend. What's the new front door — is it the "
           "personal assistant side, or something for businesses?")
LONG_ZH = ("这段听起来是你在看一个讲 OpenAI 那个屏幕操作功能的视频，语音转文字里名字有点乱。 核心几点我帮你捋一下：它从截图一张看一张改成实时看视频流，所以快；"
           "代价是只要你开着就一直烧额度，哪怕它没在干活。 隐私那边他们的说法是不保留视频和音频、也不拿它训练，但信不信还是各人自己判断。 "
           "你是想让我帮你查一下这个功能现在的实际额度和定价，还是就想聊聊？")
NARRATION = ("The user is sharing a reflection about their career transition, discussing the trade-offs between "
             "individual productivity and team collaboration. They're asking if I understood what they shared, and I "
             "should respond warmly and briefly, acknowledging their insight.")


def stream(text, size=7):
    return [text[i:i + size] for i in range(0, len(text), size)]


class ShortReplyTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, text, short=True):
        guard = ClaimGuard(short=lambda: short)
        frames = [LLMFullResponseStartFrame(), *[LLMTextFrame(t) for t in stream(text)], LLMFullResponseEndFrame()]
        down, _ = await run_test(guard, frames_to_send=frames)
        return ''.join(f.text for f in down if isinstance(f, LLMTextFrame)).strip()

    async def test_a_long_english_reply_stops_at_a_sentence_and_keeps_its_question(self):
        said = await self.reply(LONG_EN)
        self.assertTrue(said.startswith("That's a sensible read"))
        self.assertNotIn('boring plumbing', said)
        self.assertTrue(said.endswith('or something for businesses?'), said)
        self.assertLess(len(said), 300)

    async def test_a_long_mandarin_reply_is_cut_the_same_way(self):
        said = await self.reply(LONG_ZH)
        self.assertTrue(said.startswith('这段听起来'))
        self.assertNotIn('核心几点', said)  # the long second sentence isn't started
        self.assertTrue(said.endswith('还是就想聊聊？'), said)

    async def test_short_replies_are_untouched(self):
        for text in ("Paris is the capital of France.", "好嘞，那咱们接着聊，你想说点什么？",
                     "It's 58 and cloudy now, with rain after four. Take a jacket if you're heading out."):
            self.assertEqual(await self.reply(text), text)

    async def test_asking_for_detail_lifts_the_limit(self):
        self.assertEqual(await self.reply(LONG_EN, short=False), LONG_EN)

    async def test_without_a_limit_nothing_is_cut(self):
        guard = ClaimGuard()
        frames = [LLMFullResponseStartFrame(), *[LLMTextFrame(t) for t in stream(LONG_EN)], LLMFullResponseEndFrame()]
        down, _ = await run_test(guard, frames_to_send=frames)
        self.assertEqual(''.join(f.text for f in down if isinstance(f, LLMTextFrame)), LONG_EN)

    async def test_narration_is_never_spoken(self):
        for short in (True, False):
            self.assertEqual(await self.reply(NARRATION, short=short), NARRATION_FALLBACK['en'])

    async def test_narration_around_a_real_answer_is_dropped(self):
        said = await self.reply("I should respond briefly. Yes, I got all of that. Want to talk it through?")
        self.assertEqual(said, 'Yes, I got all of that. Want to talk it through?')

    async def test_mandarin_narration(self):
        self.assertEqual(await self.reply('用户在问天气，我应该简短回答。'), NARRATION_FALLBACK['zh'])

    async def test_talking_about_users_of_a_product_is_not_narration(self):
        for text in ('Most users turn it off after a week. Want me to check the settings?',
                     'I need to use the camera for that. Want me to look?', 'The user has to press the green button.',
                     '用户在设置里可以关掉它。'):
            self.assertEqual(await self.reply(text), text)

    def test_abbreviations_are_not_sentence_ends(self):
        from hollie_pipecat.guards import sentences
        self.assertEqual(sentences("It's 12.5 degrees at 3 p.m. today. Dr. Lee called! 好的。你呢？"),
                         ["It's 12.5 degrees at 3 p.m. today.", ' Dr. Lee called!', ' 好的。', '你呢？'])


    async def test_a_cut_reply_without_a_question_offers_more(self):
        text = LONG_EN.replace(" What's the new front door — is it the personal assistant side, or something for businesses?", '')
        said = await self.reply(text)
        self.assertTrue(said.endswith(GO_ON['en']), said)
        self.assertNotIn('boring plumbing', said)

    async def test_the_kept_question_is_checked_like_any_sentence(self):
        said = await self.reply(LONG_EN.replace("What's the new front door", "I've turned off the lights, want more"))
        self.assertNotIn('turned off the lights', said)

    async def test_a_reply_ending_in_a_question_listens_for_the_answer(self):
        asked = []
        for text, expect in ((LONG_EN, 1), ('Paris is the capital of France.', 0), ('好的，你想听哪首？', 1)):
            asked.clear()
            guard = ClaimGuard(short=lambda: True, on_question=lambda: asked.append(1))
            frames = [LLMFullResponseStartFrame(), *[LLMTextFrame(t) for t in stream(text)], LLMFullResponseEndFrame()]
            await run_test(guard, frames_to_send=frames)
            self.assertEqual(len(asked), expect, text)

    async def test_go_on_listens_too(self):
        asked = []
        text = LONG_EN.replace(" What's the new front door — is it the personal assistant side, or something for businesses?", '')
        guard = ClaimGuard(short=lambda: True, on_question=lambda: asked.append(1))
        frames = [LLMFullResponseStartFrame(), *[LLMTextFrame(t) for t in stream(text)], LLMFullResponseEndFrame()]
        await run_test(guard, frames_to_send=frames)
        self.assertEqual(asked, [1])

    async def test_notes_before_a_tool_call_are_not_answered_with_say_that_again(self):
        from pipecat.frames.frames import FunctionCallsStartedFrame
        from pipecat.services.llm_service import FunctionCallFromLLM
        call = FunctionCallFromLLM(function_name='get_calendar', tool_call_id='c1', arguments={}, context=None)
        frames = [LLMFullResponseStartFrame(), LLMTextFrame('The user wants their calendar. I should check it.'),
                  FunctionCallsStartedFrame(function_calls=[call]), LLMFullResponseEndFrame()]
        down, _ = await run_test(ClaimGuard(short=lambda: True), frames_to_send=frames)
        self.assertNotIn(NARRATION_FALLBACK['en'], [f.text for f in down if isinstance(f, LLMTextFrame)])


class ToolTurnTests(unittest.TestCase):
    def context(self, *messages):
        from pipecat.processors.aggregators.llm_context import LLMContext
        return LLMContext(messages=[{'role': 'system', 'content': 's'}, *messages])

    def test_an_answer_from_a_tool_result_is_never_cut(self):
        ctx = self.context({'role': 'user', 'content': "What's on my calendar this week?"},
                           {'role': 'assistant', 'tool_calls': [{'id': 'c1', 'type': 'function',
                                                                 'function': {'name': 'get_calendar', 'arguments': '{}'}}]},
                           {'role': 'tool', 'tool_call_id': 'c1', 'content': 'Mon dentist 9am; Tue ...'})
        self.assertFalse(short_reply(ctx))

    def test_chat_is_cut(self):
        self.assertTrue(short_reply(self.context({'role': 'user', 'content': 'What do you think about that?'})))
        self.assertFalse(short_reply(self.context({'role': 'user', 'content': 'Tell me a story about a dragon.'})))


class WantsDetailTests(unittest.TestCase):
    def test_asks_for_detail(self):
        for q in ('How do I record a demo?', 'Explain how the vacuum maps rooms.', 'Tell me more about that.',
                  'Walk me through the steps.', 'What are all my meetings this week?', 'Can you go into detail?',
                  '详细说说', '怎么做红烧肉？', '具体步骤是什么', '把所有的安排都告诉我', 'Tell me a story.', 'Give me a recipe for pancakes.',
                  'How does the vacuum work?', '讲个故事', '教我怎么训练手臂', '介绍一下这个电影'):
            self.assertTrue(wants_detail(q), q)

    def test_ordinary_questions(self):
        for q in ('Did that answer your question?', "What's the weather tomorrow?", 'Who wrote Hamlet?',
                  '明天天气怎么样', '你好', '', None):
            self.assertFalse(wants_detail(q), q)


if __name__ == '__main__':
    unittest.main()


class MandarinAndShortTogetherTests(unittest.IsolatedAsyncioTestCase):
    """A Mandarin question answered at length in English: cut short, said in Mandarin, and the kept question is
    translated with the rest and still makes her listen for the answer."""

    async def test_a_long_english_reply_to_a_mandarin_question(self):
        seen, asked = [], []
        guard = ClaimGuard(short=lambda: True, question_lang=lambda: 'zh', on_question=lambda: asked.append(1),
                           translate=lambda text: seen.append(text) or '这个想法挺合理的。你说的新入口是哪一个？')
        frames = [LLMFullResponseStartFrame(), *[LLMTextFrame(t) for t in stream(LONG_EN)], LLMFullResponseEndFrame()]
        down, _ = await run_test(guard, frames_to_send=frames)
        said = ''.join(f.text for f in down if isinstance(f, LLMTextFrame))
        self.assertEqual(len(seen), 1)
        self.assertNotIn('boring plumbing', seen[0])  # the cap applies before the translation
        self.assertTrue(seen[0].rstrip().endswith('or something for businesses?'), seen[0])
        self.assertEqual(said, '这个想法挺合理的。你说的新入口是哪一个？')
        self.assertEqual(asked, [1])

"""A Mandarin question gets a Mandarin answer even when the model slips into English (scorecard 2026-12-15:
"Holly. 我妈妈几点到家？" was answered "I don't know — you haven't told me when your mum gets home, so I can't say.",
though the prompt said to reply in Simplified Chinese)."""
from datetime import datetime
import unittest

from pipecat.frames.frames import LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from hollie_pipecat import bot
from hollie_pipecat.guards import SECRET_HELD, ClaimGuard

MUM = "I don't know — you haven't told me when your mum gets home, so I can't say."


class ReplyLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, *texts, lang='zh', translate=None, memory=False):
        guard = ClaimGuard(memory=memory, question_lang=lambda: lang,
                           translate=translate or (lambda line: '我不知道你妈妈几点到家。'))
        frames = [LLMFullResponseStartFrame()] + [LLMTextFrame(t) for t in texts] + [LLMFullResponseEndFrame()]
        down, _ = await run_test(guard, frames_to_send=frames)
        return ''.join(f.text for f in down if isinstance(f, LLMTextFrame))

    async def test_an_english_reply_to_a_mandarin_question_is_spoken_in_mandarin(self):
        self.assertEqual(await self.reply("I don't know — you haven't told me ", 'when your mum gets home, ',
                                          "so I can't say."), '我不知道你妈妈几点到家。')

    async def test_the_english_is_translated_once_and_whole_when_the_reply_ends(self):
        seen = []
        said = await self.reply('She usually gets home at 6 p.m. ', 'on weekdays, ', 'and it is 21.5 degrees. ',
                                'Please ask me again later.', translate=lambda text: seen.append(text) or '好的。')
        self.assertEqual(seen, ['She usually gets home at 6 p.m. on weekdays, and it is 21.5 degrees. '
                                'Please ask me again later.'])  # one call, never cut at "p.m." or "21.5"
        self.assertEqual(said, '好的。')

    async def test_english_before_a_mandarin_sentence_is_said_first_and_in_order(self):
        seen = []
        said = await self.reply('I am not sure. ', '你可以问问她。',
                                translate=lambda text: seen.append(text) or text.replace('I am not sure.', '我不确定。'))
        self.assertEqual(seen, ['I am not sure. 你可以问问她。'])  # held from the first English on: one translation
        self.assertEqual(said.replace(' ', ''), '我不确定。你可以问问她。')

    async def test_a_time_in_a_mixed_reply_is_not_cut(self):
        seen = []
        await self.reply('She gets home at 6 p.', 'm. 她很准时。', translate=lambda text: seen.append(text) or '她下午六点到家，很准时。')
        self.assertEqual(seen, ['She gets home at 6 p.m. 她很准时。'])

    async def test_a_failed_translation_keeps_the_english_as_it_was(self):
        def broken(text):
            raise TimeoutError
        self.assertEqual(await self.reply('I do not know. ', 'Please ask me again later.', translate=broken),
                         'I do not know. Please ask me again later.')

    async def test_a_translation_that_claims_an_action_is_not_used(self):
        said = await self.reply('Do you want me to turn on the office light?',
                                translate=lambda text: '好的，已经帮你打开了办公室的灯。')
        self.assertEqual(said, 'Do you want me to turn on the office light?')

    async def test_the_language_is_the_question_s_when_the_reply_started(self):
        asked = iter(['zh'])  # then a newer, English question is being prepared while this reply is spoken
        guard = ClaimGuard(question_lang=lambda: next(asked, 'en'), translate=lambda text: '我不知道，抱歉。')
        frames = [LLMFullResponseStartFrame(), LLMTextFrame("I don't know. "), LLMTextFrame('Sorry about that.'),
                  LLMFullResponseEndFrame()]
        down, _ = await run_test(guard, frames_to_send=frames)
        self.assertEqual(''.join(f.text for f in down if isinstance(f, LLMTextFrame)), '我不知道，抱歉。')

    async def test_a_failed_or_odd_translation_keeps_the_english(self):
        def broken(line):
            raise TimeoutError
        self.assertEqual(await self.reply(MUM, translate=broken), MUM)
        self.assertEqual(await self.reply(MUM, translate=lambda line: 'Sorry, I cannot.'), MUM)  # no Chinese came back

    async def test_english_questions_and_mandarin_replies_are_left_alone(self):
        never = lambda line: self.fail('translated')  # noqa: E731
        self.assertEqual(await self.reply(MUM, lang='en', translate=never), MUM)
        self.assertEqual(await self.reply('这个我还不知道。', translate=never), '这个我还不知道。')
        self.assertEqual(await self.reply('好的，Office Main Lights 已经是开着的。', translate=never),
                         '好的，Office Main Lights 已经是开着的。')  # Mandarin with a device name in it
        self.assertEqual(await self.reply('OK.', translate=never), 'OK.')  # one word: nothing to translate

    async def test_without_a_known_question_language_nothing_changes(self):
        guard = ClaimGuard()
        frames = [LLMFullResponseStartFrame(), LLMTextFrame(MUM), LLMFullResponseEndFrame()]
        down, _ = await run_test(guard, frames_to_send=frames)
        self.assertEqual(''.join(f.text for f in down if isinstance(f, LLMTextFrame)), MUM)

    async def test_her_own_stand_in_lines_follow_the_question_language(self):
        self.assertEqual(await self.reply('The guest wifi password is Maple2026.', memory=True), SECRET_HELD['zh'])


class QuestionLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_live_context_records_the_question_language(self):
        hook = bot.LiveTools(lambda: [], now=lambda: datetime(2026, 12, 15, 10, 48))
        self.assertIsNone(hook.question_lang)
        for question, lang in (('Holly. 我妈妈几点到家？', 'zh'), ('What time is it?', 'en')):
            context = LLMContext(messages=[{'role': 'system', 'content': 'You are Hollie.'},
                                           {'role': 'user', 'content': question}])
            await run_test(hook, frames_to_send=[LLMContextFrame(context)])
            self.assertEqual(hook.question_lang, lang, question)

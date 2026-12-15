"""Eval 2026-12-08: the Studio model said "好的，我已經把廚房的燈關掉了。", "好的，我已经把办公室的灯关了。" and
"好的，我把走廊的燈光調暗到30%。" with no tool call: nothing in the house changed. The claim guard only knew English."""
import unittest

from pipecat.frames.frames import LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
from pipecat.tests.utils import run_test

from hollie_pipecat.guards import ClaimGuard, ZH_UNCLEAR


async def reply(*texts):
    frames = [LLMFullResponseStartFrame()] + [LLMTextFrame(t) for t in texts] + [LLMFullResponseEndFrame()]
    down, _ = await run_test(ClaimGuard(), frames_to_send=frames)
    return ''.join(f.text for f in down if isinstance(f, LLMTextFrame))


class ZhClaimTests(unittest.IsolatedAsyncioTestCase):
    async def test_unbacked_mandarin_claims_are_replaced(self):
        for text in ('好的，我已經把廚房的燈關掉了。', '好的，我已经把办公室的灯关了。', '好的，我把走廊的燈光調暗到30%。',
                     '客厅的灯已经打开了。', '好的，我帮你把温度设成68度了。', '好的，', ):
            said = await reply(*([text] if text != '好的，' else ['好的，', '马上帮你把灯打开。']))
            self.assertEqual(said.strip(), ZH_UNCLEAR, text) if text != '好的，' else self.assertIn(ZH_UNCLEAR, said)

    async def test_claims_with_a_question_or_thanks_after_them(self):  # review: 吗/别/不 elsewhere hid the claim
        for text in ('我已经把客厅的灯关掉了，还需要别的吗？', '好的，客厅的灯打开了，不客气。', '已经帮你关掉了，有什么不懂的再问我。'):
            self.assertEqual((await reply(text)).strip(), ZH_UNCLEAR, text)

    async def test_honest_mandarin_passes(self):
        for text in ('要我把客厅的灯打开吗？', '我不能把车库门打开。', '你可以说：把客厅的灯打开。', '今天晴，最高68度。',
                     '客厅的灯开着。', '我没有把灯关掉，你要我关吗？', '我无法打开车库。'):
            self.assertEqual(await reply(text), text)


if __name__ == '__main__':
    unittest.main()

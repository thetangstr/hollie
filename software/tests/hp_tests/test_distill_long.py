"""Long conversations are distilled whole, and a conversation that keeps failing is never dropped (2026-12-15
review: the distiller read only the last 6,000 characters, and gave a conversation up after 5 failures)."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from hollie_pipecat.distill import CHUNK_CHARS, distill_one
from hollie_pipecat.memory import MAX_RETRY_S, MemoryStore

T0 = 1797300000.0
FILLER = 'We talked about the weather and the garden for a while, nothing to keep. ' * 4  # ~300 characters


class LongConversationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.t = [T0]
        self.m = MemoryStore(Path(self.dir.name)/'m.sqlite', clock=lambda: self.t[0])

    def tearDown(self):
        self.m.close()
        self.dir.cleanup()

    def long_episode(self, first='I prefer Celsius for the temperature.', last='Our dog is called Biscuit.', n=40):
        ep = self.m.add_turn(first, 'Okay.')
        for i in range(n):
            ep = self.m.add_turn(f'{i}: {FILLER}', 'Mm-hm.')
        ep = self.m.add_turn(last, 'Nice name.')
        self.t[0] += 2000
        self.m.close_idle()
        return ep

    def asker(self, fail_on=()):
        """A model that learns the two facts when their quote is in front of it."""
        self.sent = []

        def ask(messages):
            data = json.loads(messages[1]['content'])
            self.sent.append(data)
            if len(self.sent) in fail_on:
                raise TimeoutError()
            ops = []
            if 'I prefer Celsius' in data['conversation']:
                ops.append({'op': 'add', 'kind': 'preference', 'subject': 'units', 'fact': 'Prefers Celsius.',
                            'quote': 'I prefer Celsius for the temperature', 'kw': 'celsius temperature'})
            if 'Our dog is called Biscuit' in data['conversation']:
                ops.append({'op': 'add', 'kind': 'household', 'subject': 'Biscuit', 'fact': 'The dog is called Biscuit.',
                            'quote': 'Our dog is called Biscuit', 'kw': 'dog biscuit'})
            return json.dumps({'ops': ops})
        return ask

    def assertions(self):
        return sorted(f['assertion'] for f in self.m.facts(include_sensitive=True))

    def test_the_whole_conversation_is_read_in_parts(self):
        ep = self.long_episode()
        text = self.m.episode(ep)['text']
        self.assertGreater(len(text), 2 * CHUNK_CHARS)
        distill_one(self.m, self.m.episode(ep), self.asker())
        self.assertGreater(len(self.sent), 2)
        self.assertTrue(all(len(d['conversation']) <= CHUNK_CHARS for d in self.sent))
        self.assertEqual(''.join(d['conversation'] for d in self.sent), text)  # every turn, once, in order
        self.assertTrue(all(re.match(r'Person: ', d['conversation']) for d in self.sent))  # cut between turns
        self.assertEqual(self.assertions(), ['Prefers Celsius.', 'The dog is called Biscuit.'])
        self.assertEqual(self.m.pending(), [])

    def test_a_later_part_sees_what_an_earlier_part_learned(self):
        ep = self.long_episode(last='Actually use Celsius for the temperature, always.')
        distill_one(self.m, self.m.episode(ep), self.asker())
        units = [f['id'] for f in self.m.facts() if f['subject'] == 'units']
        self.assertIn(units[0], [k['id'] for k in self.sent[-1]['known_facts']])  # so it can update, not add twice

    def test_a_failure_part_way_resumes_where_it_stopped(self):
        ep = self.long_episode()
        r = distill_one(self.m, self.m.episode(ep), self.asker(fail_on=(2,)))
        self.assertEqual(r['error'], 'TimeoutError')
        self.assertEqual(self.assertions(), ['Prefers Celsius.'])  # the first part's fact is kept
        first = self.sent[0]['conversation']
        self.t[0] += MAX_RETRY_S + 1
        (episode,) = self.m.pending()
        distill_one(self.m, episode, self.asker())
        self.assertNotIn(first, [d['conversation'] for d in self.sent])  # not read (or learned) twice
        self.assertEqual(self.assertions(), ['Prefers Celsius.', 'The dog is called Biscuit.'])
        self.assertEqual(self.m.pending(), [])

    def test_a_conversation_that_keeps_failing_is_never_dropped(self):
        ep = self.m.add_turn('I prefer Celsius for the temperature.', 'Okay.')
        self.t[0] += 2000
        self.m.close_idle()

        def broken(messages):
            raise ValueError('bad reply')
        for _ in range(12):
            (episode,) = self.m.pending()
            self.assertEqual(distill_one(self.m, episode, broken), {'error': 'ValueError'})
            self.assertEqual(self.m.pending(), [])  # backing off
            self.t[0] += MAX_RETRY_S + 1  # never longer than this
        self.assertEqual([e['id'] for e in self.m.pending()], [ep])
        self.assertEqual(self.m.episode(ep)['last_error'], 'ValueError')  # the dashboard can show why


    def test_the_idle_loop_can_take_one_part_at_a_time(self):
        ep = self.long_episode()
        r = distill_one(self.m, self.m.episode(ep), self.asker(), max_parts=1)  # the model is shared with live answers
        self.assertTrue(r['more'])
        self.assertEqual(len(self.sent), 1)
        while r.get('more'):
            (episode,) = self.m.pending()  # still waiting, at once: no back-off for a part that worked
            r = distill_one(self.m, episode, self.asker(), max_parts=1)
        self.assertEqual(self.assertions(), ['Prefers Celsius.', 'The dog is called Biscuit.'])
        self.assertEqual(self.m.pending(), [])

    def test_forgetting_between_parts_reaches_the_parts_done_and_the_parts_to_come(self):
        ep = self.long_episode()
        distill_one(self.m, self.m.episode(ep), self.asker(), max_parts=1)
        self.assertEqual(self.assertions(), ['Prefers Celsius.'])
        self.assertEqual(self.m.forget_undistilled(lambda turn: 'Celsius' in turn or 'Biscuit' in turn), 2)
        self.assertEqual(self.assertions(), [])  # learned from a part already done: retracted
        (episode,) = self.m.pending()
        distill_one(self.m, episode, self.asker())
        self.assertEqual(self.assertions(), [])  # in a part to come: never sent
        self.assertFalse(any('Biscuit' in d['conversation'] for d in self.sent))

    def test_a_part_that_works_resets_the_back_off(self):
        ep = self.long_episode()
        distill_one(self.m, self.m.episode(ep), self.asker(fail_on=(1,)))
        self.t[0] += MAX_RETRY_S + 1
        (episode,) = self.m.pending()
        distill_one(self.m, episode, self.asker(), max_parts=1)
        self.assertEqual(self.m.episode(ep)['attempts'], 0)

    def test_conversations_given_up_before_this_change_come_back(self):
        ep = self.m.add_turn('I prefer Celsius for the temperature.', 'Okay.')
        self.t[0] += 2000
        self.m.close_idle()
        with self.m.db:  # as the old code left it: given up after 5 failures, and no progress column
            self.m.db.execute("UPDATE episodes SET distilled=1, attempts=5, last_error='ValueError' WHERE id=?", (ep,))
            self.m.db.execute('ALTER TABLE episodes DROP COLUMN turns_done')
        self.m.close()
        self.m = MemoryStore(Path(self.dir.name)/'m.sqlite', clock=lambda: self.t[0])
        self.assertEqual([e['id'] for e in self.m.pending()], [ep])


    def test_forgotten_while_the_model_reads_the_part_is_not_learned(self):
        ep = self.m.add_turn('I prefer Celsius for the temperature.', 'Okay.')
        self.t[0] += 2000
        self.m.close_idle()
        ask = self.asker()

        def slow_model(messages):  # up to 90 s on the MacBook; meanwhile "forget that I prefer Celsius"
            self.m.forget_undistilled(lambda turn: 'Celsius' in turn)
            return ask(messages)
        distill_one(self.m, self.m.episode(ep), slow_model)
        self.assertEqual(self.assertions(), [])


if __name__ == '__main__':
    unittest.main()

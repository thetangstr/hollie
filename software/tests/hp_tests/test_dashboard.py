import json
import unittest
from urllib.request import Request, urlopen

from hollie_pipecat.dashboard import DashboardServer, DashboardState, rms_dbfs


class FakeClock:
    def __init__(self, start=100.0):
        self.now = start

    def __call__(self):
        return self.now


class DashboardStateTests(unittest.TestCase):
    def test_rms_dbfs(self):
        self.assertEqual(rms_dbfs(0), -90.0)
        self.assertAlmostEqual(rms_dbfs(32768), 0.0, places=1)
        self.assertTrue(-35.0 < rms_dbfs(1000) < -28.0)

    def test_audio_bucketing_keeps_peaks_and_caps_history(self):
        clock = FakeClock(10.0)
        wall = FakeClock(1700000000.0)
        state = DashboardState(meta={'mic_device': 'C925e'}, live_fn=lambda: {'gate_state': 'idle'},
                               clock=clock, wall_clock=wall, max_samples=5, sample_interval_s=0.1)
        state.record_audio(400, overflows=0, chunks=1)
        clock.now = 10.05
        state.record_audio(2500, overflows=0, chunks=2)
        clock.now = 10.12
        wall.now = 1700000000.12
        state.record_audio(300, overflows=1, chunks=3)

        snap = state.snapshot()
        self.assertEqual(snap['audio']['rms'], 300)
        self.assertEqual(snap['audio']['peak_2s'], 2500)
        self.assertEqual(snap['audio']['overflows'], 1)
        self.assertEqual(snap['audio']['chunks'], 3)
        self.assertEqual([h['rms'] for h in snap['audio']['history']], [2500, 300])
        self.assertEqual(snap['pipeline']['gate_state'], 'idle')

    def test_events_update_summary_and_clear(self):
        state = DashboardState(max_events=3)
        state.emit('wake', 'Wake detected (hey_hollie)', name='hey_hollie')
        state.emit('stt', 'how do I redo an episode', text='how do I redo an episode', lang='en', nsp=0.05, alp=-0.2)
        state.emit('gate', 'answer: how do I redo an episode', verdict='answer', follow_up=False)
        state.emit('tool', 'arm_training_help', tool='arm_training_help')
        state.emit('reply', 'Press left arrow.', text='Press left arrow.')
        state.emit('error', 'LLM error: 404')

        snap = state.snapshot()
        self.assertEqual(len(snap['events']), 3)
        self.assertEqual(snap['pipeline']['last_wake_name'], 'hey_hollie')
        self.assertEqual(snap['pipeline']['last_heard'], 'how do I redo an episode')
        self.assertEqual(snap['pipeline']['last_verdict'], 'answer')
        self.assertEqual(snap['pipeline']['last_tool'], 'arm_training_help')
        self.assertEqual(snap['pipeline']['last_reply'], 'Press left arrow.')
        self.assertEqual(snap['pipeline']['last_error'], 'LLM error: 404')

        state.clear_events()
        self.assertEqual(state.snapshot()['events'], [])


class DashboardServerTests(unittest.TestCase):
    def setUp(self):
        self.listened = 0
        self.state = DashboardState(meta={'mic_device': 'C925e', 'speaker_device': 'Mac mini Speakers'},
                                    live_fn=lambda: {'gate_state': 'listening', 'wake_connected': True})
        self.state.record_audio(1450, overflows=0, chunks=10)
        self.state.emit('stt', 'what is the weather', text='what is the weather', lang='en')

        def on_listen():
            self.listened += 1

        self.server = DashboardServer(self.state, host='127.0.0.1', port=0, on_listen=on_listen)
        self.base = f'http://127.0.0.1:{self.server.port}'

    def tearDown(self):
        self.server.close()

    def test_index_and_state_and_actions(self):
        with urlopen(self.base + '/', timeout=2) as r:
            self.assertEqual(r.status, 200)
            html = r.read().decode('utf-8')
            self.assertIn('Hollie Live Hearing', html)

        with urlopen(self.base + '/state', timeout=2) as r:
            self.assertEqual(r.status, 200)
            data = json.load(r)
            self.assertEqual(data['audio']['rms'], 1450)
            self.assertEqual(data['pipeline']['gate_state'], 'listening')
            self.assertEqual(data['pipeline']['last_heard'], 'what is the weather')

        with urlopen(Request(self.base + '/listen', data=b'', method='POST'), timeout=2) as r:
            self.assertEqual(json.load(r), {'ok': True})
        self.assertEqual(self.listened, 1)

        with urlopen(Request(self.base + '/clear', data=b'', method='POST'), timeout=2) as r:
            self.assertEqual(json.load(r), {'ok': True})
        with urlopen(self.base + '/state', timeout=2) as r:
            self.assertEqual(json.load(r)['events'], [])

    def test_sse_events_stream(self):
        with urlopen(self.base + '/events', timeout=2) as r:
            self.assertEqual(r.status, 200)
            line = r.readline().decode('utf-8')
            self.assertTrue(line.startswith('data: '), line)
            payload = json.loads(line[len('data: '):])
            self.assertEqual(payload['audio']['rms'], 1450)


class StopButtonTests(unittest.TestCase):
    """2026-12-13: "Hey Hollie, stop" is often missed over her own voice; the dashboard gets a Stop button."""

    def test_stop_button_calls_on_stop(self):
        stopped = []
        server = DashboardServer(DashboardState(), host='127.0.0.1', port=0, on_stop=lambda: stopped.append(1))
        try:
            base = f'http://127.0.0.1:{server.port}'
            with urlopen(base + '/', timeout=2) as r:
                self.assertIn("triggerStop()", r.read().decode('utf-8'))
            with urlopen(Request(base + '/stop', data=b'', method='POST'), timeout=2) as r:
                self.assertEqual(json.load(r), {'ok': True})
            self.assertEqual(stopped, [1])
        finally:
            server.close()


class BrainBannerTests(unittest.TestCase):
    """2026-12-14: the backup brain was signed out and nothing showed it. A red banner says which brain is down."""

    def test_brain_banner(self):
        brains = {'studio': 'down', 'studio_error': 'timeout', 'cloud': 'up', 'cloud_error': ''}
        state = DashboardState(live_fn=lambda: {'brains': brains})
        self.assertEqual(state.snapshot()['pipeline']['brains'], brains)
        server = DashboardServer(state, host='127.0.0.1', port=0)
        try:
            with urlopen(f'http://127.0.0.1:{server.port}/', timeout=2) as r:
                html = r.read().decode('utf-8')
            self.assertIn('id="brain-banner"', html)
            self.assertIn('Main brain (MacBook) offline: using Gemini', html)
            self.assertIn('Backup brain (Gemini) not working: ', html)
            self.assertIn('Both brains offline: ', html)
        finally:
            server.close()


class MemoryPageTests(unittest.TestCase):
    """Memory you can see, correct and delete (2026-12-14). Secrets are masked: the dashboard is reachable over the
    tailnet, which other people's machines are on."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        from hollie_pipecat.memory import MemoryStore
        self.dir = tempfile.TemporaryDirectory()
        self.m = MemoryStore(Path(self.dir.name)/'m.sqlite')
        ep = self.m.add_turn('The wifi password is Maple2026. And call me Sam.', 'Okay, Sam.')
        self.secret = self.m.add_fact('secret', 'wifi', 'The wifi password is Maple2026.', quote='q', episode_id=ep)
        self.pref = self.m.add_fact('preference', 'Sam', 'Call him Sam.', quote='call me Sam', episode_id=ep)
        self.server = DashboardServer(DashboardState(), host='127.0.0.1', port=0, memory=self.m)
        self.base = f'http://127.0.0.1:{self.server.port}'

    def tearDown(self):
        self.server.close()
        self.m.close()
        self.dir.cleanup()

    def post(self, path, headers=None):
        return Request(self.base + path, data=b'', method='POST',
                       headers={'X-Hollie': 'memory'} if headers is None else headers)

    def status(self, request):
        from urllib.error import HTTPError
        try:
            with urlopen(request, timeout=2) as r:
                return r.status
        except HTTPError as exc:
            return exc.code

    def test_a_web_page_cannot_change_memory(self):  # review, 2026-12-14: a no-cors POST from any tab
        self.assertEqual(self.status(self.post(f'/memory/delete?kind=fact&id={self.pref}', headers={})), 403)
        self.assertEqual(self.m.fact(self.pref)['status'], 'active')

    def test_a_foreign_host_name_cannot_read_memory(self):  # DNS rebinding
        for path in ('/memory.json', '/memory/episode?id=1'):
            self.assertEqual(self.status(Request(self.base + path, headers={'Host': 'evil.example:8765'})), 403)
        self.assertEqual(self.status(Request(self.base + '/memory.json', headers={'Host': 'shisans-mac-mini.local:8765'})), 200)
        self.assertEqual(self.status(Request(self.base + '/memory.json', headers={'Host': 'mini.tail1234.ts.net'})), 200)

    def test_page_and_masked_secrets(self):
        with urlopen(self.base + '/memory', timeout=2) as r:
            self.assertIn('Hollie Memory', r.read().decode('utf-8'))
        with urlopen(self.base + '/memory.json', timeout=2) as r:
            data = json.load(r)
        facts = {f['id']: f for f in data['facts']}
        self.assertEqual(facts[self.pref]['assertion'], 'Call him Sam.')
        self.assertNotIn('Maple2026', json.dumps(data))
        self.assertEqual(facts[self.secret]['assertion'], '[secret: wifi]')
        self.assertEqual(data['episodes'][0]['title'][:8], 'The wifi')

    def test_episode_text_is_redacted(self):
        with urlopen(self.base + '/memory/episode?id=1', timeout=2) as r:
            text = json.load(r)['text']
        self.assertIn('[secret]', text)
        self.assertNotIn('Maple2026', text)

    def test_retract_and_delete(self):
        with urlopen(self.post(f'/memory/retract?id={self.pref}'), timeout=2) as r:
            self.assertEqual(json.load(r), {'ok': True})
        self.assertEqual(self.m.fact(self.pref)['status'], 'retracted')
        with urlopen(self.post('/memory/delete?kind=episode&id=1'), timeout=2):
            pass
        self.assertIsNone(self.m.episode(1))
        with urlopen(self.post(f'/memory/delete?kind=fact&id={self.secret}'), timeout=2):
            pass
        self.assertIsNone(self.m.fact(self.secret))

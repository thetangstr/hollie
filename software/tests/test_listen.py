import socket
from threading import Thread
import time
import unittest

from hollie_assistant.audio import read_event, send_event
from hollie_assistant.listen import UtteranceCollector, WakeClient

LOUD = (2000).to_bytes(2, 'little', signed=True) * 1280   # 2560 bytes = 80 ms at 16 kHz
QUIET = b'\0\0' * 1280


class FakeWake:
    """One-connection-at-a-time Wyoming wake server for tests."""
    def __init__(self, detect_after=1, close_after_handshake=False):
        self.sock = socket.socket(); self.sock.bind(('127.0.0.1', 0)); self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.events, self.connections = [], 0
        self.detect_after, self.close_after_handshake = detect_after, close_after_handshake
        Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try: conn, _ = self.sock.accept()
            except OSError: return
            self.connections += 1
            f = conn.makefile('rwb', buffering=0); chunks = 0
            try:
                while True:
                    e = read_event(f); self.events.append(e['type'])
                    if e['type'] == 'audio-start' and self.close_after_handshake and self.connections == 1:
                        break
                    if e['type'] == 'audio-chunk':
                        chunks += 1
                        if chunks == self.detect_after:
                            send_event(f, 'detection', {'name': 'hey_jarvis_v0.1'})
            except Exception:
                pass
            f.close(); conn.close()


class ListenTests(unittest.TestCase):
    def feed_until(self, client, n=20):
        for _ in range(n):
            name = client.feed(QUIET)
            if name: return name
            time.sleep(0.02)
        return None

    def test_wake_handshake_and_detection(self):
        server = FakeWake()
        client = WakeClient(['hey_jarvis'], port=server.port, retry_s=0)
        self.assertEqual(self.feed_until(client), 'hey_jarvis_v0.1')
        self.assertEqual(server.events[:3], ['detect', 'audio-start', 'audio-chunk'])

    def test_wake_reconnects(self):
        server = FakeWake(detect_after=1, close_after_handshake=True)
        client = WakeClient(['hey_jarvis'], port=server.port, retry_s=0)
        self.assertEqual(self.feed_until(client, 50), 'hey_jarvis_v0.1')
        self.assertEqual(server.connections, 2)
        self.assertEqual(server.events.count('detect'), 2)

    def test_utterance_ends_after_silence(self):
        c = UtteranceCollector()
        chunks = [LOUD] * 7 + [QUIET] * 13   # ~0.56 s speech, then 1.04 s silence
        done = [c.feed(x) for x in chunks]
        self.assertTrue(done[-1]); self.assertFalse(any(done[:-1]))
        self.assertTrue(c.voiced)
        self.assertEqual(len(c.pcm), 20 * 2560)

    def test_utterance_cap_8s(self):
        c = UtteranceCollector()
        n = 0
        while not c.feed(LOUD): n += 1
        self.assertEqual(len(c.pcm), 100 * 2560)   # 8.0 s

    def test_no_speech_ends_unvoiced(self):
        c = UtteranceCollector()
        n = 1
        while not c.feed(QUIET): n += 1
        self.assertEqual(n, 50)   # 4.0 s
        self.assertFalse(c.voiced)

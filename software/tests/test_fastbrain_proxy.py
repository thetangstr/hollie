import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from hollie_assistant.fast_brain import FastBrain

spec = importlib.util.spec_from_file_location('fastbrain_proxy', Path(__file__).parents[1]/'studio/fastbrain_proxy.py')
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class Upstream(BaseHTTPRequestHandler):
    seen, mode = [], 'ok'
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        Upstream.seen.append((self.path, body, self.headers.get('Authorization')))
        if Upstream.mode == 'slow':
            time.sleep(1.5)
        if Upstream.mode == 'error':
            self.send_response(500); self.end_headers(); return
        if body.get('stream'):
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            for word in ('Can', 'berra.'):
                chunk = {'choices': [{'delta': {'content': word}}]}
                self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode()); self.wfile.flush()
                time.sleep(0.5)
            self.wfile.write(b'data: [DONE]\n\n'); return
        out = json.dumps({'choices': [{'message': {'role': 'assistant', 'content': 'Canberra.'}}]}).encode()
        self.send_response(200); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out)


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class ProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = serve(ThreadingHTTPServer(('127.0.0.1', 0), Upstream))
        handler = proxy.make_handler('secret-token', f'http://127.0.0.1:{cls.up.server_port}')
        cls.px = serve(ThreadingHTTPServer(('127.0.0.1', 0), handler))
        cls.url = f'http://127.0.0.1:{cls.px.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown(); cls.px.shutdown()

    def setUp(self):
        Upstream.seen.clear(); Upstream.mode = 'ok'

    def post(self, body, token='secret-token', path='/v1/chat/completions'):
        headers = {'Content-Type': 'application/json'}
        if token: headers['Authorization'] = f'Bearer {token}'
        return urlopen(Request(self.url+path, data=json.dumps(body).encode(), headers=headers), timeout=5)

    def test_rejects_missing_or_wrong_token(self):
        for token in (None, 'wrong'):
            with self.assertRaises(HTTPError) as e:
                self.post({'messages': []}, token=token)
            self.assertEqual(e.exception.code, 401)
        self.assertEqual(Upstream.seen, [])

    def test_only_chat_completions(self):
        with self.assertRaises(HTTPError) as e:
            self.post({}, path='/v1/models')
        self.assertEqual(e.exception.code, 404)

    def test_forwards_with_model_forced_and_tokens_capped(self):
        r = json.load(self.post({'model': 'some/other-model', 'max_tokens': 5000, 'messages': [{'role': 'user', 'content': 'hi'}]}))
        self.assertEqual(r['choices'][0]['message']['content'], 'Canberra.')
        path, body, auth = Upstream.seen[0]
        self.assertEqual((path, body['model'], body['max_tokens'], auth), ('/v1/chat/completions', 'default_model', 256, None))

    def test_streams_as_it_arrives(self):  # Pipecat's OpenAI client streams; the first words must not wait
        t0 = time.monotonic()
        r = self.post({'stream': True, 'max_tokens': 5000, 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(r.headers['Content-Type'], 'text/event-stream')
        first = r.readline()
        self.assertLess(time.monotonic() - t0, 0.45)  # before the upstream's second word (0.5 s later)
        self.assertIn(b'Can', first)
        rest = r.read()
        self.assertIn(b'berra.', rest)
        self.assertIn(b'[DONE]', rest)
        body = Upstream.seen[0][1]
        self.assertEqual((body['stream'], body['model'], body['max_tokens']), (True, 'default_model', 256))

    def test_rejects_a_negative_length(self):  # review: read(-1) would read without limit
        import http.client
        host, port = self.url.split('//')[1].split(':')
        c = http.client.HTTPConnection(host, int(port), timeout=5)
        c.putrequest('POST', '/v1/chat/completions')
        c.putheader('Authorization', 'Bearer secret-token')
        c.putheader('Content-Length', '-1')
        c.endheaders()
        self.assertEqual(c.getresponse().status, 400)
        c.close()

    def test_rejects_huge_bodies(self):
        with self.assertRaises(HTTPError) as e:
            self.post({'messages': [{'role': 'user', 'content': 'x' * 70000}]})
        self.assertEqual(e.exception.code, 413)

    def test_fast_brain_end_to_end_through_the_real_socket(self):
        fb = FastBrain(self.url, total_s=1.0, token='secret-token')
        self.assertEqual(fb.decide('capital of australia').text, 'Canberra.')
        self.assertEqual(FastBrain(self.url, total_s=1.0, token='nope').decide('x').kind, 'unavailable')
        Upstream.mode = 'slow'
        self.assertEqual(fb.decide('x').kind, 'slow')
        Upstream.mode = 'error'
        self.assertEqual(fb.decide('x').kind, 'unavailable')
        self.assertEqual(FastBrain('http://127.0.0.1:9', token='t').decide('x').kind, 'unavailable')


if __name__ == '__main__':
    unittest.main()

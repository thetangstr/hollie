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

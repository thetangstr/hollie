"""Gatekeeper in front of Hollie's fast-brain model server on the Studio.

The model server listens on localhost only. This proxy listens on the LAN and forwards a request only if it carries the
shared token. It accepts only chat completions, always uses Hollie's loaded model, caps reply length and request size.
Usage: python3 fastbrain_proxy.py TOKEN_FILE [--listen 0.0.0.0:18080] [--upstream http://127.0.0.1:18081]
"""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MAX_BODY = 64 * 1024
MAX_TOKENS = 256


def make_handler(token, upstream):
    expected = f'Bearer {token}'.encode()

    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # a connection that sends nothing is dropped, not held open

        def log_message(self, *args):
            pass

        def _reply(self, code, body=b''):
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._reply(404)

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get('Authorization', '').encode(), expected):
                return self._reply(401)
            if self.path != '/v1/chat/completions':
                return self._reply(404)
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                return self._reply(400)
            if length < 0:  # read(-1) would read without limit
                return self._reply(400)
            if length > MAX_BODY:
                return self._reply(413)
            try:
                body = json.loads(self.rfile.read(length))
                body['model'] = 'default_model'
                body['max_tokens'] = min(int(body.get('max_tokens') or MAX_TOKENS), MAX_TOKENS)
                stream = body.pop('stream', None) is True
                if stream:  # Pipecat's OpenAI client streams: pass the events on as they arrive
                    body['stream'] = True
            except (ValueError, TypeError, AttributeError):
                return self._reply(400)
            request = Request(upstream+'/v1/chat/completions', data=json.dumps(body).encode(),
                              headers={'Content-Type': 'application/json'})
            started = False  # once the stream's headers are out, an error can only end the connection
            try:
                with urlopen(request, timeout=30) as r:
                    if not stream:
                        return self._reply(200, r.read())
                    started = True
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()  # HTTP/1.0: the end of the stream is the end of the connection
                    while line := r.readline():
                        self.wfile.write(line)
                        self.wfile.flush()
                    return
            except HTTPError as e:
                return None if started else self._reply(e.code)
            except (URLError, OSError):
                return None if started else self._reply(502)

    return Handler


def main(argv):
    token = open(argv[0]).read().strip()
    listen = argv[argv.index('--listen')+1] if '--listen' in argv else '0.0.0.0:18080'
    upstream = argv[argv.index('--upstream')+1] if '--upstream' in argv else 'http://127.0.0.1:18081'
    host, port = listen.rsplit(':', 1)
    ThreadingHTTPServer((host, int(port)), make_handler(token, upstream)).serve_forever()


if __name__ == '__main__':
    main(sys.argv[1:])

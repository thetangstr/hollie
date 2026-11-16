"""Text-only metered provider boundary for every Hollie model request."""
from datetime import date
from http.server import BaseHTTPRequestHandler,HTTPServer
import hmac
import json
from urllib.error import HTTPError,URLError
from urllib.request import Request,urlopen

from .budget import Budget,BudgetError
from .config import read_secret

ALLOWED_TOOLS=frozenset(['family_calendar_today','mcp_hollie_calendar_family_calendar_today'])


class ProxyError(RuntimeError):
    pass


class ModelProxy:
    def __init__(self,settings,upstream=None):
        self.settings=settings
        self.upstream=upstream or self._google
        self.budget=Budget(settings.state_dir/'model-budget.sqlite',settings.monthly_limit_micro,
                           settings.input_price,settings.output_price)

    def _google(self,payload):
        req=Request('https://generativelanguage.googleapis.com/v1beta/openai/chat/completions',
            data=json.dumps(payload).encode(),headers={'Content-Type':'application/json',
            'Authorization':'Bearer '+read_secret(self.settings.model_key_file)})
        try:
            with urlopen(req,timeout=20) as response:return json.load(response)
        except HTTPError as exc:raise ProxyError(f'Model HTTP {exc.code}; no retry or provider fallback.') from None
        except (OSError,URLError,ValueError):raise ProxyError('Model request failed; reservation retained.') from None

    def complete(self,body):
        try:
            if date.today()>date.fromisoformat(self.settings.pricing_valid_until):raise ValueError()
        except (TypeError,ValueError):raise ProxyError('Model prices need verification before requests.') from None
        if not isinstance(body,dict) or body.get('model')!=self.settings.model or body.get('stream'):
            raise ProxyError('Only the configured non-streaming model is available.')
        if set(body)-{'model','messages','tools','tool_choice','max_tokens','max_completion_tokens',
                      'temperature','top_p','stream','parallel_tool_calls','reasoning_effort'}:
            raise ProxyError('Unreviewed model request fields denied.')
        messages=body.get('messages')
        if not isinstance(messages,list):raise ProxyError('Invalid model messages.')
        for message in messages:
            if not isinstance(message,dict) or not isinstance(message.get('content',''),(str,type(None))):
                raise ProxyError('Only text messages are enabled for the calendar pilot.')
        for tool in body.get('tools',[]):
            if (not isinstance(tool,dict) or tool.get('type')!='function'
                or tool.get('function',{}).get('name') not in ALLOWED_TOOLS):
                raise ProxyError('Undeclared model tool denied.')
        payload=dict(body)
        payload.pop('max_completion_tokens',None)
        payload.update(max_tokens=self.settings.max_output_tokens,stream=False,reasoning_effort='low')
        wire=json.dumps(payload,ensure_ascii=False).encode()
        if len(wire)>65536:raise ProxyError('Model request exceeds pilot context limit.')
        # UTF-8 byte count plus conservative serializer overhead; no cache discounts.
        # Unexpected provider overrun is accounted for and locks subsequent requests.
        try:reservation=self.budget.reserve(len(wire)+4096,self.settings.max_output_tokens)
        except BudgetError as exc:raise ProxyError(str(exc)) from None
        try:
            result=self.upstream(payload)
            self.budget.reconcile(reservation,result.get('usage',{}))
            return result
        except BudgetError as exc:raise ProxyError(str(exc)) from None
        except Exception:
            self.budget.block('unresolved model request')
            raise ProxyError('Model request outcome uncertain; further requests blocked for review.') from None


def serve(settings):
    settings.validate()
    if not settings.live_enabled:raise ProxyError('Live model access is disabled in configuration.')
    proxy=ModelProxy(settings)
    key=read_secret(settings.profile_home/'secrets/proxy.key')
    read_secret(settings.model_key_file)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            authorized=hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+key)
            if not authorized:self.send_error(401);return
            if self.path!='/v1/chat/completions':self.send_error(404);return
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=65536:raise ProxyError('Invalid request size.')
                body=json.loads(self.rfile.read(size))
                result=proxy.complete(body)
                data=json.dumps(result).encode();status=200
            except (ProxyError,ValueError,TypeError):
                # No provider bodies, prompts, headers or credentials in HTTP errors.
                data=b'{"error":{"message":"Model request blocked; check local readiness and usage status."}}';status=503
            self.send_response(status);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)

    server=HTTPServer(('127.0.0.1',8791),Handler)
    try:server.serve_forever()
    finally:server.server_close()

"""Owner-driven local Google Calendar OAuth. No pasted codes or broad scopes."""
import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler,HTTPServer
import json
from pathlib import Path
import secrets
import time
from urllib.parse import urlencode,urlsplit,parse_qs
from urllib.request import Request,urlopen

from .calendar import SCOPES, WRITE_SCOPES
from .config import private_write


class OAuthError(RuntimeError):
    pass


def authorization_url(client_id,redirect_uri,state,verifier,write=False):
    scopes=WRITE_SCOPES if write else SCOPES
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    return 'https://accounts.google.com/o/oauth2/v2/auth?'+urlencode({
        'client_id':client_id,'redirect_uri':redirect_uri,'response_type':'code',
        'scope':' '.join(sorted(scopes)),'state':state,'code_challenge':challenge,
        'code_challenge_method':'S256','access_type':'offline','prompt':'consent'})


def validate_callback(path,state):
    parsed=urlsplit(path);q=parse_qs(parsed.query)
    if (parsed.path!='/callback' or not hmac.compare_digest(q.get('state',[''])[0],state)
            or 'error' in q or not q.get('code',[''])[0]):
        raise OAuthError('Authorization was not completed for this setup session.')
    return q['code'][0]


def setup_calendar(settings,client_path,write=False):
    scopes=WRITE_SCOPES if write else SCOPES
    try:client=json.loads(Path(client_path).read_text())['installed']
    except (OSError,ValueError,KeyError):raise OAuthError('A Google Desktop-app OAuth client JSON file is required.') from None
    verifier=secrets.token_urlsafe(48);state=secrets.token_urlsafe(32);result={}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            try:result['code']=validate_callback(self.path,state);status=200;message=b'Calendar authorization received. Return to your terminal.'
            except OAuthError:status=400;message=b'Authorization failed. Return to your terminal.'
            self.send_response(status);self.send_header('Content-Type','text/plain')
            self.send_header('Content-Length',str(len(message)));self.end_headers();self.wfile.write(message)

    server=HTTPServer(('127.0.0.1',0),Handler);server.timeout=1
    redirect=f'http://127.0.0.1:{server.server_port}/callback'
    perm='Calendar READ/WRITE' if write else 'Calendar READ'
    print(f'Open this URL in the Mac mini browser. Verify the {perm} permissions; sign in directly with Google.')
    print(authorization_url(client['client_id'],redirect,state,verifier,write=write),flush=True)
    deadline=time.monotonic()+180
    try:
        while not result and time.monotonic()<deadline:server.handle_request()
    finally:server.server_close()
    if not result.get('code'):raise OAuthError('Authorization timed out; no token saved.')
    body=urlencode({'client_id':client['client_id'],'client_secret':client['client_secret'],
        'code':result['code'],'code_verifier':verifier,'redirect_uri':redirect,'grant_type':'authorization_code'}).encode()
    try:
        with urlopen(Request('https://oauth2.googleapis.com/token',data=body,
                headers={'Content-Type':'application/x-www-form-urlencoded'}),timeout=10) as response:token=json.load(response)
        if set(token.get('scope','').split())!=scopes or not token.get('refresh_token'):
            raise OAuthError('Exact requested scopes and an offline token are required; token was not saved.')
        token.update(scopes=sorted(scopes),client_id=client['client_id'],client_secret=client['client_secret'],
            expires_at=time.time()+int(token['expires_in']))
        private_write(settings.calendar_token_file,json.dumps(token))
    except OAuthError:raise
    except Exception:raise OAuthError('Token exchange failed; no credentials printed.') from None

"""Read-only, allowlisted Google Calendar access with complete pagination."""
from dataclasses import dataclass, asdict
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import time as clock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .config import private_write

SCOPES = frozenset(['https://www.googleapis.com/auth/calendar.events.readonly',
                    'https://www.googleapis.com/auth/calendar.calendarlist.readonly'])
WRITE_SCOPES = frozenset(['https://www.googleapis.com/auth/calendar.events',
                          'https://www.googleapis.com/auth/calendar.calendarlist.readonly'])
ALLOWED_SCOPES = (SCOPES, WRITE_SCOPES)


ALL='*'  # calendar_id meaning every calendar the account can read


class CalendarError(RuntimeError):
    pass


def day_bounds(day, timezone_name):
    if type(day) is not date: raise CalendarError('A local calendar date is required.')
    zone=ZoneInfo(timezone_name)
    return (datetime.combine(day,time.min,zone).isoformat(),
            datetime.combine(day+timedelta(days=1),time.min,zone).isoformat())


@dataclass(frozen=True)
class CalendarDay:
    ok: bool
    calendar_id: str
    calendar_name: str
    day: str
    timezone: str
    fetched_at: str
    events: list
    error: str = ''


class TokenSource:
    def __init__(self,path): self.path=Path(path)

    def access_token(self):
        try:
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
                raise CalendarError('insecure_credentials')
            data=json.loads(self.path.read_text())
        except (OSError,ValueError): raise CalendarError('calendar_not_authorized') from None
        scopes=data.get('scopes',[])
        if isinstance(scopes,str):scopes=scopes.split()
        if set(scopes) not in ALLOWED_SCOPES:raise CalendarError('calendar_scope_mismatch')
        if data.get('expires_at',0) > clock.time()+60 and data.get('access_token'):
            return data['access_token']
        try:
            body=urlencode({'grant_type':'refresh_token','refresh_token':data['refresh_token'],
                'client_id':data['client_id'],'client_secret':data['client_secret']}).encode()
            req=Request('https://oauth2.googleapis.com/token',data=body,
                        headers={'Content-Type':'application/x-www-form-urlencoded'})
            with urlopen(req,timeout=8) as response:fresh=json.load(response)
            if 'scope' in fresh and set(fresh['scope'].split()) not in ALLOWED_SCOPES:
                raise CalendarError('calendar_scope_mismatch')
            data['access_token']=fresh['access_token']
            data['expires_at']=clock.time()+int(fresh['expires_in'])
            private_write(self.path,json.dumps(data))
            return data['access_token']
        except (KeyError,ValueError,HTTPError,URLError,TimeoutError):
            raise CalendarError('calendar_authorization_expired') from None


def rs256_sign(private_key_pem, data):
    """RS256 (RSASSA-PKCS1-v1_5 with SHA-256), as Google's service-account JWTs require."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
    return key.sign(data, padding.PKCS1v15(), hashes.SHA256())


def _b64url(raw):
    import base64
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def _post_form(url, body):
    req = Request(url, data=body, headers={'Content-Type': 'application/x-www-form-urlencoded'})
    with urlopen(req, timeout=8) as response:
        return json.load(response)


class ServiceAccountTokenSource:
    """Hollie's robot account: reads only calendars shared with it, read-only scopes, never needs re-consent."""
    def __init__(self, path, post=_post_form, clock=clock.time, signer=rs256_sign):
        self.path, self.post, self.clock, self.signer = Path(path), post, clock, signer
        self.token, self.expires_at = None, 0

    def access_token(self):
        if self.token and self.expires_at > self.clock() + 60:
            return self.token
        try:
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
                raise CalendarError('insecure_credentials')
            key = json.loads(self.path.read_text())
            now = int(self.clock())
            claims = {'iss': key['client_email'], 'scope': ' '.join(sorted(SCOPES)), 'aud': key['token_uri'],
                      'iat': now, 'exp': now + 3600}
            unsigned = (_b64url(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode()) + '.' +
                        _b64url(json.dumps(claims).encode()))
            assertion = unsigned + '.' + _b64url(self.signer(key['private_key'], unsigned.encode()))
            fresh = self.post(key['token_uri'], urlencode({
                'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion': assertion}).encode())
            self.token, self.expires_at = fresh['access_token'], now + int(fresh['expires_in'])
            return self.token
        except CalendarError:
            raise
        except Exception:  # missing file, bad key, network, Google refused: never treated as an empty calendar
            raise CalendarError('calendar_authorization_expired') from None


class GoogleCalendarHTTP:
    def __init__(self,tokens):self.tokens=tokens

    def __call__(self,path,params):
        if not path.startswith('/users/me/calendarList') and not (path.startswith('/calendars/') and path.endswith('/events')):
            raise CalendarError('calendar_endpoint_denied')
        req=Request('https://www.googleapis.com/calendar/v3'+path+'?'+urlencode(params),
            headers={'Authorization':'Bearer '+self.tokens.access_token()},method='GET')
        try:
            with urlopen(req,timeout=8) as response:return json.load(response)
        except HTTPError as exc:
            raise CalendarError({401:'calendar_authorization_expired',403:'calendar_access_denied',
                404:'calendar_not_found',429:'calendar_rate_limited'}.get(exc.code,'calendar_unavailable')) from None
        except (URLError,TimeoutError,ValueError):raise CalendarError('calendar_unavailable') from None

    def post(self,path,body):
        if not (path.startswith('/calendars/') and path.endswith('/events')):
            raise CalendarError('calendar_endpoint_denied')
        req=Request('https://www.googleapis.com/calendar/v3'+path,
            data=json.dumps(body).encode(),
            headers={'Authorization':'Bearer '+self.tokens.access_token(),'Content-Type':'application/json'},
            method='POST')
        try:
            with urlopen(req,timeout=8) as response:return json.load(response)
        except HTTPError as exc:
            raise CalendarError({401:'calendar_authorization_expired',403:'calendar_write_not_authorized',
                404:'calendar_not_found',429:'calendar_rate_limited'}.get(exc.code,'calendar_unavailable')) from None
        except (URLError,TimeoutError,ValueError):raise CalendarError('calendar_unavailable') from None


class CalendarService:
    def __init__(self,get,selected_id,calendar_name='Family'):
        self.get=get
        self.selected_id=selected_id
        self.calendar_name=calendar_name

    def _pages(self,path,params):
        seen=set()
        for _ in range(100):
            result=self.get(path,params)
            if not isinstance(result,dict) or 'error' in result:raise CalendarError('calendar_invalid_response')
            items=result.get('items',[])
            if not isinstance(items,list):raise CalendarError('calendar_invalid_response')
            yield from items
            token=result.get('nextPageToken')
            if not token:return
            if not isinstance(token,str) or token in seen:raise CalendarError('calendar_pagination_failed')
            seen.add(token)
            params=dict(params,pageToken=token)
        raise CalendarError('calendar_page_limit')

    def list_calendars(self):
        return [{'id':item['id'],'name':str(item.get('summary','Unnamed calendar'))[:160],
            'timezone':item.get('timeZone'),'access_role':item.get('accessRole')}
            for item in self._pages('/users/me/calendarList',{'maxResults':250})]

    def list_day(self,calendar_id,day,timezone_name):
        return self.list_range(calendar_id,day,1,timezone_name)

    def list_range(self,calendar_id,day,days,timezone_name):
        now=datetime.now(timezone.utc).isoformat()
        events=[]
        try:
            if not self.selected_id or calendar_id != self.selected_id:raise CalendarError('calendar_not_selected_or_denied')
            start,_=day_bounds(day,timezone_name)
            _,end=day_bounds(day+timedelta(days=days-1),timezone_name)
            params={'timeMin':start,'timeMax':end,'timeZone':timezone_name,'singleEvents':'true',
                    'orderBy':'startTime','showDeleted':'false','maxResults':250}
            if calendar_id==ALL:  # every calendar the account can read, each event once; any failure fails the read
                seen=set()
                for cal in self.list_calendars():
                    if cal['access_role'] not in ('owner','writer','reader'):continue  # free/busy has no details
                    for e in self._events(cal['id'],params):
                        key=e.pop('uid') or (e['summary'],e['start'])
                        if key not in seen:seen.add(key);events.append(dict(e,calendar=cal['name']))
                events.sort(key=lambda e:e['start'])
                return CalendarDay(True,calendar_id,self.calendar_name,day.isoformat(),timezone_name,now,events)
            for e in self._events(calendar_id,params):
                e.pop('uid');events.append(e)
            return CalendarDay(True,calendar_id,self.calendar_name,day.isoformat(),timezone_name,now,events)
        except (CalendarError,TimeoutError,ValueError,KeyError,TypeError) as exc:
            error=str(exc) if isinstance(exc,CalendarError) else 'calendar_unavailable'
            return CalendarDay(False,calendar_id,self.calendar_name,str(day),timezone_name,now,[],error)

    def _events(self,calendar_id,params):
            for item in self._pages('/calendars/'+quote(calendar_id,safe='')+'/events',params):
                if item.get('status')=='cancelled':continue
                begin,finish=item.get('start',{}),item.get('end',{})
                all_day='date' in begin
                if not (begin.get('date') or begin.get('dateTime')) or not (finish.get('date') or finish.get('dateTime')):
                    raise CalendarError('calendar_invalid_event')
                private=item.get('visibility')=='private'
                clean={'id':str(item.get('id','')),'summary':'Private event' if private else str(item.get('summary','Untitled event'))[:240],
                    'start':begin.get('date') if all_day else begin.get('dateTime'),
                    'end':finish.get('date') if all_day else finish.get('dateTime'),'all_day':all_day,
                    'location':'' if private else str(item.get('location',''))[:240],
                    'source_url':item.get('htmlLink',''),'recurrence_id':item.get('recurringEventId'),
                    'uid':item.get('iCalUID')}
                yield clean

    def create_event(self,calendar_id,summary,start_dt,end_dt,timezone_name):
        """Create a timed event on the selected calendar (or 'primary' when selected_id is '*')."""
        summary=str(summary or '').strip()[:240]
        if not summary:
            return {'ok':False,'error':'missing_title'}
        post_fn=getattr(self.get,'post',None)
        if post_fn is None:
            return {'ok':False,'error':'calendar_write_not_supported'}
        target='primary' if (not calendar_id or calendar_id==ALL) else calendar_id
        body={
            'summary':summary,
            'start':{'dateTime':start_dt.isoformat(),'timeZone':timezone_name},
            'end':{'dateTime':end_dt.isoformat(),'timeZone':timezone_name},
        }
        try:
            created=post_fn('/calendars/'+quote(target,safe='')+'/events',body)
            return {'ok':True,'id':str(created.get('id','')),'summary':str(created.get('summary',summary))}
        except CalendarError as exc:
            return {'ok':False,'error':str(exc)}
        except Exception:
            return {'ok':False,'error':'calendar_unavailable'}


def calendar_tool(service,arguments,timezone_name):
    if not isinstance(arguments,dict) or set(arguments)-{'day'}:
        raise CalendarError('Only the requested day may be supplied; calendar writes/selectors are denied.')
    try:
        day=date.fromisoformat(arguments['day']) if arguments.get('day') else datetime.now(ZoneInfo(timezone_name)).date()
    except (ValueError,TypeError):raise CalendarError('Invalid local date.') from None
    return asdict(service.list_day(service.selected_id,day,timezone_name))

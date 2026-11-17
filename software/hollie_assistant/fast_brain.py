"""Fast first responder: a small model on the Mac Studio (mlx_lm.server, OpenAI chat API).

It answers simple questions itself or hands them on; its tool calls are checked by Hollie before anything happens.
Never raises; anything that goes wrong is 'unavailable', and Hollie carries on exactly as before.
"""
from dataclasses import dataclass, field
import http.client
import io
import json
import re
import socket
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from .persona import ABOUT

SYSTEM = ("You are Hollie, a friendly home robot that lives with a family. " + ABOUT +
          "You are spoken to by voice and your reply is "
          "read aloud. If you can answer from general knowledge, reply in one or two short plain sentences with no "
          "markdown. If the request needs a tool, call exactly one tool and say nothing else. Use look only for "
          "questions about what or who is in front of you right now. Use control_home for any light, thermostat, TV, "
          "speaker or vacuum in any room; never decide yourself which devices exist, and never say you turned, set, "
          "started or cleaned anything: only control_home does that. Use ask_big_brain for "
          "anything that needs current information (weather, news, scores, prices), medical, legal or money advice, "
          "long planning, or anything you are not sure about. "
          "Never give medical, legal, financial or investment advice yourself, not even a refusal: call "
          "ask_big_brain. People may speak English, Mandarin Chinese, or mix both. Reply in the language the person used.")


def _tool(name, description, properties, required):
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': properties, 'required': required}}}


TOOLS = [
    _tool('ask_big_brain', 'Hand the question to a larger, slower cloud model.', {}, []),  # no arguments: faster
    _tool('get_calendar', 'Read the shared family calendar for one day.',
          {'day': {'type': 'string', 'enum': ['today', 'tomorrow']}}, ['day']),
    _tool('look', 'Take a photo with the head camera and answer a question about what is visible right now.',
          {'question': {'type': 'string'}}, ['question']),
    _tool('control_home', 'Check or change the house: whether lights are on, turning lights on or off or dimming '
          'them, the thermostat, TVs and speakers (play, pause, volume), or the robot vacuum.', {}, []),
]
NAMES = [t['function']['name'] for t in TOOLS]
# A small model that refuses ("I cannot provide financial advice") should have handed off instead.
REFUSAL = re.compile(r"\bI(?:'m| am)? ?(?:cannot|can't|can not|am not able to|'m not able to|am unable to|'m unable to|"
                     r"not able to) (?:provide|give|offer|diagnose|recommend|advise)\b"
                     r"|\bI(?:'m| am) not (?:a |an )?(?:doctor|lawyer|financial|medical|licensed|qualified)\b"
                     r"|\bas an AI\b", re.I)
MARKUP = re.compile(r'</?\s*(?:think|tool_call|function)', re.I)  # reasoning or tool syntax must never be spoken


@dataclass(frozen=True)
class Decision:
    kind: str          # 'answer' | 'handoff' | 'slow' (timed out) | 'unavailable' (off or broken)
    text: str = ''
    tool: str = ''
    args: dict = field(default_factory=dict, hash=False)  # the tool's arguments, e.g. which device to switch


def _args(raw):
    """Tool arguments as a dict; unreadable ones are empty (Hollie then falls back, never guesses)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _tool_in_content(text):
    """(name, arguments) of the first JSON object in text that names a tool, or (None, {})."""
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != '{':
            continue
        try:
            obj, _ = decoder.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get('name'), str):
            return obj['name'], _args(obj.get('arguments', obj.get('parameters', {})))
    return None, {}


class FastBrain:
    def __init__(self, url, connect_s=0.4, total_s=2.5, opener=None, token=''):
        self.url, self.connect_s, self.total_s, self.token = url.rstrip('/'), connect_s, total_s, token
        self.opener = opener or self._open

    def _open(self, request, timeout):
        parts = urlsplit(request.full_url)
        sock = socket.create_connection((parts.hostname, parts.port or 80), timeout=self.connect_s)
        sock.settimeout(timeout)
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80)
        conn.sock = sock
        try:
            conn.request('POST', parts.path, body=request.data, headers=dict(request.header_items()))
            response = conn.getresponse()
            body = response.read()
            if response.status != 200:
                raise HTTPError(request.full_url, response.status, response.reason, response.headers, None)
            return io.BytesIO(body)
        finally:
            conn.close()

    @staticmethod
    def _earlier(history):
        """Chat turns for (question, answer) or (question, answer, tool, args). A house action is shown as the tool
        call it was, with its result: shown as plain text, the model copies the confirmation without acting."""
        out = []
        for i, (q, a, *call) in enumerate(history):
            out.append({'role': 'user', 'content': q})
            if call:
                name, args = call
                out += [{'role': 'assistant', 'content': '', 'tool_calls': [{'id': f'call{i}', 'type': 'function',
                         'function': {'name': name, 'arguments': json.dumps(args)}}]},
                        {'role': 'tool', 'tool_call_id': f'call{i}', 'content': a}]
            else:
                out.append({'role': 'assistant', 'content': a})
        return out

    def _ask(self, question, history=(), tools=None):
        earlier = self._earlier(history)
        body = {'model': 'default_model', 'messages': [{'role': 'system', 'content': SYSTEM}, *earlier,
                                                       {'role': 'user', 'content': question}],
                'tools': tools or TOOLS, 'max_tokens': 320, 'temperature': 0}  # room for a tool call naming many devices
        request = Request(self.url+'/v1/chat/completions', data=json.dumps(body).encode(),
                          headers={'Content-Type': 'application/json',
                                   **({'Authorization': f'Bearer {self.token}'} if self.token else {})}, method='POST')
        with self.opener(request, self.total_s) as f:
            return json.load(f)['choices'][0]['message']

    def decide(self, question, history=(), tools=None):
        """history: recent (question, spoken answer) pairs, oldest first. tools: replaces TOOLS (e.g. with the
        house's live device list)."""
        if not self.url:
            return Decision('unavailable')
        try:
            message = self._ask(question, history, tools)
        except Exception as exc:  # Hollie carries on without the fast brain
            reason = getattr(exc, 'reason', exc)
            if isinstance(exc, (TimeoutError, socket.timeout)) or isinstance(reason, (TimeoutError, socket.timeout)):
                return Decision('slow')  # Studio busy: still worth a bridge line before agy
            return Decision('unavailable')
        try:
            return self._interpret(message)
        except Exception:  # an odd reply shape is the server's problem, not the household's
            return Decision('unavailable')

    @staticmethod
    def _interpret(message):
        if not isinstance(message, dict):
            raise ValueError('message')
        calls = message.get('tool_calls') or []
        content = message.get('content') or ''
        if not isinstance(calls, list) or not isinstance(content, str):
            raise ValueError('shape')
        if calls:
            fn = calls[0].get('function') if isinstance(calls[0], dict) else None
            name = fn.get('name') if isinstance(fn, dict) else None
            if not isinstance(name, str):
                raise ValueError('tool call')
            return Decision('handoff', '', name, _args(fn.get('arguments', {})))
        text = content.strip()
        if MARKUP.search(text) or text.startswith(('{', '[')):
            name, args = _tool_in_content(text)
            return Decision('handoff', '', name or '', args)
        if not text:
            return Decision('handoff')
        if REFUSAL.search(text):
            return Decision('handoff', '', 'refusal')
        return Decision('answer', text)

    def opinion(self, question):
        d = self.decide(question)
        if d.kind == 'slow':
            return 'unavailable'
        if d.kind == 'handoff':
            return d.tool or 'ask_big_brain'
        return d.kind

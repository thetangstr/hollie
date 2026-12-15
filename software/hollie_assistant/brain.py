"""Antigravity CLI (agy) as Hollie's answer engine, on the owner's Pro allowance.

Every call carries its own locked-down settings: no paid credits, read-only access
to the work folder, and no writes, commands, web or MCP tools.
"""
from dataclasses import dataclass
import json
import re
import subprocess
import time

from .persona import ABOUT_BIG, ABOUT_BIG_MEMORY

PREAMBLE = ("You are Hollie, a friendly household robot. Answer in one or two short spoken "
            "sentences in plain words: no markdown, lists or links. ")


NO_PHOTO = ("No photo is attached to this question, so you cannot see anything right now; if it needs your eyes, "
            "ask the person to say \"Hollie, what do you see?\" ")


def preamble(settings, memory=False):
    """What Hollie tells agy before every question: style, web search for current facts, home, language."""
    about = ABOUT_BIG_MEMORY if memory else ABOUT_BIG
    text = PREAMBLE + about + ("For anything current (weather, news, scores, prices, opening hours) search the web first. ")
    if settings.home_location:
        text += f"The household is in {settings.home_location}. "
    return text + "Reply in the same language the person used. Question: "


DENY = ['write_file(*)', 'command(*)', 'unsandboxed(*)', 'read_url(*)', 'execute_url(*)',
        'download_url(*)', 'mcp(*)', 'browser(*)', 'subagent(*)', 'invoke_subagent(*)']
# browser/subagent added after a live probe (2026-11-16): the image-generator subagent ran despite the other denies


@dataclass(frozen=True)
class BrainReply:
    ok: bool
    text: str
    conversation_id: str
    error: str


def agy_settings(work_dir):
    return {'useG1Credits': False, 'toolPermission': 'request-review',
            'permissions': {'allow': [f'read_file({work_dir}/)'], 'deny': list(DENY)}}


def agy_command(settings, prompt, conversation, model=None):
    cmd = [str(settings.agy), '--settings', json.dumps(agy_settings(settings.work_dir)),
           '--model', model or settings.model, '--output-format', 'json',
           '--print-timeout', f'{settings.print_timeout_s}s']
    if conversation:
        cmd += ['--conversation', conversation]
    return cmd + ['-p', prompt]


def vision_prompt(frame_name, question):
    return (f"Open {frame_name} in the current folder with your file-reading tool (no terminal commands); "
            f"it is a fresh photo from your camera. {question}")


def _classify(text):
    t = text.lower()
    if any(k in t for k in ('quota', 'resource_exhausted', 'rate limit', 'limit reached')):
        return 'quota'
    if any(k in t for k in ('not logged', 'sign in', 'authentication required')):
        return 'auth'
    return ''


def parse_reply(stdout, stderr, returncode):
    try:
        data = json.loads(stdout)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return BrainReply(False, '', '', _classify(stderr) or 'failed')
    status = data.get('status')
    conv = str(data.get('conversation_id') or '')
    text = str(data.get('response') or '').strip()
    if status == 'SUCCESS':
        return BrainReply(True, text, conv, '') if text else BrainReply(False, '', conv, 'empty')
    if status in ('CANCELED', 'INTERRUPTED'):
        return BrainReply(False, '', conv, 'timeout')
    return BrainReply(False, '', conv, _classify(f"{data.get('error', '')} {stderr}") or 'failed')


def speakable(text, limit=400):
    t = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', text)
    t = re.sub(r'(https?|file)://\S+', '', t)
    t = re.sub(r'^\s*[-#>]+\s*', '', t, flags=re.M)
    t = re.sub(r'[*#`_]', '', t)
    t = ' '.join(t.split())
    if len(t) <= limit:
        return t
    cut = t[:limit]
    end = max(cut.rfind('. '), cut.rfind('! '), cut.rfind('? '), cut.rfind('.'), cut.rfind('!'), cut.rfind('?'))
    if end > 0:
        return cut[:end+1].strip()
    return cut.rsplit(' ', 1)[0].rstrip(',;:') + '.'


class Brain:
    def __init__(self, settings, popen=subprocess.Popen, memory=False):
        self.settings = settings
        self.popen = popen
        self.memory = memory  # the Pipecat Hollie remembers: her backup brain is told so

    def ask(self, question, frame, conversation, cancel, model=None):
        prompt = preamble(self.settings, self.memory) + (vision_prompt(frame.name, question) if frame else NO_PHOTO + question)
        proc = self.popen(agy_command(self.settings, prompt, conversation, model), cwd=self.settings.work_dir,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + self.settings.print_timeout_s + 5
        while proc.poll() is None:
            if cancel.is_set() or time.monotonic() > deadline:
                proc.kill()
                proc.communicate(timeout=5)
                return BrainReply(False, '', '', 'cancelled' if cancel.is_set() else 'timeout')
            time.sleep(0.05)
        out, err = proc.communicate(timeout=5)
        if cancel.is_set():
            return BrainReply(False, '', '', 'cancelled')
        return parse_reply(out, err, proc.returncode)

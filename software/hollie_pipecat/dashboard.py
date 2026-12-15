"""In-memory live receiving dashboard for Hollie on the Mac mini M1.

Serves a self-contained localhost page (GET /), JSON snapshot (GET /state), SSE stream (GET /events),
and test-listen / stop / clear actions (POST /listen, POST /stop, POST /clear). Everything stays in memory only.
"""
from collections import deque
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import threading
import time

log = logging.getLogger('hollie_pipecat')


def rms_dbfs(rms):
    """Approximate dBFS for 16-bit PCM RMS (0..32768)."""
    if rms <= 0:
        return -90.0
    return round(20.0 * math.log10(min(rms, 32768.0) / 32768.0), 1)


class DashboardState:
    """Thread-safe, in-memory state + ring buffer of recent audio levels and pipeline events."""

    def __init__(self, meta=None, live_fn=None, clock=time.monotonic, wall_clock=time.time,
                 max_events=100, max_samples=150, sample_interval_s=0.1):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._clock = clock
        self._wall_clock = wall_clock
        self._live_fn = live_fn or (lambda: {})
        self._max_samples = max_samples
        self._sample_interval_s = sample_interval_s

        self.meta = dict(meta or {})
        self.events = deque(maxlen=max_events)
        self.history = deque(maxlen=max_samples)
        self._bucket_ts = None
        self._bucket_peak = 0
        self.seq = 0

        self.rms = 0
        self.dbfs = -90.0
        self.overflows = 0
        self.chunks = 0
        self.last_audio_ts = None

        self.last_wake_at = None
        self.last_wake_name = None
        self.last_heard = ''
        self.last_heard_at = None
        self.last_verdict = None
        self.last_tool = None
        self.last_reply = ''
        self.last_error = ''

    def record_audio(self, rms, overflows=0, chunks=0):
        """Called per audio chunk (50 Hz). Zero disk I/O; buckets history at 10 Hz."""
        rms = int(max(0, rms))
        now = self._clock()
        wall = self._wall_clock()
        with self._lock:
            self.rms = rms
            self.dbfs = rms_dbfs(rms)
            self.overflows = int(overflows)
            self.chunks = int(chunks)
            self.last_audio_ts = now
            if self._bucket_ts is None:
                self._bucket_ts = now
                self._bucket_peak = rms
            elif now - self._bucket_ts >= self._sample_interval_s:
                self.history.append({'t': round(wall, 2), 'rms': self._bucket_peak})
                self._bucket_ts = now
                self._bucket_peak = rms
            else:
                if rms > self._bucket_peak:
                    self._bucket_peak = rms

    def emit(self, kind, summary, **detail):
        wall = self._wall_clock()
        at = datetime.fromtimestamp(wall).strftime('%H:%M:%S.%f')[:-5]
        clean = {k: v for k, v in detail.items() if v is not None}
        with self._cond:
            self.seq += 1
            entry = {'seq': self.seq, 'at': at, 'ts': round(wall, 3), 'kind': kind, 'summary': summary, **clean}
            self.events.append(entry)
            if kind == 'wake':
                self.last_wake_at = at
                self.last_wake_name = clean.get('name') or 'wake'
            elif kind == 'stt' and not clean.get('filtered'):
                self.last_heard = clean.get('text', summary)
                self.last_heard_at = at
            elif kind == 'gate':
                self.last_verdict = clean.get('verdict', summary)
            elif kind == 'tool':
                self.last_tool = clean.get('tool', summary)
            elif kind == 'reply':
                self.last_reply = clean.get('text', summary)
            elif kind == 'error':
                self.last_error = summary
            self._cond.notify_all()
        return entry

    def clear_events(self):
        with self._cond:
            self.events.clear()
            self.seq += 1
            self._cond.notify_all()

    def wait_for_change(self, seen_seq, timeout_s=0.15):
        with self._cond:
            if self.seq != seen_seq:
                return self.seq
            self._cond.wait(timeout=timeout_s)
            return self.seq

    def snapshot(self):
        now = self._clock()
        live = {}
        try:
            live = dict(self._live_fn() or {})
        except Exception:
            live = {}
        with self._lock:
            hist = list(self.history)
            if self._bucket_ts is not None:
                hist.append({'t': round(self._wall_clock(), 2), 'rms': self._bucket_peak})
            recent = hist[-20:]
            peak_2s = max((s['rms'] for s in recent), default=self.rms)
            age_s = round(now - self.last_audio_ts, 2) if self.last_audio_ts is not None else None
            return {
                'seq': self.seq,
                'server_time': datetime.fromtimestamp(self._wall_clock()).strftime('%H:%M:%S'),
                'meta': dict(self.meta),
                'audio': {
                    'rms': self.rms,
                    'peak_2s': peak_2s,
                    'dbfs': self.dbfs,
                    'overflows': self.overflows,
                    'chunks': self.chunks,
                    'age_s': age_s,
                    'history': hist,
                },
                'pipeline': {
                    **live,
                    'last_wake_at': self.last_wake_at,
                    'last_wake_name': self.last_wake_name,
                    'last_heard': self.last_heard,
                    'last_heard_at': self.last_heard_at,
                    'last_verdict': self.last_verdict,
                    'last_tool': self.last_tool,
                    'last_reply': self.last_reply,
                    'last_error': self.last_error,
                },
                'events': list(self.events),
            }


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hollie Live Hearing</title>
<style>
  :root {
    --bg: #0d1117; --card: #161b22; --border: #30363d; --text: #e6edf3; --muted: #8b949e;
    --green: #3fb950; --teal: #2dd4bf; --blue: #58a6ff; --amber: #d29922; --red: #f85149; --purple: #bc8cff;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", system-ui, sans-serif;
         background: var(--bg); color: var(--text); padding: 16px; line-height: 1.4; }
  .wrap { max-width: 1120px; margin: 0 auto; display: grid; gap: 14px; }
  .top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
         background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px 16px; }
  .title-group { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  h1 { margin: 0; font-size: 18px; font-weight: 650; }
  .pill { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px;
          font-size: 12px; font-weight: 600; border: 1px solid var(--border); background: #1f242c; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
  .state-idle .dot { background: var(--muted); }
  .state-listening { border-color: rgba(63,185,80,.5); background: rgba(63,185,80,.15); color: #7ee787; }
  .state-listening .dot { background: var(--green); box-shadow: 0 0 8px var(--green); }
  .state-speaking { border-color: rgba(88,166,255,.5); background: rgba(88,166,255,.15); color: #79c0ff; }
  .state-speaking .dot { background: var(--blue); box-shadow: 0 0 8px var(--blue); }
  .state-follow_up { border-color: rgba(210,153,34,.5); background: rgba(210,153,34,.15); color: #e3b341; }
  .state-follow_up .dot { background: var(--amber); }
  .ok { color: var(--green); }
  .warn { color: var(--amber); }
  .bad { color: var(--red); }
  .actions { display: flex; gap: 8px; flex-wrap: wrap; }
  button { background: #21262d; color: var(--text); border: 1px solid var(--border); border-radius: 8px;
           padding: 7px 12px; font-size: 13px; font-weight: 600; cursor: pointer; }
  button:hover { background: #30363d; }
  button.primary { background: #1f6feb; border-color: #388bfd; }
  button.primary:hover { background: #388bfd; }

  .grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 14px; }
  @media (max-width: 820px) { .grid { grid-template-columns: 1fr; } }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
  .card h2 { margin: 0 0 10px 0; font-size: 13px; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }

  .meter-row { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
  .big-num { font-size: 28px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .sub-nums { font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .bar-outer { position: relative; height: 18px; background: #0b0f14; border: 1px solid var(--border);
               border-radius: 9px; overflow: hidden; margin-bottom: 10px; }
  .bar-fill { height: 100%; width: 0%; transition: width 70ms linear;
              background: linear-gradient(90deg, #2ea043 0%, #3fb950 55%, #d29922 80%, #f85149 100%); }
  .bar-peak { position: absolute; top: 0; bottom: 0; width: 3px; background: #fff; opacity: .85; left: 0%; }
  canvas { width: 100%; height: 96px; display: block; background: #0b0f14; border: 1px solid var(--border);
           border-radius: 8px; }
  .hint { margin-top: 8px; font-size: 12px; color: var(--muted); }

  .kv { display: grid; grid-template-columns: 108px 1fr; gap: 7px 10px; font-size: 13px; }
  .k { color: var(--muted); }
  .v { word-break: break-word; }

  .feed-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
  .feed { display: grid; gap: 8px; max-height: 460px; overflow-y: auto; }
  .ev { display: grid; grid-template-columns: 74px 72px 1fr; gap: 10px; align-items: baseline;
        padding: 8px 10px; border-radius: 8px; background: #0b0f14; border: 1px solid #21262d; font-size: 13px; }
  .ev-time { color: var(--muted); font-variant-numeric: tabular-nums; font-size: 12px; }
  .ev-tag { font-size: 11px; font-weight: 700; text-transform: uppercase; padding: 2px 7px; border-radius: 6px;
            text-align: center; background: #21262d; color: var(--text); }
  .tag-wake { background: rgba(45,212,191,.16); color: var(--teal); }
  .tag-vad { background: rgba(88,166,255,.16); color: var(--blue); }
  .tag-stt { background: rgba(210,153,34,.18); color: #f0c24b; }
  .tag-gate { background: rgba(188,140,255,.18); color: var(--purple); }
  .tag-tool { background: rgba(56,189,248,.18); color: #7dd3fc; }
  .tag-reply { background: rgba(63,185,80,.18); color: #7ee787; }
  .tag-error { background: rgba(248,81,73,.22); color: #ff7b72; }
  .ev-meta { color: var(--muted); font-size: 12px; margin-left: 8px; }
  .brain-banner { display: none; background: rgba(248,81,73,.18); border: 1px solid var(--red); color: #ff7b72;
                  border-radius: 12px; padding: 10px 16px; font-weight: 650; }
  .empty { color: var(--muted); font-size: 13px; padding: 14px; text-align: center; }
</style>
</head>
<body>
<div class="wrap">
  <div id="brain-banner" class="brain-banner"></div>
  <div class="top">
    <div class="title-group">
      <h1>Hollie Live Hearing</h1>
      <span id="statePill" class="pill state-idle"><span class="dot"></span><span id="stateText">IDLE</span></span>
      <span id="vadPill" class="pill">VAD: quiet</span>
      <span id="wakePill" class="pill">Wake: ...</span>
      <span id="connPill" class="pill">Connecting...</span>
    </div>
    <div class="actions">
      <button class="primary" onclick="triggerStop()">Stop Talking</button>
      <button onclick="triggerListen()">Listen Now (Skip Wake)</button>
      <button onclick="clearFeed()">Clear Feed</button>
      <button onclick="location.href='/memory'">Memory</button>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Live Microphone Input</h2>
      <div class="meter-row">
        <div><span id="rmsNum" class="big-num">0</span> <span class="sub-nums">RMS</span></div>
        <div class="sub-nums">
          Peak (2s): <strong id="peakNum">0</strong> &middot;
          <span id="dbfsNum">-90.0 dBFS</span> &middot;
          Overflows: <span id="ovfNum">0</span>
        </div>
      </div>
      <div class="bar-outer"><div id="barFill" class="bar-fill"></div><div id="barPeak" class="bar-peak"></div></div>
      <canvas id="wave" width="600" height="96"></canvas>
      <div id="micHint" class="hint">Waiting for audio...</div>
    </div>

    <div class="card">
      <h2>Pipeline Status</h2>
      <div class="kv">
        <div class="k">Input / Out</div><div id="devicesVal" class="v">-</div>
        <div class="k">Last Wake</div><div id="lastWakeVal" class="v">-</div>
        <div class="k">Last Heard</div><div id="lastHeardVal" class="v">-</div>
        <div class="k">Gate Verdict</div><div id="lastVerdictVal" class="v">-</div>
        <div class="k">Last Tool</div><div id="lastToolVal" class="v">-</div>
        <div class="k">Last Reply</div><div id="lastReplyVal" class="v">-</div>
        <div class="k">Last Error</div><div id="lastErrorVal" class="v">-</div>
      </div>
    </div>
  </div>

  <div class="card">
    <div class="feed-head">
      <h2 style="margin:0">What Hollie Is Hearing &amp; Doing (In-Memory Only)</h2>
      <span id="clockVal" class="sub-nums"></span>
    </div>
    <div id="feed" class="feed"><div class="empty">No events yet. Say "Hey Hollie" or click "Listen Now (Skip Wake)".</div></div>
  </div>
</div>

<script>
const MAX_RMS_SCALE = 12000;
function pct(rms) { return Math.min(100, Math.round((Math.log10(Math.max(rms, 20) / 20) / Math.log10(MAX_RMS_SCALE / 20)) * 100)); }
function esc(s) { return String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

function drawWave(history) {
  const c = document.getElementById('wave'), ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  ctx.clearRect(0, 0, w, h);
  for (const ref of [500, 1500, 5000]) {
    const y = h - (pct(ref) / 100) * (h - 8) - 4;
    ctx.strokeStyle = '#1f2937'; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
  }
  if (!history || !history.length) return;
  const n = history.length, step = w / Math.max(n, 150), xOff = w - n * step;
  for (let i = 0; i < n; i++) {
    const r = history[i].rms, p = pct(r) / 100, bh = Math.max(2, p * (h - 8));
    ctx.fillStyle = r > 8000 ? '#f85149' : (r > 1500 ? '#3fb950' : (r > 500 ? '#d29922' : '#4b5563'));
    ctx.fillRect(xOff + i * step, h - bh, Math.max(2, step - 1), bh);
  }
}

let lastFeedSig = '';
function render(d) {
  const a = d.audio || {}, p = d.pipeline || {}, m = d.meta || {};
  const st = p.gate_state || 'idle';
  const pill = document.getElementById('statePill');
  pill.className = 'pill state-' + st;
  document.getElementById('stateText').textContent = st.toUpperCase() + (p.held ? ' (ANSWERING)' : '');

  const vad = document.getElementById('vadPill');
  vad.textContent = p.user_speaking ? 'VAD: SPEECH' : 'VAD: quiet';
  vad.style.borderColor = p.user_speaking ? '#58a6ff' : '';

  const wp = document.getElementById('wakePill');
  wp.textContent = p.wake_connected ? 'Wake: connected' : 'Wake: disconnected';
  wp.className = 'pill ' + (p.wake_connected ? 'ok' : 'bad');

  document.getElementById('rmsNum').textContent = a.rms ?? 0;
  document.getElementById('peakNum').textContent = a.peak_2s ?? 0;
  document.getElementById('dbfsNum').textContent = `${(a.dbfs ?? -90).toFixed(1)} dBFS`;
  document.getElementById('ovfNum').textContent = a.overflows ?? 0;
  document.getElementById('barFill').style.width = pct(a.rms || 0) + '%';
  document.getElementById('barPeak').style.left = `min(calc(${pct(a.peak_2s || 0)}% - 2px), 99%)`;
  drawWave(a.history || []);

  const pk = a.peak_2s || 0;
  let hint = 'Mic live.';
  if (a.age_s !== null && a.age_s > 2) hint = `No mic audio for ${a.age_s}s!`;
  else if (st === 'idle' && pk < 500) hint = 'Room quiet (RMS < 500). Waiting for "Hey Hollie".';
  else if (st === 'idle' && pk < 1400) hint = 'Quiet audio detected (RMS 500-1400) — if wake missed, speak louder or move closer to the C925e mic.';
  else if (st === 'idle') hint = 'Strong voice level detected — waiting for "Hey Hollie" trigger from openWakeWord.';
  else if (st === 'listening') hint = 'Wake word accepted! Listening for your question...';
  else if (st === 'follow_up') hint = 'Follow-up window open (no wake word needed).';
  else if (st === 'speaking') hint = 'Hollie is speaking (wake word or "stop" still active).';
  document.getElementById('micHint').textContent = hint;

  document.getElementById('devicesVal').textContent =
    `${m.mic_device || '?'} -> ${m.speaker_device || '?'} (${m.echo_cancel ? 'AEC on' : 'AEC off'}, keepalive=${m.keepalive ? 'on' : 'off'})`;
  document.getElementById('lastWakeVal').textContent = p.last_wake_at ? `${p.last_wake_name} at ${p.last_wake_at}` : '-';
  document.getElementById('lastHeardVal').textContent = p.last_heard ? `${p.last_heard} (${p.last_heard_at})` : '-';
  document.getElementById('lastVerdictVal').textContent = p.last_verdict || '-';
  document.getElementById('lastToolVal').textContent = p.last_tool || '-';
  document.getElementById('lastReplyVal').textContent = p.last_reply || '-';
  const br = p.brains || {}, down = [];
  if (br.studio === 'down' && br.cloud === 'down') down.push('Both brains offline: MacBook ' + (br.studio_error || '?') +
                                                              ', Gemini ' + (br.cloud_error || '?'));
  else if (br.studio === 'down') down.push('Main brain (MacBook) offline: using Gemini');
  else if (br.cloud === 'down') down.push('Backup brain (Gemini) not working: ' + (br.cloud_error || '?'));
  const banner = document.getElementById('brain-banner');
  banner.textContent = down.join(' · ');
  banner.style.display = down.length ? 'block' : 'none';
  const errEl = document.getElementById('lastErrorVal');
  errEl.textContent = p.last_error || '-';
  errEl.className = 'v ' + (p.last_error ? 'bad' : '');
  document.getElementById('clockVal').textContent = `${d.server_time || ''} · chunks ${a.chunks ?? 0}`;

  const evs = (d.events || []).slice().reverse();
  const sig = evs.length ? `${d.seq}:${evs[0].seq}` : `empty:${d.seq}`;
  if (sig !== lastFeedSig) {
    lastFeedSig = sig;
    const feed = document.getElementById('feed');
    if (!evs.length) {
      feed.innerHTML = '<div class="empty">No events yet. Say "Hey Hollie" or click "Listen Now (Skip Wake)".</div>';
    } else {
      feed.innerHTML = evs.map(e => {
        const meta = [];
        if (e.lang) meta.push(e.lang);
        if (e.nsp !== undefined && e.nsp !== null) meta.push(`nsp=${Number(e.nsp).toFixed(2)}`);
        if (e.alp !== undefined && e.alp !== null) meta.push(`alp=${Number(e.alp).toFixed(2)}`);
        if (e.follow_up) meta.push('follow_up');
        if (e.filtered) meta.push('filtered');
        return `<div class="ev"><span class="ev-time">${esc(e.at)}</span>` +
               `<span class="ev-tag tag-${esc(e.kind)}">${esc(e.kind)}</span>` +
               `<div><span>${esc(e.summary)}</span>` +
               (meta.length ? `<span class="ev-meta">${esc(meta.join(' · '))}</span>` : '') +
               `</div></div>`;
      }).join('');
    }
  }
}

async function triggerListen() { await fetch('/listen', {method: 'POST'}); }
async function triggerStop() { await fetch('/stop', {method: 'POST'}); }
async function clearFeed() { await fetch('/clear', {method: 'POST'}); }

function startStream() {
  const conn = document.getElementById('connPill');
  if (window.EventSource) {
    const es = new EventSource('/events');
    es.onopen = () => { conn.textContent = 'LIVE (SSE)'; conn.className = 'pill ok'; };
    es.onmessage = ev => { try { render(JSON.parse(ev.data)); } catch {} };
    es.onerror = () => {
      conn.textContent = 'Reconnecting...'; conn.className = 'pill warn';
      es.close(); setTimeout(startStream, 1500);
    };
  }
}
fetch('/state').then(r => r.json()).then(render).catch(() => {});
startStream();
setInterval(() => {
  const conn = document.getElementById('connPill');
  if (!conn.textContent.startsWith('LIVE')) fetch('/state').then(r => r.json()).then(render).catch(() => {});
}, 1000);
</script>
</body>
</html>
"""


MEMORY_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hollie Memory</title>
<style>
  body { margin: 0; font-family: -apple-system, system-ui, sans-serif; background: #0d1117; color: #e6edf3; padding: 16px; }
  .wrap { max-width: 1120px; margin: 0 auto; display: grid; gap: 14px; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 12px; padding: 14px 16px; }
  h1 { margin: 0; font-size: 18px; } h2 { margin: 0 0 10px; font-size: 13px; text-transform: uppercase; color: #8b949e; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  td, th { text-align: left; padding: 6px 8px; border-bottom: 1px solid #21262d; vertical-align: top; }
  th { color: #8b949e; font-weight: 600; }
  button { background: #21262d; color: #e6edf3; border: 1px solid #30363d; border-radius: 6px; padding: 3px 8px;
           font-size: 12px; cursor: pointer; margin-right: 4px; }
  .muted { color: #8b949e; } pre { white-space: pre-wrap; font-size: 13px; background: #0b0f14; padding: 10px;
  border-radius: 8px; } a { color: #58a6ff; }
</style></head><body><div class="wrap">
<div class="card"><h1>Hollie Memory</h1><div class="muted">What she has learned (facts, newest first) and the
conversations they came from. Secrets are masked here. <a href="/">Live dashboard</a></div></div>
<div class="card"><h2>Facts</h2><table><thead><tr><th>Kind</th><th>Fact</th><th>As of</th><th>From</th><th></th></tr>
</thead><tbody id="facts"></tbody></table></div>
<div class="card"><h2>Conversations</h2><table><thead><tr><th>When</th><th>Started with</th><th>Status</th><th></th></tr>
</thead><tbody id="eps"></tbody></table><pre id="ep" hidden></pre></div>
</div><script>
function day(ts) { return ts ? new Date(ts * 1000).toLocaleString() : '-'; }
function cell(tr, text) { const td = document.createElement('td'); td.textContent = text; tr.appendChild(td); return td; }
function btn(td, label, fn) { const b = document.createElement('button'); b.textContent = label; b.onclick = fn; td.appendChild(b); }
async function post(url) { await fetch(url, {method: 'POST', headers: {'X-Hollie': 'memory'}}); load(); }
async function show(id) {
  const r = await fetch('/memory/episode?id=' + id); const e = await r.json();
  const pre = document.getElementById('ep'); pre.textContent = e.text; pre.hidden = false;
}
async function load() {
  const d = await (await fetch('/memory.json')).json();
  const ft = document.getElementById('facts'); ft.replaceChildren();
  for (const f of d.facts) {
    const tr = document.createElement('tr');
    cell(tr, f.kind); cell(tr, f.assertion); cell(tr, day(f.valid_from)); cell(tr, f.source);
    const td = cell(tr, '');
    btn(td, 'Forget', () => post('/memory/retract?id=' + f.id));
    btn(td, 'Delete', () => post('/memory/delete?kind=fact&id=' + f.id));
    ft.appendChild(tr);
  }
  const et = document.getElementById('eps'); et.replaceChildren();
  for (const e of d.episodes) {
    const tr = document.createElement('tr');
    cell(tr, day(e.started_at)); cell(tr, e.title);
    cell(tr, e.source !== 'hollie' ? e.source : (e.distilled ? 'distilled' : (e.closed ? 'waiting' : 'open')) +
         (e.last_error ? ' (' + e.last_error + ')' : ''));
    const td = cell(tr, '');
    btn(td, 'Read', () => show(e.id));
    btn(td, 'Delete', () => post('/memory/delete?kind=episode&id=' + e.id));
    et.appendChild(tr);
  }
}
load();
</script></body></html>
"""


def _our_host(host):
    """Memory only for names that are this machine's: an IP, localhost, a .local name or a tailnet name. A web page
    elsewhere that points its own name at this address (DNS rebinding) is refused."""
    import ipaddress
    name = (host or '').strip().lower()
    name = name[1:name.find(']')] if name.startswith('[') else name.rsplit(':', 1)[0] if name.count(':') == 1 else name
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return name == 'localhost' or name.endswith(('.local', '.ts.net', '.localhost')) or (name and '.' not in name)


def _masked(f):
    from .memory import redact
    f = dict(f)
    if f.get('sensitive'):
        f['assertion'], f['keywords'] = f"[secret: {redact(f['subject'])}]", ''
    return f


class DashboardServer:
    """Background ThreadingHTTPServer serving the live dashboard."""

    def __init__(self, state, host='127.0.0.1', port=8765, on_listen=None, on_stop=None, memory=None):
        self.state = state
        self.memory = memory  # MemoryStore for the Memory page, or None
        self.host = host
        self.on_listen = on_listen
        self.on_stop = on_stop
        self._closed = threading.Event()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, format, *args):  # keep stderr clean
                pass

            def _send(self, code, content_type, body):
                data = body.encode('utf-8') if isinstance(body, str) else body
                self.send_response(code)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = self.path.split('?', 1)[0]
                if path in ('/', '/index.html'):
                    self._send(HTTPStatus.OK, 'text/html; charset=utf-8', DASHBOARD_HTML)
                elif path.startswith('/memory') and parent.memory is not None:
                    if not _our_host(self.headers.get('Host')):
                        self._send(HTTPStatus.FORBIDDEN, 'text/plain; charset=utf-8', 'Forbidden')
                        return
                    self._memory_get(path)
                elif path == '/state':
                    self._send(HTTPStatus.OK, 'application/json; charset=utf-8',
                               json.dumps(parent.state.snapshot(), ensure_ascii=False))
                elif path == '/events':
                    self.close_connection = True
                    self.send_response(HTTPStatus.OK)
                    self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    seen = -1
                    try:
                        while not parent._closed.is_set():
                            snap = parent.state.snapshot()
                            seen = snap['seq']
                            payload = f'data: {json.dumps(snap, ensure_ascii=False)}\n\n'.encode('utf-8')
                            self.wfile.write(payload)
                            self.wfile.flush()
                            parent.state.wait_for_change(seen, timeout_s=0.15)
                    except OSError:
                        pass
                else:
                    self._send(HTTPStatus.NOT_FOUND, 'text/plain; charset=utf-8', 'Not Found')

            def _arg(self, name):
                from urllib.parse import parse_qs, urlsplit
                return (parse_qs(urlsplit(self.path).query).get(name) or [''])[0]

            def _json(self, data):
                self._send(HTTPStatus.OK, 'application/json; charset=utf-8', json.dumps(data, ensure_ascii=False))

            def _memory_get(self, path):
                from .memory import redact
                m = parent.memory
                if path == '/memory':
                    self._send(HTTPStatus.OK, 'text/html; charset=utf-8', MEMORY_HTML)
                elif path == '/memory.json':
                    eps = [{**e, 'title': redact(e['title'])} for e in m.episodes(limit=200)]
                    self._json({'facts': [_masked(f) for f in m.facts()], 'episodes': eps})
                elif path == '/memory/episode' and self._arg('id').isdigit():
                    e = m.episode(int(self._arg('id')))
                    self._json({'text': redact(e['text']) if e else ''})
                else:
                    self._send(HTTPStatus.NOT_FOUND, 'text/plain; charset=utf-8', 'Not Found')

            def do_POST(self):
                path = self.path.split('?', 1)[0]
                if path.startswith('/memory/') and parent.memory is not None:
                    # A page in any browser tab can POST here without asking; it cannot add this header without
                    # a preflight this server never grants (review, 2026-12-14).
                    if (self.headers.get('X-Hollie') != 'memory' or not _our_host(self.headers.get('Host'))
                            or not self._arg('id').isdigit()):
                        self._send(HTTPStatus.FORBIDDEN, 'text/plain; charset=utf-8', 'Forbidden')
                        return
                    target = int(self._arg('id'))
                    if path == '/memory/retract':
                        parent.memory.retract(target)
                    elif path == '/memory/delete' and self._arg('kind') == 'episode':
                        parent.memory.delete_episode(target)
                    elif path == '/memory/delete' and self._arg('kind') == 'fact':
                        parent.memory.delete_fact(target)
                    else:
                        self._send(HTTPStatus.NOT_FOUND, 'text/plain; charset=utf-8', 'Not Found')
                        return
                    self._send(HTTPStatus.OK, 'application/json; charset=utf-8', '{"ok": true}')
                elif path == '/listen':
                    if parent.on_listen is not None:
                        parent.on_listen()
                    self._send(HTTPStatus.OK, 'application/json; charset=utf-8', '{"ok": true}')
                elif path == '/stop':
                    if parent.on_stop is not None:
                        parent.on_stop()
                    self._send(HTTPStatus.OK, 'application/json; charset=utf-8', '{"ok": true}')
                elif path == '/clear':
                    parent.state.clear_events()
                    self._send(HTTPStatus.OK, 'application/json; charset=utf-8', '{"ok": true}')
                else:
                    self._send(HTTPStatus.NOT_FOUND, 'text/plain; charset=utf-8', 'Not Found')

        class Server(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = Server((host, port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._closed.set()
        self._server.shutdown()
        self._server.server_close()

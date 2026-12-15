# Hollie Backup Brain Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When the MacBook model is down Hollie goes straight to Gemini, and a broken brain (MacBook or Gemini) is shown on the dashboard and said once instead of failing silently.

**Architecture:** A new `BrainHealth` (hollie_pipecat/health.py) holds the up/down state of both brains, fed by a 30 s MacBook probe and an hourly test question to both. `StudioWatch` reads it to skip the wait on a known-dead MacBook; the bot wires it to the dashboard and to a one-time spoken notice after her next reply.

**Tech Stack:** Python 3.14, Pipecat 1.15, unittest (`pipecat.tests.utils.run_test`), stdlib urllib.

**Spec:** `docs/superpowers/specs/2026-12-14-hollie-brain-backup-design.md`

## Global Constraints

- Tests run on the Mini: `bash /private/tmp/claude-501/s/604809624304/scratchpad/mtest.sh [modules]` (all: no args). Baseline 461 OK, skipped 6.
- No real device actions and no real network in tests; probes are injected callables.
- Never print or log the fast_brain_token.
- No commits: the owner commits only on request. (The "Commit" steps below are replaced by "leave uncommitted".)
- Spoken copy, English and Mandarin, chosen by `lang()` in slow.py:
  - MacBook down: "Heads up: my main brain is offline, so I'm using my backup and can't control the house right now." / "提醒一下：我的主脑离线了，现在用备用的，暂时不能控制家里的设备。"
  - Gemini down: "Heads up: my backup brain isn't working, so if my main brain goes offline I won't be able to answer." / "提醒一下：我的备用大脑不能用了，如果主脑离线我就答不了了。"

## Review Focus

1. The MacBook dies mid-turn after a good probe: the existing per-turn timeout (`studio_wait_s`, 4.0 s live) still falls back. Pinned in Task 2.
2. Both brains down: she says SORRY at once, not after the 12 s `wait_cap_s`. Pinned in Task 2.
3. LM Studio busy answering a real question makes one probe slow: one failure must not mark it down (2 in a row do). Pinned in Task 1.
4. A long outage: the notice is said once per outage, not after every hourly check; recovery re-arms it. Pinned in Task 1.
5. Gemini refuses with allowance/quota (not auth): counts as down with the same notice; the dashboard shows the error kind. Pinned in Task 1.

---

### Task 1: BrainHealth

**Files:**
- Create: `hollie_pipecat/health.py`
- Test: `tests/hp_tests/test_health.py`

**Interfaces:**
- Produces:
  - `class BrainHealth(probe_studio, probe_cloud, *, clock=time.monotonic, fail_after=2)`; probes are sync callables returning `''` for OK or an error kind string (`'down'`, `'timeout'`, `'auth'`, `'quota'`…); a raised exception counts as its class name.
  - `probe(self) -> None` runs `probe_studio` once (the 30 s loop).
  - `check(self) -> None` runs both probes once (the hourly check).
  - `studio_up: bool`, `cloud_up: bool` (both start True), `studio_error: str`, `cloud_error: str`.
  - `take_notice(self, lang: str) -> str | None`: the spoken line for each brain that went down and has not been announced (MacBook line first, both joined by a space); None if nothing new. Announced state resets when that brain comes back up.
  - `state(self) -> dict`: `{'studio': 'up'|'down', 'studio_error': str, 'cloud': 'up'|'down', 'cloud_error': str}`.
  - Module constants `NOTICE = {'studio': {'en':…, 'zh':…}, 'cloud': {…}}` with the Global Constraints copy.

- [ ] **Step 1: Write the failing tests** in `tests/hp_tests/test_health.py`:
  - `test_one_failed_probe_is_not_down`: studio probe returns `'timeout'` once → `studio_up` True; again → False, `studio_error == 'timeout'`.
  - `test_one_good_probe_brings_it_back`: after 2 failures, one `''` → `studio_up` True.
  - `test_exception_counts_as_failure`: probe raising `TimeoutError` twice → down, `studio_error == 'TimeoutError'`.
  - `test_check_runs_both`: cloud probe returns `'auth'` → one `check()` marks `cloud_up` False (the hourly check is already rare: one failure is enough for the cloud), `state()['cloud_error'] == 'auth'`.
  - `test_quota_is_down_too`: cloud `'quota'` → `cloud_up` False.
  - `test_notice_once_per_outage`: studio down → `take_notice('en')` is the MacBook line; second call None; more failed probes → still None; one good probe then 2 failures → the line again.
  - `test_notice_both_and_language`: both down → `take_notice('zh')` is the Mandarin MacBook line + ' ' + Mandarin Gemini line.
- [ ] **Step 2: Run** `mtest.sh test_health` → ERROR, `No module named 'hollie_pipecat.health'`.
- [ ] **Step 3: Implement `BrainHealth`** in `hollie_pipecat/health.py` (thread-safe: probes run in threads; guard counters with a `threading.Lock`).
- [ ] **Step 4: Run** `mtest.sh test_health` → OK.
- [ ] **Step 5: Leave uncommitted.**

### Task 2: StudioWatch skips a known-dead MacBook

**Files:**
- Modify: `hollie_pipecat/slow.py` (`StudioWatch.__init__`, `start`, `fall_back`)
- Test: `tests/hp_tests/test_slow.py`

**Interfaces:**
- Consumes: nothing from Task 1 directly (a plain callable).
- Produces: `StudioWatch(..., studio_up=lambda: True)`. When `studio_up()` is False at `start()`, the wait is 0 (fall back at once). In `fall_back`, when the cloud is not OK and `studio_up()` is False, `_give_up(0)` at once instead of waiting `wait_cap_s`.

- [ ] **Step 1: Write the failing tests** in `test_slow.py`, following the existing StudioWatch tests' harness:
  - `test_known_dead_studio_goes_to_cloud_at_once`: `timeout_s=10`, `studio_up=lambda: False`, a context with one user question → the bridge `TTSSpeakFrame` and the cloud answer are both pushed within 1 s (wall clock), and `answer` was called with the question.
  - `test_studio_back_waits_as_before`: `studio_up=lambda: True`, `timeout_s=0.3`, LLM silent → fallback happens only after ≥0.3 s (Review Focus 1).
  - `test_both_down_says_sorry_at_once`: `studio_up=lambda: False`, `cloud_ok=lambda: False`, `wait_cap_s=12` → SORRY['en'] pushed within 1 s, no BRIDGE line (Review Focus 2).
  - `test_backup_preamble_says_house_offline`: `hollie_assistant.brain.preamble(settings)` contains "couldn't reach the house controls" (pins spec goal 3; ABOUT_BIG already says it).
- [ ] **Step 2: Run** `mtest.sh test_slow` → the first and third fail (unexpected keyword `studio_up` / timing), the other two pass.
- [ ] **Step 3: Implement** the `studio_up` parameter as in Interfaces.
- [ ] **Step 4: Run** `mtest.sh test_slow` → OK.
- [ ] **Step 5: Leave uncommitted.**

### Task 3: Wiring, dashboard banner and the spoken notice

**Files:**
- Modify: `hollie_pipecat/bot.py` (construction near `watch = StudioWatch(`, probe threads, live state, notice)
- Modify: `hollie_pipecat/wake_gate.py` (`WakeGate.__init__`, `BotStoppedSpeakingFrame` branch)
- Modify: `hollie_pipecat/dashboard.py` (banner element and its render in the live-state update)
- Test: `tests/hp_tests/test_wake_gate.py`, `tests/hp_tests/test_dashboard.py`, `tests/hp_tests/test_bot.py`

**Interfaces:**
- Consumes: `BrainHealth` (Task 1), `StudioWatch(studio_up=…)` (Task 2).
- Produces:
  - `WakeGate(..., on_reply_done=None)`: called with no arguments on `BotStoppedSpeakingFrame` when the state was `'speaking'` and no clarification relisten is pending (after her reply, before the follow-up window).
  - `bot.studio_probe(url: str, token: str, timeout_s: float = 5.0) -> str`: POST `/v1/chat/completions` `{"model": "default_model", "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]}` with the bearer token; `''` on HTTP 200, else `'down'`/`'timeout'`/`'http <code>'`.
  - `bot.cloud_probe(b) -> str`: `Brain(b).ask('Say ok.', None, None, threading.Event())`; `''` if `ok`, else its `error`.
  - Live state key `'brains': health.state()`; dashboard element `id="brain-banner"`, hidden when both `'up'`, otherwise red with text "Main brain (MacBook) offline: using Gemini" and/or "Backup brain (Gemini) not working: <error>".

- [ ] **Step 1: Write the failing tests:**
  - `test_wake_gate.py::test_reply_done_fires_after_her_reply`: woken → BotStarted → BotStopped → callback called once; a clarification (`expect_reply`) BotStopped → not called.
  - `test_dashboard.py::test_brain_banner`: HTML contains `id="brain-banner"`; `/state` with `live_fn` returning `{'brains': {'studio': 'down', 'studio_error': 'timeout', 'cloud': 'up', 'cloud_error': ''}}` includes it under `pipeline`.
  - `test_bot.py::test_studio_probe`: with a stub `urlopen` returning 200 → `''`; raising `URLError` → `'down'`; raising `TimeoutError` → `'timeout'`; the token never appears in any log record.
- [ ] **Step 2: Run** `mtest.sh test_wake_gate test_dashboard test_bot` → the three new tests fail.
- [ ] **Step 3: Implement:**
  - `health = BrainHealth(lambda: studio_probe(b.fast_brain_url, b.fast_brain_token), lambda: cloud_probe(b))`.
  - Two daemon threads: `health.probe()` every 30 s; `health.check()` 60 s after start and then every 3600 s. Log each state change with `log.info('brain studio=%s cloud=%s', …)` and emit a dashboard `'error'` event when one goes down.
  - `StudioWatch(..., studio_up=lambda: health.studio_up, cloud_ok=lambda: cloud.available() and health.cloud_up)`.
  - `WakeGate(..., on_reply_done=…)` → if `health.take_notice(heard_lang[0])` returns text and the turn was woken, schedule `say(text)` on the event loop.
  - `dash._live_fn` adds `'brains': health.state()`; the dashboard renders `brain-banner` from it.
- [ ] **Step 4: Run** the full suite `mtest.sh` → OK (461 + new tests), skipped 6.
- [ ] **Step 5: Deploy** per the deploy procedure (backup tag `brain-backup-<stamp>`; files health.py, slow.py, bot.py, wake_gate.py, dashboard.py; sha256 match; kickstart; "started" and "ready lines=7", no Traceback).
- [ ] **Step 6: Live check:** after 60 s, `curl -s localhost:8765/state` on the Mini → `pipeline.brains.studio == 'up'`; `cloud` is `'down'` with `'auth'` until the owner signs Antigravity in, then `'up'` after the next check (or a restart). Leave uncommitted.

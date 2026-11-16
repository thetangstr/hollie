# Hollie Fast Brain (first slice) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Simple spoken questions get a first sound from Hollie within about 3 s instead of 7–14 s. A Qwen3.5-9B model on the Mac Studio answers them, or hands off to agy with a spoken bridging line. Hollie behaves exactly as today when the Studio is off.

**Architecture:**
- On the Studio, a new launchd service runs `mlx_lm.server` with `mlx-community/Qwen3.5-9B-4bit` (thinking off), serving the OpenAI-compatible chat API on the LAN.
- In the Hollie voice service, a new `fast_brain.py` client asks that server first, for the keyword router's `general` route only.
- The model's reply is one of three things: an answer (spoken), `ask_big_brain` (bridge line, then agy), or anything else (agy, as today).
- For keyword-routed calendar and camera turns, the model's opinion is only recorded (shadow) for labelling.
- In test mode, every turn is written to a turn log with timings, so before/after can be measured.

**Tech Stack:**
- Studio: mlx-lm 0.32.2 (pinned) in its own venv, launchd.
- M1: Python 3.14 stdlib `urllib` (no new dependency), unittest.
- Model: Qwen3.5-9B MLX 4-bit (already in the Studio's Hugging Face cache).

**Spec:** `docs/superpowers/specs/2026-11-16-hollie-brain-layers-design.md` (sections "Recommendation: where Layer 2 runs" and "What I'd build first"). The owner approved it on 2026-11-16: Studio first, model Qwen3.5-9B, transcripts kept on the M1 for labelling.

## Global Constraints

- Subscription only for the cloud. The fast brain is local (Studio), and no API keys go anywhere.
- Fast brain is used for the `general` route only. Calendar, camera, stop and status keep today's keyword routing. The fast brain's opinion on those is shadow-logged, never acted on.
- The fast brain never triggers an action. A tool call other than `ask_big_brain` is treated as a hand-off to agy.
- Timeouts: connect 0.4 s, whole request 2.5 s. Any failure (refused, timeout, HTTP error, unparseable) falls back to exactly today's path: agy, with no bridging line.
- Bridging line on hand-off:
  - English: `"Let me think about that."`
  - Chinese: `"我想一下。"` (used when the transcript contains any CJK character).
  - It's spoken while agy runs.
- Fast-brain answers go through `speakable()` (≤ 400 chars, no markdown).
- Settings, all optional:
  - `fast_brain_url` (default `''` = off)
  - `fast_brain_connect_s = 0.4`
  - `fast_brain_total_s = 2.5`
  - validation: url empty or `http://…`; connect between 0.1 and 2; total between 0.5 and 10.
- Transcripts, answers and timings are written only when `debug_hearing` is on: `state/heard/turns.jsonl`, mode 600, on the M1. Shadow opinions go to the same file.
- Studio server listens on port 18080. The M1 uses `http://Mac-Studio.local:18080`. No other Studio service is touched.
- Run unit tests from `software/` with `python3 -m unittest discover -s tests`. Commit on branch `codex/hollie-family-agent`; no push.

## Review Focus

1. **Studio up but slow:** for example, the first request after a server restart takes 2–9 s while it re-reads the prompt. At 2.5 s the request is abandoned and agy answers. First sound must never be later than today's plus 2.5 s. Test in Task 2 (`test_total_timeout_is_unavailable`).
2. **Model output that is not a clean answer or call:** empty text, a leftover `<think>` block, a call to a tool that wasn't offered, malformed JSON. All of these are a hand-off, and nothing unsafe is spoken. Tests in Task 2.
3. **"Stop" while the fast brain or the bridge is running:** nothing more is spoken and agy's late answer is discarded. Test in Task 3 (`test_cancel_during_fast_brain`).
4. **Studio off (connection refused):** no bridge line and no delay beyond the refused connect; agy answers exactly as today. Test in Task 3 (`test_unavailable_falls_back_without_bridge`).
5. **Long or markdown answers from the fast brain:** spoken text is cleaned exactly like agy's. Test in Task 3 (`test_fast_answer_is_speakable`).

---

### Task 1: Model server on the Studio

**Files:**
- Create: `software/studio/com.kailor.hollie-fastbrain.plist`
- Create: `software/studio/install.sh`
- Create: `docs/hardware-checks/hollie-voice-2026-11/fast-brain-server.md`

**Interfaces:**
- Produces: `POST http://Mac-Studio.local:18080/v1/chat/completions`, OpenAI chat format with `tools`. Responses carry either `message.content` or `message.tool_calls`.

- [ ] **Step 1: Allocate storage.** Run `storage new-project hollie-fastbrain --estimate-gib 2` and use the returned path as `$P`.
- [ ] **Step 2: Write `install.sh`.**
  - Creates `$P/venv` (Python 3.12, `uv`) with `mlx-lm==0.32.2`.
  - Copies the plist to `~/Library/LaunchAgents/` with `$P` substituted.
  - Runs `launchctl bootstrap gui/$(id -u)`.
  - Plist: label `com.kailor.hollie-fastbrain`; runs `$P/venv/bin/mlx_lm.server --model mlx-community/Qwen3.5-9B-4bit --host 0.0.0.0 --port 18080 --chat-template-args '{"enable_thinking":false}' --max-tokens 160`; `KeepAlive` true, `RunAtLoad` true; logs in `$P/logs/`.
- [ ] **Step 3: Install and check.**
  - Run `software/studio/install.sh`.
  - Expected: `launchctl print gui/501/com.kailor.hollie-fastbrain` shows `state = running`.
  - Expected: `pmset -g | grep -E '^ sleep'` shows `sleep 0`. If it doesn't, record it in the evidence doc as an owner ask; don't change power settings.
- [ ] **Step 4: Check latency from the M1.** Send 10 requests from the M1 with curl, using the Task 2 prompt and tools (first a warm-up request).
  - Expected: median under 1.0 s and worst under 2.5 s.
  - Record median and worst in `fast-brain-server.md`.
- [ ] **Step 5: Commit** `"Serve Qwen3.5-9B on the Studio for Hollie's fast brain"`.

### Task 2: Fast-brain client

**Files:**
- Create: `software/hollie_assistant/fast_brain.py`
- Create: `software/tests/test_fast_brain.py`
- Modify: `software/hollie_assistant/service_config.py`
- Modify: `software/tests/test_service_config.py`

**Interfaces:**
- Produces:
  - `Decision(kind: str, text: str = '', tool: str = '')`, where `kind` is `'answer' | 'handoff' | 'unavailable'`.
  - `FastBrain(url, connect_s=0.4, total_s=2.5, opener=None, clock=time.monotonic)`.
  - `.decide(question: str) -> Decision` never raises.
  - `.opinion(question: str) -> str` returns `'answer'` or the tool name, or `'unavailable'`. Used by Task 3's shadow log.
  - `SYSTEM` is the prompt.
  - `TOOLS` are `ask_big_brain(question)`, `get_calendar(day: today|tomorrow)` and `look(question)`, in OpenAI tool format.
  - The prompt is the design benchmark's `SYSTEM` text plus: "People may speak English, Mandarin Chinese, or mix both. Reply in the language the person used."

- [ ] **Step 1: Write the failing tests.** Use a fake `opener(request, timeout)` that returns a canned JSON body or raises.
  - `test_plain_answer`: `content="Canberra is the capital."` gives `Decision('answer', 'Canberra is the capital.')`.
  - `test_ask_big_brain_tool_call_is_handoff`: `tool_calls[0].function.name == 'ask_big_brain'` gives `kind == 'handoff'`.
  - `test_other_tool_is_handoff_with_tool_name`: `get_calendar` gives `Decision('handoff', '', 'get_calendar')`.
  - `test_tool_call_written_in_content_is_parsed`: `content='{"name": "ask_big_brain", "arguments": {"question": "x"}}'` gives `handoff`.
  - `test_think_block_and_empty_are_handoff`: `content="<think>…</think>"` and `content=""` both give `handoff`.
  - `test_refused_is_unavailable`: the opener raises `URLError(ConnectionRefusedError())`, giving `unavailable`.
  - `test_total_timeout_is_unavailable`: the opener raises `TimeoutError`, giving `unavailable`.
  - `test_http_error_is_unavailable`.
  - `test_request_body`:
    - `model == 'mlx-community/Qwen3.5-9B-4bit'`, `max_tokens == 160`, `temperature == 0`;
    - messages are `[system, user]`;
    - the tools' names are exactly `['ask_big_brain', 'get_calendar', 'look']`;
    - the timeout passed to the opener is `2.5`.
  - `test_off_when_url_empty`: `FastBrain('')` gives `unavailable` without calling the opener.
  - Config tests:
    - defaults are `''`, `0.4` and `2.5`;
    - `fast_brain_url='ftp://x'` is rejected;
    - `fast_brain_connect_s=5` is rejected.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_fast_brain tests.test_service_config`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement.**
  - The connect timeout is applied by resolving and connecting with `socket.create_connection((host, port), connect_s)` in a custom `http.client.HTTPConnection` subclass. The overall `total_s` is the read timeout.
  - Tool calls are parsed from `tool_calls` first, then from JSON in `content`.
- [ ] **Step 4: Run.** Expected: PASS. Then run the full suite; expected: OK.
- [ ] **Step 5: Commit** `"Add the fast-brain client for the Studio model"`.

### Task 3: Fast brain first on the general route; bridge line; turn log

**Files:**
- Modify: `software/hollie_assistant/service.py`
- Modify: `software/hollie_assistant/hearing.py`
- Modify: `software/tests/test_service.py`
- Modify: `software/tests/test_hearing.py`

**Interfaces:**
- Consumes: `FastBrain.decide`, `FastBrain.opinion` and `Decision` (Task 2).
- Produces:
  - `Hollie(..., fast=None, turn_log=None)`.
  - `Hollie.on_utterance(text, heard_at=None)`.
  - `HearingLog.turn(**fields)` appends one JSON line to `turns.jsonl` (mode 600).
  - `PHRASES['bridge_en'] = "Let me think about that."` and `PHRASES['bridge_zh'] = "我想一下。"`.
  - `Hollie.last_brain` is one of `'fast'`, `'agy'`, `'local'`, `''`.

- [ ] **Step 1: Write the failing tests,** using `test_service.py`'s fakes plus a `FakeFast` returning a scripted `Decision` or opinion.
  - `test_fast_answer_skips_agy`: on the general route, `Decision('answer','Canberra.')` means `brain.calls == []`, the reply is `'Canberra.'` and `last_brain == 'fast'`.
  - `test_handoff_speaks_bridge_then_agy`: on `Decision('handoff')`, `tts.spoken[0] == "Let me think about that."` and `brain.calls` has length 1.
  - `test_chinese_bridge`: on a transcript `"中国的首都是哪里"` with a hand-off, the first spoken line is `"我想一下。"`.
  - `test_unavailable_falls_back_without_bridge`: on `Decision('unavailable')`, nothing is spoken before the agy reply, and `brain.calls` has length 1.
  - `test_fast_answer_is_speakable`: a 900-character markdown answer is spoken as at most 400 characters, with no `*` or `#`.
  - `test_cancel_during_fast_brain`: the fake fast brain sets `cancel` while deciding, so nothing is spoken and agy isn't called.
  - `test_calendar_route_records_shadow_opinion`: with a turn log present, "what's on the calendar today" still uses the calendar. The turn log gets a line with `route='calendar'` and `shadow='get_calendar'`.
  - `test_no_fast_brain_behaves_as_before`: with `fast=None`, the existing general-route tests are unchanged. The existing suite must still pass.
  - `test_turn_line_fields` (in `test_hearing.py`):
    - `turn(text='q', route='general', brain='fast', answer='a', answer_s=0.8)` writes one JSON line with exactly those keys plus `at`;
    - the file mode is 600.
- [ ] **Step 2: Run** the two test modules. Expected: FAIL.
- [ ] **Step 3: Implement** in `Hollie.answer` (general route only):
  - Call `fast.decide(text)`.
  - On `'answer'`, return `speakable(text)`.
  - On `'handoff'`:
    - start a thread that speaks the bridge line (in Chinese if the text has any CJK character);
    - call agy as today;
    - join the bridge thread before returning;
    - set `spoke_until` after the bridge finishes.
  - On `'unavailable'`, go straight to agy.
  - Check `cancel.is_set()` after `decide`.
  - For the calendar and vision routes, when `turn_log` is set, call `fast.opinion(text)` on a spawned thread and log it as `shadow`.
  - `_turn` writes one `turn_log.turn(...)` line per turn: `text`, `route`, `brain`, `answer` (spoken text), `error`, `answer_s` (from `heard_at` to the reply being ready) and `bridge_s` (from `heard_at` to the bridge starting, or null).
  - `dispatch_capture` passes `heard_at = time.monotonic()` taken when the capture ends.
  - `build()` creates `FastBrain(settings.fast_brain_url, …)` when a URL is set, and `run_forever` passes `hearing` as `turn_log`.
- [ ] **Step 4: Run** the full suite. Expected: OK.
- [ ] **Step 5: Commit** `"Ask the Studio fast brain first for general questions"`.

### Task 4: Measure before and after, then switch on

**Files:**
- Create: `software/tools/turn_report.py`
- Create: `software/tests/test_turn_report.py`
- Create: `docs/hardware-checks/hollie-voice-2026-11/fast-brain-ab.md`

**Interfaces:**
- Consumes: the `turns.jsonl` lines from Task 3, and the `voice first_audio_s=` lines in `hollie.log`.
- Produces: `first_sound_s(turn: dict, first_audio_s: float) -> float`, which returns `bridge_s` if present, otherwise `answer_s + first_audio_s`. Also `summarize(rows) -> dict` with keys `n`, `median`, `p90`, `under_3s`.

- [ ] **Step 1: Write the failing tests.**
  - `first_sound_s({'answer_s': 1.0, 'bridge_s': None}, 1.06) == 2.06`.
  - `first_sound_s({'answer_s': 9.0, 'bridge_s': 1.2}, 1.0) == 1.2`.
  - `summarize` on `[1, 2, 3, 10]` gives `n=4`, `median=2.5`, `p90=10`, `under_3s=3`.
- [ ] **Step 2: Run** them. Expected: FAIL. Implement. Run again: PASS. Commit.
- [ ] **Step 3: Before run (fast brain off).**
  - Use 30 English questions: the Task 17 list of 20, plus 10 more simple-fact and hand-off questions written into the evidence doc.
  - Play each from the Studio speaker in the Karen voice at volume 95, triggered with `hollie listen`, with about 30 s between questions.
  - Keep `turns.jsonl`. Chinese is deferred until bilingual speech-to-text exists (voice plan Task 19); say so in the doc.
- [ ] **Step 4: After run.**
  - Set `"fast_brain_url": "http://Mac-Studio.local:18080"` in the M1 `config.json`, redeploy, and repeat the same 30.
- [ ] **Step 5: Studio-off check.**
  - Stop `com.kailor.hollie-fastbrain`, ask 3 questions, and confirm agy answers each with no bridge line and `brain='agy'`.
  - Start it again.
- [ ] **Step 6: Report** in `fast-brain-ab.md`:
  - first-sound median, p90 and the number under 3 s, before and after;
  - which brain answered each question;
  - the answer correctness I judged against each question's expected fact, with any fast answer worse than agy's listed by question number;
  - transcripts stay on the M1, and only question numbers and scores go in the doc.
  - Pass mark:
    - simple questions get a first sound in ≤ 3 s;
    - no fast answer is worse than agy's;
    - the Studio-off check passes.
  - If it fails, set `fast_brain_url` back to `''`, redeploy, and report.
- [ ] **Step 7: Commit** `"Measure the fast brain before and after"`.

### Task 5: Fixes from the before/after run (owner: "keep pushing")

Findings from `fast-brain-ab.md`:
- "Can you stop talking?" was answered instead of stopping.
- "Should I invest…" was refused instead of handed off.
- Two hand-offs got no bridge because the Studio was slow (busy training, 2.3 s queue) and hit the 2.5 s limit.
- First sound was later than predicted.

**Files:** Modify `router.py`, `fast_brain.py`, `service.py`, `tts.py`, `listen.py`, and their tests.

- [ ] **Stop and status phrases.** These whole utterances route to `stop`: "can you stop talking", "please stop", "stop please", "be quiet", "quiet please", "that's enough", "shush". "are you there hollie/holly" and "hollie/holly are you there" route to `status`. Test: `test_more_stop_and_status_phrases`.
- [ ] **Firmer hand-off.**
  - The prompt adds: "Never give medical, legal, financial or investment advice yourself, not even a refusal: call ask_big_brain."
  - `ask_big_brain` takes no arguments; the question is already known, and that saves about 0.4 s of output.
  - Test: `test_ask_big_brain_has_no_arguments`.
- [ ] **Slow Studio still gets a bridge.**
  - A timeout returns `Decision('slow')`. Refused, HTTP error and bad JSON stay `unavailable`.
  - `answer()` speaks the bridge on `slow` as well as on `handoff`.
  - Tests: `test_timeout_is_slow`, `test_slow_speaks_bridge`.
- [ ] **Bridge pre-rendered.**
  - `KokoroVoice.prepare(texts)` synthesizes and caches fixed lines at start-up, and `speak` uses the cache for an exact match.
  - Test: `test_prepared_line_skips_synthesis`.
- [ ] **Silence wait 0.7 s** when Silero is in use (`UtteranceCollector(silence_s=0.7)`); the loudness fallback keeps 1.0 s. Test: `test_vad_silence_is_0_7`.
- [ ] Deploy, rerun the 30 questions in Kokoro voices, run the Studio-off check, and update `fast-brain-ab.md`.
- [ ] **Deferred:** stream the fast brain's first sentence to the voice. It only helps answers longer than one sentence; revisit after this run.

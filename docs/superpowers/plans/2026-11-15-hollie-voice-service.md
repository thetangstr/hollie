# Hollie Voice Service Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An always-on “Hey Hollie” service on the cart's M1 that answers general, family-calendar and camera questions aloud, using the owner's Google AI Pro allowance through Antigravity CLI, and recovers from failures without anyone touching it.

**Architecture:** One stdlib-Python LaunchAgent (`hollie_assistant.service`) in the M1's logged-in session owns the microphone, streams audio to the existing openWakeWord service, transcribes with the existing Whisper service, routes deterministically (stop/status local, calendar via read-only Calendar API, vision and general via `agy -p`), and speaks with the existing Piper service. Tasks 1–8 are offline, test-first modules; Tasks 9–13 deploy and pass the spec's live phase gates on the M1.

**Tech Stack:** Python 3.14 stdlib (`/opt/homebrew/bin/python3` on the M1), `unittest`, Wyoming protocol over TCP (existing `audio.py` `send_event`/`read_event`), ffmpeg AVFoundation, Antigravity CLI 1.5.9 (`agy`), Google Calendar API v3 read-only, launchd.

**Spec:** `docs/superpowers/specs/2026-11-15-hollie-voice-service-design.md`

## Global Constraints

- Subscription only: every `agy` call passes `useG1Credits:false` in `--settings`; never pass `--dangerously-skip-permissions`; never add a Gemini/Developer API key.
- `agy` permissions per call: `toolPermission:"request-review"`, allow `read_file(<work_dir>/)`, deny `write_file(*)`, `command(*)`, `unsandboxed(*)`, `read_url(*)`, `execute_url(*)`, `download_url(*)`, `mcp(*)`. `strict` mode is not used (it blocks image reads).
- Model `gemini-3.8-flash-low`; `--print-timeout 30s`; empty `response` with `status:SUCCESS` is a failure.
- Reserve: decline general/vision when the cached Gemini 5-hour or weekly “Remaining” is ≤ 20 %; refresh `agy -p /usage` every 600 s and after each agy turn.
- Calendar: exact scopes `calendar.events.readonly` + `calendar.calendarlist.readonly`; explicitly selected Family calendar; timezone `America/Los_Angeles`; a failed read is never spoken as an empty day; no writes.
- No cloud request without a wake detection. Transcription only runs on audio captured after a detection.
- Audio while Hollie speaks is not transcribed; wake detection stays on (stop is best effort).
- Frames deleted after each turn; no audio or transcripts written to disk; logs contain route names and error codes only.
- Stdlib only; no new pip dependencies. Don't modify the existing `com.smart-home.*` services except adding `--custom-model-dir` in Task 12. No robot motion.
- Run unit tests from `software/`: `python3 -m unittest discover -s tests`.
- Commit on branch `codex/hollie-family-agent` after each task; no push.

## Review Focus

1. **Wake word inside Hollie's own reply or a TV** (“…Jarvis…”) → no new turn starts while she is speaking; only stop is honoured. Test in Task 8.
2. **Wake fires but the person says nothing / Whisper returns noise** (“you”, “.”) → “Sorry, I didn't catch that.”, no agy call. Test in Task 8.
3. **Answer contains markdown, links or a long list** → spoken text has no `*`, `#`, backticks, URLs or `file://` paths and is ≤ 400 chars ending at a sentence boundary. Test in Task 3.
4. **“Tomorrow” asked just before midnight; multi-day all-day events; an event that started yesterday** → correct local date, all-day items listed once, carried-over events say “continuing from earlier”. Tests in Task 5.
5. **Second “Hey Hollie” while she is still thinking** → ignored unless it's a stop, which cancels the agy subprocess and discards its late answer. Test in Task 8.

---

### Task 1: Service settings

**Files:**
- Create: `software/hollie_assistant/service_config.py`
- Test: `software/tests/test_service_config.py`

**Interfaces:**
- Produces: `ServiceSettings` dataclass with fields `home: Path = ~/hollie-assistant`, `agy: Path = ~/.local/bin/agy`, `model: str = 'gemini-3.8-flash-low'`, `print_timeout_s: int = 30`, `timezone: str = 'America/Los_Angeles'`, `calendar_id: str = ''`, `calendar_name: str = 'Family'`, `microphone: str = 'Logitech Webcam C925e'`, `camera: str = 'Logitech Webcam C925e'`, `ffmpeg: str = '/opt/homebrew/bin/ffmpeg'`, `wake_names: list[str] = ['hey_jarvis']`, `reserve_percent: float = 20.0`, `usage_max_age_s: int = 600`, `follow_up_s: int = 30`; properties `state_dir` (`home/'state'`), `work_dir` (`home/'brain'`), `status_file` (`state_dir/'status.json'`), `stop_request` (`state_dir/'stop.request'`), `calendar_token_file` (`home/'secrets/calendar-token.json'`, same name the existing `oauth.setup_calendar` writes to); `validate() -> ServiceSettings`; classmethod `load(path) -> ServiceSettings` (rejects unknown keys, expands `~` in path fields, returns validated).

- [ ] **Step 1: Write failing tests** `test_defaults_validate`, `test_load_rejects_unknown_key` (`{"agent_url": "x"}` → `ConfigError`), `test_rejects_non_gemini_model` (`'claude-opus-5-5-low'` → `ConfigError`), `test_rejects_timeout_over_60`, `test_rejects_reserve_over_90`, `test_rejects_bad_timezone`, `test_paths_derive_from_home` (home `/tmp/h` → `work_dir == Path('/tmp/h/brain')`).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_service_config -v` → FAIL (module missing).
- [ ] **Step 3: Implement** in `service_config.py`, reusing `ConfigError` from `config.py`. Validation: model startswith `gemini-`; `0 < print_timeout_s <= 60`; `0 <= reserve_percent <= 90`; `0 <= follow_up_s <= 120`; `ZoneInfo(timezone)`; `wake_names` non-empty list of str.
- [ ] **Step 4: Run** the same command → PASS; full suite still 51 + new tests passing.
- [ ] **Step 5: Commit** `git add software/hollie_assistant/service_config.py software/tests/test_service_config.py && git commit -m "Add Hollie voice service settings"`

### Task 2: Deterministic router

**Files:**
- Create: `software/hollie_assistant/router.py`
- Test: `software/tests/test_router.py`

**Interfaces:**
- Produces: `Route` frozen dataclass `(kind: str, day_offset: int = 0, question: str = '')`, `kind ∈ {'empty','stop','status','calendar','vision','general'}`; `route(text: str) -> Route`. `question` is the original text stripped.

- [ ] **Step 1: Write failing test** `test_phrase_table` asserting `route(t).kind` (and `day_offset` for calendar) for this exact table:

| text | kind | day_offset |
|---|---|---|
| `''`, `' . '`, `'you'` | empty | |
| `'stop'`, `'Stop.'`, `'cancel'`, `'never mind'`, `'nevermind'`, `'be quiet'`, `'stop talking'` | stop | |
| `'are you there'`, `'are you awake?'`, `'status'` | status | |
| `"what's on the calendar today"`, `'what is on our family calendar'`, `"what's my schedule"`, `'anything on the agenda tomorrow'`, `'what are our plans tomorrow'`, `"what's happening today"` | calendar | 0,0,0,1,1,0 |
| `'what do you see'`, `'what can you see'`, `'what am I holding'`, `'look at this'`, `"what's this"`, `'what is in front of you'`, `'how many fingers am I holding up'` | vision | |
| `'what is the capital of Australia'`, `'tell me a joke'`, `'what day is it today'`, `'stop sign colors in Japan'` | general | |

- [ ] **Step 2: Run** `python3 -m unittest tests.test_router -v` → FAIL.
- [ ] **Step 3: Implement `route`**: normalize (lowercase, strip punctuation except apostrophes, collapse spaces). `empty` when normalized is `''` or in `{'you','uh','um','hmm'}`. `stop` when normalized ∈ `{'stop','cancel','never mind','nevermind','be quiet','quiet','shut up'}` or startswith `'stop talking'`/`'stop it'` (not bare prefix `stop `, so “stop sign …” is general). `status` ∈ `{'are you there','are you awake','status'}`. `calendar` if any of `calendar`, `schedule`, `agenda`, `plans`, `happening today`, `happening tomorrow`; `day_offset=1` if `tomorrow` present. `vision` if any of `what do you see`, `what can you see`, `what am i holding`, `look at`, `what's this`, `what is this`, `in front of you`, `how many fingers`. Else `general`. Order: empty, stop, status, calendar, vision, general.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Route Hollie requests deterministically"` (add both files).

### Task 3: Antigravity answer engine adapter

**Files:**
- Create: `software/hollie_assistant/brain.py`
- Test: `software/tests/test_brain.py`

**Interfaces:**
- Consumes: `ServiceSettings` (Task 1).
- Produces: `BrainReply` frozen dataclass `(ok: bool, text: str, conversation_id: str, error: str)`, `error ∈ {'', 'empty','quota','auth','timeout','failed','cancelled'}`; `agy_settings(work_dir: Path) -> dict`; `agy_command(settings: ServiceSettings, prompt: str, conversation: str | None) -> list[str]`; `parse_reply(stdout: str, stderr: str, returncode: int) -> BrainReply`; `speakable(text: str, limit: int = 400) -> str`; `PREAMBLE: str`; `vision_prompt(frame_name: str, question: str) -> str`; class `Brain(settings, popen=subprocess.Popen)` with `ask(question: str, frame: Path | None, conversation: str | None, cancel: threading.Event) -> BrainReply`.

- [ ] **Step 1: Write failing tests:**
  - `test_settings_lock_down`: `agy_settings(Path('/w'))` equals exactly `{"useG1Credits": False, "toolPermission": "request-review", "permissions": {"allow": ["read_file(/w/)"], "deny": ["write_file(*)","command(*)","unsandboxed(*)","read_url(*)","execute_url(*)","download_url(*)","mcp(*)"]}}`.
  - `test_command_shape`: command starts with str(settings.agy), contains `--settings` followed by JSON equal to `agy_settings(work_dir)`, `--model gemini-3.8-flash-low`, `--output-format json`, `--print-timeout 30s`, ends with `-p <prompt>`; `--conversation abc` present only when conversation given; never contains `--dangerously-skip-permissions`.
  - `test_parse_success`: stdout `{"status":"SUCCESS","response":"Canberra.\n","conversation_id":"c1"}` → `BrainReply(True,'Canberra.','c1','')`.
  - `test_empty_success_is_failure`: same with `"response":""` → `ok False, error 'empty'`.
  - `test_classifies_errors`: `{"status":"ERROR","error":"RESOURCE_EXHAUSTED: quota"}` → `quota`; stderr `You are not logged into Antigravity.` with non-JSON stdout → `auth`; `{"status":"CANCELED"}` → `timeout`; garbage stdout, returncode 1 → `failed`.
  - `test_speakable` (Review Focus 3): `'**Canberra** is the [capital](https://x.y). See file:///Users/a/b.png\n- one\n# two'` → contains `Canberra is the capital.`, no `*`, `#`, `` ` ``, `http`, `file://`; a 900-char three-sentence input → ≤ 400 chars ending with `.`, `!` or `?`.
  - `test_ask_kills_on_cancel`: fake popen whose `poll()` returns None until `kill()` called; cancel set after first poll → `BrainReply(False,'','','cancelled')` and `kill` called.
  - `test_vision_prompt_names_frame`: `vision_prompt('frame-1.jpg','what do you see')` contains `frame-1.jpg`, `file-reading tool`, `no terminal commands`, and the question.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_brain -v` → FAIL.
- [ ] **Step 3: Implement.** `PREAMBLE = "You are Hollie, a friendly household robot. Answer in one or two short spoken sentences in plain words: no markdown, lists or links. "`. Prompt = `PREAMBLE + question`, or `PREAMBLE + vision_prompt(...)` when `frame`. `ask` runs `popen(cmd, cwd=work_dir, stdout=PIPE, stderr=PIPE, text=True)`, polls every 0.05 s for `cancel`, hard wall limit `print_timeout_s + 5` (→ kill, `timeout`), then `parse_reply`. Error classification on lowercased `error` + stderr: `quota`/`resource_exhausted`/`rate limit`/`limit reached` → quota; `not logged`/`sign in`/`authentication required` → auth.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Ask Antigravity under a locked-down profile"`.

### Task 4: Allowance reserve gate

**Files:**
- Create: `software/hollie_assistant/usage.py`
- Test: `software/tests/test_usage.py`

**Interfaces:**
- Produces: `parse_usage(text: str) -> dict[str, float]` keyed `"<group>/<limit>"` (e.g. `"Gemini Models/Five Hour Limit Remaining": 100.0`); class `UsageGate(run: Callable[[], str], reserve: float, max_age_s: float, clock=time.monotonic)` with `allows() -> bool`, `mark_stale() -> None`, `gemini_min() -> float | None`.

- [ ] **Step 1: Write failing tests** with this fixture (tab-separated, from the live spike):
  ```
  Gemini Models	Weekly Limit Remaining	100%	2026-11-23T04:16:37Z
  Gemini Models	Five Hour Limit Remaining	100%	2026-11-16T09:16:37Z
  Claude and GPT models	Weekly Limit Remaining	100%	2026-11-23T04:16:37Z
  ```
  `test_parse_fixture` (3 keys, values 100.0); `test_reserve_boundary` (Gemini five-hour 21% → allows True; 20% → False; weekly 15% with five-hour 90% → False; Claude row at 5% ignored → True); `test_refresh_when_stale` (run called once on first `allows`, not again before 600 s, again after `mark_stale()`); `test_failed_refresh_keeps_last` (run raises after a 50% reading → still uses 50%); `test_unknown_usage_allows` (run raises on first call → True; no credits exist so failing open cannot cost money).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_usage -v` → FAIL.
- [ ] **Step 3: Implement.** Only rows whose group is `Gemini Models` count toward `gemini_min`. In the service, `run` is `lambda: subprocess.run([agy, '--settings', json.dumps(agy_settings(work_dir)), '-p', '/usage', '--print-timeout', '60s'], capture_output=True, text=True, timeout=70, cwd=work_dir).stdout`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Keep a 20 percent allowance reserve"`.

### Task 5: Spoken calendar answers

**Files:**
- Create: `software/hollie_assistant/calendar_speech.py`
- Test: `software/tests/test_calendar_speech.py`

**Interfaces:**
- Consumes: `CalendarDay` and `CalendarService.list_day(calendar_id, day, timezone_name)` from existing `calendar.py`.
- Produces: `spoken_time(iso: str, timezone_name: str) -> str` (`'10 AM'`, `'10:30 AM'`, `'noon'`); `say_day(day: CalendarDay, when: str) -> str` with `when ∈ {'today','tomorrow'}`; `local_day(offset: int, timezone_name: str, now: datetime | None = None) -> date`.

- [ ] **Step 1: Write failing tests** (exact strings):
  - not ok → `"I couldn't reach the family calendar just now."`
  - ok, no events, tomorrow → `"There's nothing on the family calendar tomorrow."`
  - one timed event Soccer 10:00 → `"Today the family calendar has 1 event: Soccer at 10 AM."`
  - all-day Grandma visit + timed Dentist 15:30 → `"Today the family calendar has 2 events: Grandma visit, all day; Dentist at 3:30 PM."` (all-day first, then by start)
  - 8 events → first 6 listed, then `"; and 2 more."`
  - private event summary `Private event` spoken as is.
  - Review Focus 4: event starting the previous day at 22:00 ending today 09:00 → `"Late shift, continuing from earlier"`; `local_day(1,'America/Los_Angeles', now=2026-11-15 23:59 PST)` → `2026-11-16`; `local_day(0, ..., now=2026-11-16 07:59 UTC)` → `2026-11-15`; a multi-day all-day event appears once.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_calendar_speech -v` → FAIL.
- [ ] **Step 3: Implement** the three functions; times in the calendar's local `timezone_name`; `noon` for 12:00, `midnight` for 00:00.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Speak family calendar days from a fixed template"`.

### Task 6: Camera frame and microphone stream

**Files:**
- Create: `software/hollie_assistant/devices.py`
- Test: `software/tests/test_devices.py`

**Interfaces:**
- Consumes: `ServiceSettings`.
- Produces: `CameraError(RuntimeError)`, `MicError(RuntimeError)`; `grab_frame(settings, dest: Path, run=subprocess.run) -> Path`; class `MicStream(settings, popen=subprocess.Popen, chunk_bytes=2560)` with `chunks() -> Iterator[bytes]` (16 kHz mono s16le) and `close()`; `rms(chunk: bytes) -> float`.

- [ ] **Step 1: Write failing tests:** `test_grab_frame_command` (fake `run` records argv: `['/opt/homebrew/bin/ffmpeg','-hide_banner','-loglevel','error','-y','-f','avfoundation','-framerate','30','-video_size','1280x720','-i','Logitech Webcam C925e:none','-ss','1','-frames:v','1','-q:v','3',str(dest)]`, timeout 15; writes a non-empty file → returns dest); `test_grab_frame_missing_file_raises` (`CameraError`); `test_mic_command_uses_device_name` (input `:Logitech Webcam C925e`, `-ar 16000 -ac 1 -f s16le pipe:1`); `test_mic_restarts_after_eof` (first fake process yields 2 chunks then EOF, second yields 1 → `chunks()` yields 3 and popen called twice, with ≥ 1 s backoff via injected sleep); `test_mic_raises_after_five_failed_starts` (`MicError`).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_devices -v` → FAIL.
- [ ] **Step 3: Implement.** Devices are addressed by name, not index (indices change after replug). `MicStream.chunks` reads exact `chunk_bytes` blocks, restarts on EOF with backoff 1, 2, 4, 8, 8 s, and resets the failure count after 10 s of audio.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Address camera and microphone by name"`.

### Task 7: Wake client and utterance capture

**Files:**
- Create: `software/hollie_assistant/listen.py`
- Test: `software/tests/test_listen.py`

**Interfaces:**
- Consumes: `send_event`, `read_event`, `AudioError` from `audio.py`; `rms` from `devices.py`.
- Produces: class `WakeClient(names: list[str], port: int = 10400, connect=socket.create_connection)` with `feed(chunk: bytes) -> str | None` (returns detected name; reconnects on `OSError`, re-sending `detect` + `audio-start`); class `UtteranceCollector(threshold: float = 300, silence_s: float = 1.0, max_s: float = 8.0, no_speech_s: float = 4.0)` with `feed(chunk: bytes) -> bool` (True when done), `pcm: bytes`, `voiced: bool`.

- [ ] **Step 1: Write failing tests:** `test_wake_handshake_and_detection` against an in-process TCP server: client sends `detect` with `{"names": ["hey_jarvis"]}`, then `audio-start` `{rate:16000,width:2,channels:1}`, then `audio-chunk` per feed; server replies `detection` `{"name":"hey_jarvis_v0.1"}` → `feed` returns `'hey_jarvis_v0.1'` within two feeds; `test_wake_reconnects` (server closes; next `feed` reconnects and re-sends `detect`); `test_utterance_ends_after_silence` (0.5 s loud at RMS 2000 then 1.0 s silence → done, `voiced True`, pcm length 1.5 s × 32000); `test_utterance_cap_8s`; `test_no_speech_ends_unvoiced` (4.0 s silence → done, `voiced False`).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_listen -v` → FAIL.
- [ ] **Step 3: Implement.** `feed` sends the chunk then drains ready events with `select` timeout 0; detection when event type is `detection`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `git commit -m "Stream audio to openWakeWord and capture utterances"`.

### Task 8: Service loop, status and stop

**Files:**
- Create: `software/hollie_assistant/service.py`
- Test: `software/tests/test_service.py`

**Interfaces:**
- Consumes: everything above; `AudioClient.transcribe`/`synthesize`/`speak` from `audio.py` (pass a settings-like object exposing `state_dir`); `CalendarService`, `GoogleCalendarHTTP`, `TokenSource` from `calendar.py`.
- Produces: `PHRASES: dict[str,str]`; class `Hollie(settings, stt, tts, brain, calendar, camera, usage, clock=time.monotonic)` with `answer(text: str, cancel: Event) -> str`, `on_utterance(text: str) -> None`, `busy: bool`, `status() -> dict`; `run_forever(settings)`; CLI `python3 -m hollie_assistant.service run|stop|status`.

`PHRASES` (exact): `didnt_catch` “Sorry, I didn't catch that.”; `brain_down` “I can't reach my brain right now.”; `quota` “I've used up my thinking allowance. It resets later.”; `reserve` “I'm saving the rest of today's allowance. Ask me again later.”; `auth` “I need to be signed in again.”; `camera` “My camera isn't working right now.”; `calendar_unset` “The family calendar isn't set up yet.”; `status_ok` “I'm here and listening.”; `mic_lost` “My microphone is disconnected.”

- [ ] **Step 1: Write failing tests** with fakes for every dependency:
  - `test_general_uses_brain_and_follow_up`: first general question → brain called with `conversation=None`; reply `c1` at t=0; second at t=20 → `conversation='c1'`; third at t=60 → `None` (follow-up 30 s).
  - `test_calendar_never_calls_brain` (route calendar, offset 1 → `list_day` called with tomorrow's local date; spoken `say_day` output).
  - `test_calendar_unset` (empty `calendar_id` → `PHRASES['calendar_unset']`).
  - `test_vision_grabs_frame_then_deletes_it` (frame path inside `work_dir`; file absent after `answer`; camera failure → `PHRASES['camera']`, no brain call).
  - `test_reserve_blocks_general_and_vision_not_calendar`.
  - `test_brain_errors_map_to_phrases` (`quota`, `auth`, `timeout`→`brain_down`, `empty`→`brain_down`, `failed`→`brain_down`).
  - Review Focus 2: `test_empty_transcript` (`'you'` → `didnt_catch`, brain not called).
  - Review Focus 5: `test_second_wake_while_busy` (`busy True`, `on_utterance('what time is it')` → ignored; `on_utterance('stop')` → current cancel Event set; late brain reply not spoken).
  - Review Focus 1: `test_detection_during_speech_starts_no_turn` (while state is `speaking`, a detection followed by a non-stop utterance starts no new turn; a `stop` utterance cancels playback).
  - `test_stop_request_file` (`stop.request` present → cancel set and file removed).
  - `test_status_dict_keys` == `{'state','updated_at','last_route','last_error','usage_min_percent'}`; contains no transcript text.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_service -v` → FAIL.
- [ ] **Step 3: Implement.** `run_forever`: main thread iterates `MicStream.chunks()`, feeds `WakeClient`; on detection (ignored for 2 s after the previous one) play `/System/Library/Sounds/Tink.aiff` via `afplay`, feed chunks to a fresh `UtteranceCollector`, play `/System/Library/Sounds/Pop.aiff` when done, transcribe on a worker thread (unvoiced → no transcription, nothing spoken), and dispatch through `on_utterance`. Only one turn worker at a time; the worker runs `answer` then `tts.speak` with the turn's cancel Event; `usage.mark_stale()` after any brain call. Status JSON written via `private_write` on every state change (`idle`,`listening`,`thinking`,`speaking`,`error`). `MicError` → speak `mic_lost` once, retry every 10 s. `stop` CLI touches `stop.request`; the loop checks it every chunk. Logging: one line per turn, `route` and `error` only, to `state_dir/'hollie.log'` (rotate at 1 MB, keep 3).
- [ ] **Step 4: Run** the full suite `python3 -m unittest discover -s tests` → all PASS.
- [ ] **Step 5: Commit** `git commit -m "Run Hollie as one always-on voice loop"`.

### Task 9: Deploy Phase 1 on the stock wake word

**Files:**
- Create: `software/deploy/com.hollie.voice.plist`, `software/deploy/deploy.sh`
- Create: `docs/hardware-checks/hollie-voice-2026-11/phase1.md`

**Interfaces:**
- Consumes: `python3 -m hollie_assistant.service run` from Task 8.

- [ ] **Step 1: Write the plist**: label `com.hollie.voice`, `ProgramArguments` `/opt/homebrew/bin/python3 -m hollie_assistant.service run --config /Users/shisan/hollie-assistant/config.json`, `WorkingDirectory` `/Users/shisan/hollie-assistant/software`, `KeepAlive` true, `RunAtLoad` true, `ThrottleInterval` 10, `ProcessType` `Interactive`, stdout/stderr under `/Users/shisan/hollie-assistant/state/`. `deploy.sh` rsyncs `software/hollie_assistant/` (excluding `model_proxy.py`, `budget.py`, `bootstrap.py`, `agent.py`, `context.py`, `foreground.py`, `__pycache__`) to the M1, writes `config.json` only if absent, copies the plist to `~/Library/LaunchAgents/`, and runs `launchctl bootout` (ignore failure) then `launchctl bootstrap gui/$(id -u)`.
- [ ] **Step 2: Deploy**: run `software/deploy/deploy.sh`; expected `launchctl print gui/501/com.hollie.voice` shows `state = running`.
- [ ] **Step 3: Grant permissions**: check `status.json`; if the mic yields only zeros or the camera hangs under launchd, the owner approves the macOS Microphone/Camera prompts on the M1 desktop. If no prompt can attach to a launchd-run interpreter, wrap the command in a minimal signed-ad-hoc `.app` launched by the agent and record which approach worked. Expected: nonzero RMS logged.
- [ ] **Step 4: Find agy's history location**: after one general turn, list new/changed files under `~/.gemini/antigravity-cli/` and `~/.gemini/antigravity/`; implement `Brain.purge(conversation_id)` (test first, in `test_brain.py`: deletes only entries containing that id) and call it when the follow-up window closes; verify the next `agy -p` and a `--conversation` on a different id still work. Commit.
- [ ] **Step 5: Live acceptance (owner-attended)**: “Hey Jarvis, what's the capital of Australia?” answered aloud; 5 consecutive general questions answered; “Hey Jarvis, stop” during thinking stops it; `kill -9` the service → launchd restarts it within 15 s and it answers again; one 10-minute stretch of normal room talk with no turn started. Record pass/fail per item in `phase1.md` (no transcripts). Commit.

### Task 10: Phase 2 — family calendar live

**Files:**
- Modify: `software/hollie_assistant/oauth.py` (only if `setup_calendar` needs `ServiceSettings`; it already reads `settings.calendar_token_file`)
- Create: `docs/hardware-checks/hollie-voice-2026-11/phase2.md`

- [ ] **Step 1: Owner creates the OAuth client**: Google Cloud project (no billing), enable Calendar API, OAuth consent screen *External*, publish to **In production** (Testing mode expires refresh tokens after 7 days), Desktop-app client JSON saved on the M1 at `~/hollie-assistant/secrets/calendar-client.json` (mode 600). Agent writes these steps for the owner; never handles the secret in chat.
- [ ] **Step 2: Consent on the M1 desktop**: run `python3 -c "from hollie_assistant.oauth import setup_calendar; from hollie_assistant.service_config import ServiceSettings; setup_calendar(ServiceSettings(), '/Users/shisan/hollie-assistant/secrets/calendar-client.json')"` in a desktop Terminal; owner approves the two read scopes. Expected: token file mode 600.
- [ ] **Step 3: Select the calendar**: list calendars via `CalendarService.list_calendars()`; owner confirms which is Family; write its id into `config.json` `calendar_id`; restart the agent.
- [ ] **Step 4: Live acceptance**: spoken today and tomorrow match the owner's visible Family calendar, including all-day items; with Wi-Fi off, “what's on the calendar” → “I couldn't reach the family calendar just now.” Record in `phase2.md`; commit.

### Task 11: Phase 3 — vision live

- [ ] **Step 1**: “Hey Jarvis, what am I holding?” with two different objects → both described correctly; record capture-to-speech seconds in `docs/hardware-checks/hollie-voice-2026-11/phase3.md`.
- [ ] **Step 2**: confirm `~/hollie-assistant/brain/` holds no `.jpg` after each turn. Commit the evidence.

### Task 12: Phase 4 — custom “Hey Hollie” wake model

**Files:**
- Create: `docs/hardware-checks/hollie-voice-2026-11/phase4.md`

- [ ] **Step 1: Train** a `hey_hollie` openWakeWord model (the M1's wyoming-openwakeword loads **`.tflite`** custom models). Use the local trainer or the patched Colab from `docs/hollie-plan.md` §Voice, with synthetic Piper clips plus household recordings (owner and family each say “Hey Hollie” ~10 times) and room/TV negatives.
- [ ] **Step 2: Install**: copy to `~/voice-stack/wake-models/hey_hollie.tflite`; add `--custom-model-dir /Users/shisan/voice-stack/wake-models` to `com.smart-home.openwakeword.plist` (back it up first), reload it; set `wake_names: ["hey_hollie"]` in `config.json`; restart `com.hollie.voice`.
- [ ] **Step 3: Live acceptance**: ≥ 9/10 wakes at ~2 m across household speakers; zero wakes in a 30-minute TV/conversation sample. If it fails, retrain with the misses as positives and false wakes as negatives (max two retrains, then report). Record; commit.

### Task 13: Phase 5 — recovery soak, operator guide, review

**Files:**
- Create: `docs/hollie-voice-operator.md`, `docs/hardware-checks/hollie-voice-2026-11/phase5.md`

- [ ] **Step 1: Owner enables automatic login** for `shisan` (System Settings → Users & Groups) after turning FileVault off; agent provides the steps, owner enters the admin password.
- [ ] **Step 2: Recovery checks**: unplug/replug the C925e mid-idle → “My microphone is disconnected.” then answers again; network off → `brain_down` within 35 s, recovers when back; reboot the M1 → answers with nobody touching it; reserve: a one-off script on the M1 (not shipped) builds `Hollie` from the live config but with a `UsageGate` whose `run` returns the Task 4 fixture at 20 % → `answer('tell me a joke')` returns `PHRASES['reserve']` and `answer("what's on the calendar")` still reads the calendar.
- [ ] **Step 3: 24-hour unattended run**: `status.json` shows no stuck `thinking`/`speaking` state > 60 s; log shows restarts, if any, recovered.
- [ ] **Step 4: Operator guide** from observed behaviour: start/stop/status commands, where logs live, re-signing agy (`ssh -t … agy`), what each spoken error means, reboot behaviour.
- [ ] **Step 5: Whole-branch review** (one fresh reviewer), fix important findings, rerun the suite, record the quota-exhausted path as “simulated only” unless it happened live. Commit.

---

## Phase 1b — listening quality (added 2026-11-16, owner-approved; runs before Task 10)

Spec: the *Amendment 2026-11-16* section. Execution order: 14 → 15 → 16 → 17, then Task 9's remaining live acceptance, then Task 12 (training has already started on the Studio). The mic-hardware decision goes on the tracker as an ask after Task 17.

### Task 14: Hearing log (test mode) and wake-detection logging

**Files:** Create `software/hollie_assistant/hearing.py`, `software/tests/test_hearing.py`. Modify `service_config.py` (+ `debug_hearing: bool = False`, `debug_keep: int = 200`, property `hearing_dir = state_dir/'heard'`), `service.py`.

**Interfaces:** Produces `HearingLog(directory, keep, clock=time.time).record(pcm: bytes, text: str, route: str) -> Path` (writes `<ms>.wav`, 16 kHz mono s16; appends `{"at","file","text","route","seconds","peak_rms"}` to `heard.jsonl`; dir 0700, files 0600; deletes the oldest WAVs beyond `keep`).

- [ ] Tests first: `test_record_writes_wav_and_line`, `test_prunes_oldest_beyond_keep`, `test_files_are_private`; config tests `test_debug_hearing_defaults_off` and `test_debug_keep_must_be_positive`; service test `test_hearing_only_when_enabled` (the dispatch helper calls `record` only when `debug_hearing`). Run → FAIL. Implement → PASS.
- [ ] `run_forever` logs `wake name=<name>` for every detection, `wake ignored` when suppressed, and `capture seconds=<s> voiced=<bool>` when a capture ends. The debug window shows the last heard text when the log is on.
- [ ] Full suite green; commit "Add an opt-in hearing log and log wake detections".

### Task 15: Ignore Hollie's own voice

**Files:** Modify `service.py`, `tests/test_service.py`.

**Interfaces:** `Hollie.hears_wake(now) -> bool` is False while `state == 'speaking'` or `now < spoke_until + ECHO_TAIL_S` (1.5). `_turn` sets `spoke_until = clock()` after `tts.speak` returns. `on_detection` returns False (and cancels nothing) when `hears_wake` is False.

- [ ] Tests first: `test_wake_ignored_while_speaking` (no cancel), `test_wake_ignored_inside_echo_tail` (1.0 s after → False), `test_wake_heard_after_tail` (2.0 s → True). Replace the Task 8 barge-in test with the first one (ruling ledgered). FAIL → implement → PASS; full suite; commit "Ignore wake words in Hollie's own voice".

### Task 16: Silero VAD end-of-speech

**Files:** Create `software/hollie_assistant/vad.py`, `software/tests/test_vad.py`, `software/requirements.txt` (`numpy`, `onnxruntime`). Modify `listen.py` (`UtteranceCollector(is_speech=None, …)`: when `None`, the RMS threshold applies), `service.py`, `deploy/deploy.sh`, `deploy/com.hollie.voice.plist`.

**Interfaces:** `SileroVAD(model_path, threshold=0.5, session=None)`; `.is_speech(chunk: bytes) -> bool` splits 16 kHz s16 audio into 512-sample windows (carrying the remainder across calls), keeps the model state between windows, and returns True if any window's probability ≥ threshold; `.reset()`. `load_vad(settings) -> SileroVAD | None` (None plus a log line if onnxruntime or the model is missing).

- [ ] Tests first, with a fake session: windowing and remainder carry, state passed back, threshold; collector with an injected `is_speech`: ends after 1.0 s of non-speech once voiced, gives up after `no_speech_s`. Then a real-model test (skipped without onnxruntime): a `say`-generated question WAV is speech, and 2 s of zeros is not. FAIL → implement → PASS.
- [ ] Deploy: `uv venv --python 3.12 ~/hollie-assistant/venv` plus requirements; the Silero v5 ONNX model goes in `~/hollie-assistant/models/silero_vad.onnx` with its sha256 recorded in deploy.sh; the plist runs the venv python. Verify the log says `vad=silero`.
- [ ] Full suite green; commit "Detect end of speech with Silero VAD".

### Task 17: Speech-to-text side-by-side and upgrade

**Files:** Create `software/tools/stt_compare.py`, `docs/hardware-checks/hollie-voice-2026-11/stt-compare.md`.

- [ ] Sample set: 20 household questions played from the Studio speaker in 3 voices at about 1.5 m, captured through the hearing log, plus any owner clips. Expected texts are kept beside them on the M1 only.
- [ ] Candidates on the M1: faster-whisper `tiny.en` (current), `base.en`, `small.en`, `distil-small.en` (int8), and Apple on-device recognition if a small Swift CLI works on macOS 26. Report WER, median and p90 latency, and RAM for each.
- [ ] Pick the lowest WER with p90 ≤ 1.0 s for a 3 s clip. Back up `com.smart-home.whisper.plist`, switch the model (or the backend), and confirm live. Record the results in `stt-compare.md` (scores only, no transcripts); commit.

## Phase 1c — voice and languages (added 2026-11-16, owner-approved)

The owner auditioned 13 voices on Hollie's speaker. The pick was Kokoro `af_heart` ("voice 9"), in the int8 build ("use B"). The wake word stays English. Chinese and mixed Chinese–English understanding was also requested.

### Task 18: Kokoro "Heart" voice with sentence streaming

**Files:** Create `software/hollie_assistant/tts.py` and `software/tests/test_tts.py`. Modify `service_config.py`, `service.py` (`build`), `requirements.txt` (`kokoro-onnx`, `soundfile`) and `deploy/deploy.sh` (fetch the models with pinned sha256).

**Interfaces:**
- `split_sentences(text) -> list[str]`.
- `KokoroVoice(model_path, voices_path, voice='af_heart', speed=1.0, engine=None, play=None)`.
  - `.speak(text, cancel)` generates sentence by sentence on a producer thread, one sentence ahead of playback.
  - Sentences are played in order; nothing more is played once `cancel` is set.
  - `play(samples, rate, cancel)` defaults to a temporary WAV played with afplay.
- `FallbackTTS(primary, backup).speak(text, cancel)`: on any exception from the primary, logs `tts fallback error=<class>` and speaks with the backup (Piper).
- Config: `tts_engine: 'kokoro'|'piper' = 'kokoro'`, `voice: str = 'af_heart'`, `voice_speed: float = 1.0` (0.5–2.0).

**Steps:**
- [ ] Tests first (all with a fake engine and player):
  - `test_split_sentences`
  - `test_speaks_sentences_in_order`
  - `test_cancel_stops_before_next_sentence`
  - `test_fallback_on_primary_error`
  - `test_voice_settings_validate`

  Run them and watch them FAIL. Implement until they PASS.
- [ ] Deploy:
  - models in `~/hollie-assistant/models/` with sha256 checked:
    - int8 `6e742170…06cb`
    - voices `bca610b8…bf7d`
  - live check: a general question is answered in the Heart voice.
  - measure: the time from the answer arriving to the first audio is under 1 s.
- [ ] Commit.

### Task 19: Chinese and mixed Chinese–English (evaluate, then build)

Assumption, pending the owner's word: Hollie answers in the language the person mostly used.

- [ ] Speech-to-text evaluation on the M1, using the Task 17 method:
  - candidates: SenseVoice-Small (sherpa-onnx) and multilingual Whisper `small`
  - test set: the 20 English questions, plus 20 Mandarin and 20 mixed sentences, recorded through the cart's mic using the macOS Tingting/Meijia voices; real household voices are added when available
  - pick on English WER (it must not lose to small.en by more than 0.02), Chinese CER, mixed accuracy and latency
- [ ] Router: Chinese keywords for stop, status, calendar and vision, with tests. "Holly" is accepted as "Hollie".
- [ ] Brain preamble: answer in the language the person used.
- [ ] Voice: when a reply is mostly Chinese, use a Kokoro Mandarin voice (`zf_*`), or the Kokoro v1.1-zh model if mixed sentences sound wrong. Run an owner audition before switching.

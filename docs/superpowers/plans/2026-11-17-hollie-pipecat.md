# Hollie on Pipecat Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new Hollie conversation service on Pipecat that hears whole questions, can be interrupted, ignores speech not
meant for her, routes local-first, speaks English and Mandarin, and replaces `com.hollie.voice` only after it beats it on
labelled recordings.

**Architecture:** One Pipecat pipeline on the M1 (`software/hollie_pipecat/`): local audio in → echo cancel → wake gate
→ Silero VAD + Smart Turn v3 → multilingual Whisper → follow-up gate → keyword fast paths → Studio Qwen (OpenAI API) with
tools → sentence TTS (Kokoro EN/ZH) → speaker. Hollie's domain modules in `software/hollie_assistant/` (house, ha,
calendar, calendar_speech, timer, persona, brain/agy, usage, devices camera, router, listen.WakeClient, hearing) are
imported, not copied.

**Tech Stack:** Python 3.14, pipecat-ai 1.15.0 (extras: local, local-smart-turn, mlx-whisper, kokoro, openai, silero),
pywebrtc-audio, PortAudio (Homebrew), openWakeWord over Wyoming (existing service), mlx_lm.server on the Studio, agy CLI.

**Spec:** `docs/superpowers/specs/2026-11-17-hollie-pipecat-rebuild-design.md`

## Global Constraints

- Pin `pipecat-ai==1.15.0` and every model file (Smart Turn ONNX, Whisper, Kokoro voices) by version or sha256.
- Runs on the M1 (8 GB RAM, Python 3.14 venv at `~/hollie-pipecat/venv`, launchd user agent `com.hollie.pipecat`).
  Only one of `com.hollie.voice` / `com.hollie.pipecat` runs at a time.
- Subscription-only cloud: no paid API keys or credits. Gemini only through agy, behind `UsageGate`.
- Never controllable: garage, alarms, locks, doors, cameras, security, oven (`house.blocked`), checked on the utterance
  and device names. No thermostat change and no vacuum `start`/`clean_rooms` from follow-up speech. No `look` photo
  from follow-up speech. Calendar read-only.
- Logging: normal mode logs only route, tool, reason, timings (no words, no audio). Words and audio, including speech
  the gate ignored, only when `debug_hearing` is on or `state/record-only` exists; on the M1 only.
- Secrets stay in M1 `~/hollie-assistant/secrets/` and `config.json` (0600); never in the repo, logs or chat. Real
  household device/room names and kids' names never in committed files (eval data in gitignored `software/tools/local/`).
- Turn defaults (tuned later in Task 13): VAD stop 0.25 s, Smart Turn fallback silence 3.0 s, turn cap 30 s,
  follow-up window 15 s after Hollie finishes speaking (plus 1.5 s echo tail), history 3 exchanges cleared after 30 s.
- Stop words: `stop`, `停`, `停下`, `别说了`, `算了` (plus the wake word) interrupt her while she speaks; nothing else does.
- Work on branch `hollie-pipecat` in worktree `.worktrees/hollie-pipecat`; tests: `cd software && python -m pytest tests -q`.

## Review Focus

1. Speech that starts right after "Hey Hollie", over the chime: the first words must reach STT (pre-roll + chime in the
   echo reference). Test in Task 2.
2. Hollie's own voice or chime with echo cancel not yet converged must not start a turn or interrupt her. Test in Task 4.
3. The follow-up window opens when she finishes speaking (after a 20 s cloud answer too), not when the reply text
   arrives. Test in Task 2.
4. Studio unreachable or slow, or agy usage gate closed: she still says something (bridge + agy, or the "can't reach"
   phrase), never silence. Test in Task 8.
5. A reply mixing Chinese and English is spoken by the right voice per sentence, not Chinese read by the English voice.
   Test in Task 10.

---

### Task 0: Package, pinned environment, M1 venv

**Files:**
- Create: `software/hollie_pipecat/__init__.py`, `software/hollie_pipecat/requirements.txt`, `software/deploy/pipecat_venv.sh`
- Test: `software/tests/hp_tests/test_imports.py`

**Interfaces:**
- Produces: importable package `hollie_pipecat`; requirements file pinning `pipecat-ai[local,local-smart-turn,mlx-whisper,kokoro,openai,silero]==1.15.0` and `pywebrtc-audio` (exact version).

- [ ] **Step 1:** Create the worktree and branch `hollie-pipecat` (superpowers:using-git-worktrees).
- [ ] **Step 2: Failing test** `test_pipecat_pinned`: `import pipecat; assert pipecat.__version__ == '1.15.0'`; `test_smart_turn_loads`: `LocalSmartTurnAnalyzerV3()` constructs without network; `test_aec_imports`: `import pywebrtc_audio`.
- [ ] **Step 3:** Run it on the Studio dev venv. Expected: FAIL (module not found).
- [ ] **Step 4:** Write requirements and `pipecat_venv.sh` (creates `~/hollie-pipecat/venv` on the M1 with Python 3.14, `brew install portaudio` if missing, `pip install -r`, pre-downloads model files into `~/hollie-pipecat/models` and prints their sha256).
- [ ] **Step 5:** Run tests locally and via `ssh shisan@shisans-mac-mini.local` in the M1 venv. Expected: PASS on both. If a dependency has no cp314 arm64 wheel, stop and ledger it (Python 3.13 venv is the fallback, owner told).
- [ ] **Step 6:** Commit.

### Task 1: Settings

**Files:**
- Create: `software/hollie_pipecat/settings.py`
- Test: `software/tests/hp_tests/test_settings.py`

**Interfaces:**
- Consumes: `hollie_assistant.service_config.ServiceSettings.load(path)`.
- Produces: `PipecatSettings(base: ServiceSettings, vad_stop_s=0.25, turn_fallback_s=3.0, turn_cap_s=30.0, stt_model: str, voice_en: str, voice_zh: str)` with `PipecatSettings.load(path) -> PipecatSettings` reading the same `config.json` (new keys optional, under `"pipecat": {...}`); `validate()` raises `ConfigError` outside `0.1<=vad_stop_s<=1`, `1<=turn_fallback_s<=10`, `10<=turn_cap_s<=120`.

- [ ] **Step 1: Failing tests:** defaults equal the Global Constraints values; a config without `"pipecat"` loads; `turn_cap_s=5` raises `ConfigError`; base fields (`follow_up_listen_s`, `ha_url`, `calendar_id`) pass through unchanged.
- [ ] **Step 2:** Run. Expected: FAIL (no module).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS. Commit.

### Task 2: Wake gate and follow-up window

**Files:**
- Create: `software/hollie_pipecat/wake_gate.py`
- Test: `software/tests/hp_tests/test_wake_gate.py`

**Interfaces:**
- Consumes: `hollie_assistant.listen.WakeClient(names, port)` with `.feed(chunk) -> name|None` (wrapped behind a `detect(chunk: bytes) -> bool` callable so tests inject a fake); Pipecat `FrameProcessor`, `InputAudioRawFrame`, `BotStartedSpeakingFrame`, `BotStoppedSpeakingFrame`, `InterruptionTaskFrame`.
- Produces: `WakeGate(detect, clock, follow_up_s=15.0, echo_tail_s=1.5, pre_roll_s=0.5, chime: bytes)`, a `FrameProcessor` with `state in {'idle','listening','follow_up','speaking'}` and `follow_up: bool` (True when the current turn began without the wake word). It drops `InputAudioRawFrame` when idle; on a detection while idle it pushes the chime as output audio, passes the last `pre_roll_s` of audio, and goes `listening`; on `BotStoppedSpeakingFrame` it opens `follow_up` until `clock() + echo_tail_s + follow_up_s`, then `idle`; on a detection while `speaking` it pushes an interruption and goes `listening`. Turn-end handling resets `follow_up` per turn. Downstream processors read `gate.follow_up`.

- [ ] **Step 1: Failing tests:**
  - `test_idle_drops_audio`: no detection → zero audio frames downstream.
  - `test_wake_passes_pre_roll_and_speech`: detection at t=1.0, speech frames from t=1.2 → downstream receives frames from t≥0.5 onward and one chime output frame (Review Focus 1).
  - `test_follow_up_opens_after_bot_stops`: bot speaks t=2–22 (`BotStarted` at 2, `BotStopped` at 22) → audio passes until t=38.5, dropped at t=38.6; `follow_up` True for turns in that window (Review Focus 3).
  - `test_wake_while_speaking_interrupts`: detection during `speaking` → an `InterruptionTaskFrame` pushed and state `listening`, `follow_up` False.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement with an injected `clock` (monotonic seconds) and frame timestamps from the clock.
- [ ] **Step 4:** Run. Expected: PASS. Commit.

### Task 3: Echo cancellation filter

**Files:**
- Create: `software/hollie_pipecat/echo.py`
- Test: `software/tests/hp_tests/test_echo.py`

**Interfaces:**
- Produces: `SpeakerTap(FrameProcessor)` (placed right before transport output; copies every `OutputAudioRawFrame` and the chime, resampled to 16 kHz mono, into a shared `Reference` ring buffer); `Reference(capacity_s=2.0)` with `write(pcm: bytes, at: float)` and `read(n: int, at: float) -> bytes` (silence when empty); `EchoCanceller(BaseAudioFilter)` built with a `Reference`, processing 10 ms frames through `pywebrtc_audio` with AEC + noise suppression, `delay_ms` configurable (default from Task 12 measurement).

- [ ] **Step 1: Failing tests:** `test_reference_silence_when_empty`; `test_cancels_played_tone`: reference = 1 kHz tone at −20 dBFS; mic = same tone delayed 40 ms at −26 dBFS + white noise "speech" at −30 dBFS; after 2 s convergence the tone band energy in the output is ≥ 15 dB lower than in the input while broadband noise energy drops < 6 dB.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS. If the canceller cannot reach 15 dB on the synthetic test, ledger it and fall back to the macOS VoiceProcessingIO helper (separate task, owner told). Commit.

### Task 4: Turn taking and stop-word interruptions

**Files:**
- Create: `software/hollie_pipecat/turns.py`
- Test: `software/tests/hp_tests/test_turns.py`

**Interfaces:**
- Consumes: `PipecatSettings` (Task 1); Pipecat `SileroVADAnalyzer(params=VADParams(stop_secs=...))`, `LocalSmartTurnAnalyzerV3`, `TurnAnalyzerUserTurnStopStrategy`, `UserTurnStrategies`, `BaseUserTurnStartStrategy`.
- Produces: `STOP_WORDS = ('stop', '停', '停下', '别说了', '算了')`; `is_stop(text: str) -> bool` (whole-word for English, substring for Chinese, after `hollie_assistant.router.normalize`); `StopWordStartStrategy(BaseUserTurnStartStrategy)`: while the bot speaks, starts a turn (with interruption) only on a transcription where `is_stop` is true, ignoring all other speech; when the bot is silent it defers to the normal VAD start; `turn_strategies(settings) -> UserTurnStrategies` (start: `[StopWordStartStrategy, VAD start]`, stop: Smart Turn with `turn_fallback_s` silence fallback) and `turn_cap_s` enforced by `user_turn_stop_timeout`/a cap.

- [ ] **Step 1: Failing tests:**
  - `test_is_stop`: True for "Stop.", "okay stop", "停", "别说了"; False for "stopwatch" and "nonstop". ("I can't stop laughing" is True: accepted, whole-word match is the rule.)
  - `test_speech_during_bot_does_not_start_turn`: bot speaking + transcription "I'm sorry, I'm sorry" → no turn started (Review Focus 2).
  - `test_stop_during_bot_interrupts`: bot speaking + "stop" → turn started with interruption.
  - `test_turn_strategies_values`: VAD `stop_secs == 0.25`, fallback 3.0, cap 30.0 from settings.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement (model `StopWordStartStrategy` on Pipecat's `MinWordsUserTurnStartStrategy` structure).
- [ ] **Step 4:** Run. Expected: PASS. Commit.

### Task 5: Multilingual speech-to-text, chosen by measurement

**Files:**
- Create: `software/hollie_pipecat/stt.py`, `software/tools/stt_bench.py`
- Test: `software/tests/hp_tests/test_stt.py`

**Interfaces:**
- Produces: `make_stt(settings) -> STTService`; transcription frames carry `language` ('en' or 'zh') and, where the backend provides them, `no_speech_prob` and `avg_logprob` in the frame's result metadata, read by `stt_confidence(frame) -> (no_speech_prob|None, avg_logprob|None)`.
- Candidates: `WhisperSTTServiceMLX` with `LARGE_V3_TURBO_Q4`, and multilingual whisper.cpp (`small`, `medium`) behind the existing Wyoming service.

- [ ] **Step 1: Failing tests:** `test_make_stt_uses_setting` (the chosen model id from settings); `test_stt_confidence_missing_fields_is_none`.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement `make_stt` and `stt_confidence`.
- [ ] **Step 4:** Write `stt_bench.py <wav-dir> <transcripts.jsonl>`: word error rate (English) / character error rate (Mandarin), real-time factor and peak RSS for each candidate. Run on the M1 against `state/heard-frozen-2026-11-17` plus the Mandarin clips from Task 13's first session (if not yet recorded, run English now and Mandarin later; ledger it).
- [ ] **Step 5:** Pick the fastest candidate with English WER ≤ small.en's on the same clips and Mandarin CER ≤ 15%, peak RSS ≤ 2.5 GB. Ledger the numbers and the choice as a Ruling. Run tests: PASS. Commit.

### Task 6: "Said to me?" follow-up gate

**Files:**
- Create: `software/hollie_pipecat/directed.py`
- Test: `software/tests/hp_tests/test_directed.py`

**Interfaces:**
- Consumes: `stt_confidence` (Task 5); `WakeGate.follow_up` (Task 2); `hollie_assistant.service.STT_NOISE`; the Studio endpoint (`fast_brain_url`, token) for one classification call.
- Produces: `Verdict = Literal['answer', 'silent', 'ask']`; `judge(text, follow_up: bool, no_speech_prob, avg_logprob, previous: tuple[str, str] | None, classify) -> Verdict` where `classify(text, previous) -> bool` is the fast-model "addressed to Hollie and a complete request?" call (`max_tokens` 1, answer `yes`/`no`, 1.0 s timeout; timeout → treat as not directed on follow-ups); `DirectedGate(FrameProcessor)` that drops transcriptions judged `silent` and turns `ask` into Hollie saying "Yes?" (or "嗯？" for Chinese).
- Rules: woken turn → `answer`, except a fragment (≤ 2 words that are fillers like "um", "uh", "so", "yeah so", "嗯") → `ask`. Follow-up turn → `silent` if text is empty, in `STT_NOISE`, `no_speech_prob > 0.6`, `avg_logprob < −1.0`, or `classify` says no; else `answer`. Thresholds are tuned in Task 13.

- [ ] **Step 1: Failing tests (classify faked):** woken "Whales." → `answer`; woken "Um..." → `ask`; follow-up "Bye-bye." with classify False → `silent`; follow-up "And tomorrow?" after ("What's on today?", "...") with classify True → `answer`; follow-up "Thank you." (STT_NOISE) → `silent` without calling classify; follow-up with classify timing out → `silent`.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS. Commit.

### Task 7: Fast brain prompt and tools (pure functions)

**Files:**
- Create: `software/hollie_pipecat/brain.py`, `software/hollie_pipecat/tools.py`
- Test: `software/tests/hp_tests/test_brain_prompt.py`, `software/tests/hp_tests/test_tools.py`

**Interfaces:**
- Consumes: `persona.ABOUT`; `house.House` (`ready`, `tool()`, `act(args, woken)`), `house.blocked`; `calendar.CalendarService.list_range(calendar_id, day, days, tz)`; `calendar_speech.calendar_lines(events, tz)`.
- Produces: `SYSTEM: str` (no "anything you are not sure about"; `ask_big_brain` only for current or changing facts, web search, long planning, more detail asked for, medical/legal/money advice); `tool_schemas(house) -> list[dict]` (`control_home` from `house.tool()` when ready, `get_calendar(start: 'today'|'tomorrow'|weekday|ISO date, days: 1..14)`, `look(question)`, `ask_big_brain(question)`); `run_home(house, text, args, follow_up) -> str` (blocked utterance → `PHRASES['home_blocked']`, not ready → `home_loading`, else `house.act(args, woken=not follow_up)`, `HouseError` → `home_down`); `calendar_context(service, settings, start, days, today) -> str` returning event lines (≤ 12 KB, so the request stays under the proxy's 64 KB) for the fast model to answer from; `register_fast_tools(llm, house, calendar, settings, follow_up: Callable[[], bool])` registering `control_home` (→ `run_home`, result read verbatim) and `get_calendar` (→ `calendar_context`, result given to the model to answer from). Calendar questions caught by today's keywords go to the LLM too, which calls `get_calendar`.

- [ ] **Step 1: Failing tests:**
  - `test_system_prompt_local_first`: `'not sure' not in SYSTEM`; `ask_big_brain` description mentions "current" and "web".
  - `test_run_home_blocks_garage`: text "open the garage" → blocked phrase, `house.act` never called.
  - `test_run_home_follow_up_thermostat`: follow_up=True passes `woken=False` (and the existing house rule answers 'Say "Hey Hollie" first for that.').
  - `test_calendar_context_range`: "saturday", days=1 → only that day's lines; 14 days of 100 events → ≤ 12 KB.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS. Commit.

### Task 8: Slow tools: bridge line, agy, camera, failures

**Files:**
- Create: `software/hollie_pipecat/slow.py`
- Test: `software/tests/hp_tests/test_slow.py`

**Interfaces:**
- Consumes: `hollie_assistant.brain.Brain.ask(question, frame, conversation, cancel)`, `UsageGate.allows()`, `devices.grab_frame(settings, dest)`, `CameraError`; Pipecat `FunctionCallParams`, `llm.register_function(name, handler, cancel_on_interruption=True)`.
- Produces: `register_slow_tools(llm, brain, usage, settings, follow_up: Callable[[], bool], say: Callable[[str], Awaitable])`; handlers say the pre-rendered bridge ("Let me think about that." / "让我想一想。"; look: "Let me take a look." / "我看一下。") immediately, then run agy in a thread (with the last exchanges as the "Earlier in this conversation" note, as `Hollie._with_history` does today) and return its spoken text as the result to be read verbatim; `look` on a follow-up returns "Say \"Hey Hollie\" first for that."; usage gate closed → `PHRASES` cloud-unavailable phrase; agy error → `PHRASES['brain_error']` (existing phrases). A fast-LLM failure or timeout (Studio down) routes the question to `ask_big_brain` with the bridge (reason `timeout`).

- [ ] **Step 1: Failing tests (fakes for brain/usage/camera):** bridge said before agy returns; agy text returned; usage closed → phrase, agy not called; camera error → camera phrase; follow-up look → wake phrase, no photo taken; Studio timeout → agy called and reason `timeout` recorded (Review Focus 4).
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS. Commit.

### Task 9: Conversation guards: history window, claim guard, keyword fast paths

**Files:**
- Create: `software/hollie_pipecat/guards.py`
- Test: `software/tests/hp_tests/test_guards.py`

**Interfaces:**
- Consumes: `hollie_assistant.router.route(text)`, `Timer.handle(text)`, `PHRASES`, `service.CLAIM`; Pipecat `LLMContext`.
- Produces: `trim_history(messages, now, last_at, keep=3, gap_s=30) -> list` (keeps the system message plus the last 3 user/assistant exchanges with their tool messages; drops all history after a 30 s gap); `ClaimGuard(FrameProcessor)` replacing a reply matching `CLAIM` with `PHRASES['home_unclear']` unless `control_home` ran this turn; `FastPaths(FrameProcessor)` answering `stop` (cancel and say nothing), `timer`, `status` from `router.route` without the LLM, before the LLM aggregator.

- [ ] **Step 1: Failing tests:** history of 5 exchanges → last 3 kept; gap 31 s → only system kept; tool-call messages stay paired; "Turned on the office lights." without a control_home call → replaced; with it → kept; "set a timer for 5 minutes" → timer reply, LLM not reached.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS. Commit.

### Task 10: Voice: English and Mandarin

**Files:**
- Create: `software/hollie_pipecat/voice.py`
- Test: `software/tests/hp_tests/test_voice.py`

**Interfaces:**
- Produces: `lang_of(sentence) -> 'zh'|'en'` (zh when ≥ 30% of letters are CJK); `BilingualTTS(TTSService)` wrapping two `KokoroTTSService` instances (`voice_en`, `voice_zh` from settings; Kokoro's Mandarin voices if `kokoro_onnx` speaks them on the M1, else `PiperTTSService` with a zh voice, ledgered) and routing each sentence by `lang_of`; `prerender(tts, lines) -> dict[str, bytes]` used at start for bridge lines, "Yes?", chime-adjacent phrases.

- [ ] **Step 1: Failing tests:** `lang_of("好的，我来看一下")=='zh'`; `lang_of("OK, the Office Main Lights are on.")=='en'`; mixed reply "好的。The lights are on." → two sentences to two voices in order (Review Focus 5); `prerender` returns non-empty PCM for each line (fake TTS).
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS; on the M1 synthesize one zh and one en sentence and save WAVs for the owner to hear. Commit.

### Task 11: Turn log and test modes

**Files:**
- Create: `software/hollie_pipecat/turnlog.py`
- Test: `software/tests/hp_tests/test_turnlog.py`

**Interfaces:**
- Consumes: `hollie_assistant.hearing.HearingLog(directory, keep)`; `settings.debug_hearing`, `state/record-only`.
- Produces: `TurnLog(path, words: Callable[[], bool])` with `turn(route, tool, reason, follow_up, timings: dict, text=None, answer=None)`; `reason in {'answered','tool:<name>','handoff','timeout','gate_silent','gate_ask','fast_path'}`; text/answer written only when `words()` is true; `RecordOnly(FrameProcessor)`: when `state/record-only` exists, every turn's audio and transcript go to the hearing log and no reply is produced.

- [ ] **Step 1: Failing tests:** normal mode line has no `text`/`answer` keys; debug mode has them; `gate_silent` turns are logged in both modes (words only in debug); record-only produces no reply frames and keeps the audio file.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS. Commit.

### Task 12: Assemble, run on the M1, keep alive

**Files:**
- Create: `software/hollie_pipecat/bot.py`, `software/deploy/com.hollie.pipecat.plist`, `software/deploy/deploy_pipecat.sh`
- Test: `software/tests/hp_tests/test_bot.py`

**Interfaces:**
- Consumes: everything above; `LocalAudioTransport(LocalAudioTransportParams(audio_in_filter=EchoCanceller, ...))`; `OpenAILLMService(base_url=<Studio proxy>/v1, api_key=<fast_brain_token>, model=<Studio model id>)`.
- Produces: `build_pipeline(settings, deps) -> Pipeline` in the order of the spec diagram; `main()`; a keep-warm ping to the Studio every 4 minutes (the `warm()` request from today's service) so its prompt cache stays hot; a watchdog that exits non-zero when no input audio arrives for 5 s or the default output device id changes (launchd `KeepAlive` restarts it; reuse `audio_out.default_output_id`).

- [ ] **Step 1: Failing tests:** `test_pipeline_order` (processor classes in the spec's order with fakes); `test_watchdog_exits_on_stall` (fake clock, no frames 5.1 s → exit code 75); `test_watchdog_exits_on_device_change`; `test_keep_warm_pings` (fake clock, 9 min → 2 pings).
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS.
- [ ] **Step 5:** Measure the speaker→mic delay on the M1 (play a click, record) and set `EchoCanceller.delay_ms`; ledger it.
- [ ] **Step 6:** `deploy_pipecat.sh` installs the plist **unloaded** (`com.hollie.voice` keeps running). Run the new bot by hand for a 60-minute soak with the old service stopped only for that hour (owner told before): no crash, RSS ≤ 3 GB, "Hey Hollie" → answer works. Restart `com.hollie.voice` after. If the M1 asks for Microphone/Camera permission for the new python, that is an owner action. Commit.

### Task 13: Evals and the owner's recording sessions

**Files:**
- Create: `software/tools/replay_eval.py`, `software/tools/label_clips.py`
- Modify: `software/tools/brain_eval.py`, `software/tools/brain_eval_cases.jsonl` (generic cases only; household-specific ones in `software/tools/local/`)
- Test: `software/tests/hp_tests/test_replay_eval.py`

**Interfaces:**
- Consumes: Tasks 2–6 processors run offline on WAV files (mic WAV plus optional speaker-reference WAV).
- Produces: `replay_eval.py <session-dir>` reporting per clip: where the turn ended vs the labelled end, transcript, gate verdict vs label, interrupt heard vs label; totals against the switch targets. `label_clips.py <session-dir>` writes `labels.jsonl` pre-filled from transcripts (`for_hollie`, `question_end_s`, `interrupt_at_s`) for the owner to confirm. Record-only sessions save the mic audio and the speaker reference side by side.

- [ ] **Step 1: Failing tests:** a synthetic session (speech 0–4 s, 1.2 s pause, speech 5.2–9 s, labelled end 9 s) → reported end within 0.5 s of 9 s; a clip labelled `for_hollie: false` judged `answer` counts as a miss.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run: PASS. Commit.
- [ ] **Step 5:** Decision eval: add generic cases (thanks, fragments, needs-current-info, calendar ranges "this weekend"/"next Tuesday", 5 Mandarin and 3 mixed questions, "tell Claude …" → `answer` saying she can't yet) and point `brain_eval.py --pipecat` at Task 7's `SYSTEM`/`tool_schemas`. Run against the live Studio. Target: ≥ 52/53 on the old cases; "should stay local" cases never `ask_big_brain`.
- [ ] **Step 6 (owner):** 2–3 record-only sessions (about 10 minutes each, scripted list provided): long questions with pauses, "Hey Hollie" + "stop" while she talks, TV on during follow-ups, Mandarin and mixed questions by whoever speaks it. Pre-label, owner confirms labels.
- [ ] **Step 7:** Tune Task 4/6 thresholds on the labelled set; run `replay_eval`. Targets: no cut-off question; ≥ 50% of background-speech follow-ups silent; 0 owner questions silenced; 100% of in-speech "Hey Hollie"/"stop" heard. Ledger the numbers. Commit.

### Task 14: Switch-over (owner's go)

**Files:**
- Modify: `software/deploy/deploy_pipecat.sh` (add `--switch` and `--rollback`)

- [ ] **Step 1:** `--switch` boots out `com.hollie.voice` and bootstraps `com.hollie.pipecat`; `--rollback` does the reverse. Dry-run both with `bash -n` and on the M1 with the owner watching.
- [ ] **Step 2:** Only after Task 13 targets pass and the owner says go: switch, then the owner's live checks (office light, calendar this week, vacuum a room, a 15-second question, "Hey Hollie" while she talks, TV on during a follow-up, one Mandarin question). The old service stays installed until the owner says to remove it. Commit.

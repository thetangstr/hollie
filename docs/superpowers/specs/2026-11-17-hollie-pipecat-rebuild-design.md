# Hollie on Pipecat: listening, turn-taking and routing rebuilt on an open-source voice framework

Owner chose option B on 2026-11-17 ("B"): rebuild Hollie's conversation loop on Pipecat rather than patch the current
loop. Full design (a project).

## Why

The owner reports gaps: long questions fail, hard questions and routing are not clever, and a question asking Hollie to
pass a message to the Claude Code session "just got really confused". The logs (193 turns, 2026-11-15 to 2026-11-17) show
the causes are mostly in listening, not in the models:

- **Speech is cut.** A turn ends after 0.7 s of silence or at a hard 8 s cap (`listen.py`). 8 captures hit the cap
  ("If we were to subscribe to the Alibaba Token Clan, if that will also include..."). The owner's Claude question was
  captured as 2.6 s, "Whales.".
- **No way to interrupt.** A "Hey Hollie" while she speaks is ignored (log 10:22:56 "wake ignored").
- **Everything heard is answered.** Background speech in the 15 s follow-up window got replies ("I'm sorry, I'm sorry",
  "Bye-bye", "Mom?").
- **Easy questions go to the slow cloud brain.** 81 of ~150 general turns went to Gemini (median 13 s, worst 47 s),
  including "Thank you." and "Whales.". The fast model's prompt says to hand off "anything you are not sure about", an
  empty reply counts as a hand-off, and the 2.5 s budget is close to the measured warm times (up to 3.4 s). The log
  doesn't record which of these happened.

The owner asked that we research and reuse existing work rather than invent. Research (2026-11-17) found every missing
piece already exists in open source; Pipecat (BSD-2, pipecat-ai on PyPI, Python ≥3.11, extras for local audio, Smart
Turn, MLX Whisper, Kokoro, Piper, OpenAI-compatible LLMs, MCP) assembles most of them.

## Goals

1. **She hears the whole question.** No fixed 8 s cap; a thinking pause doesn't end the turn. End of turn is decided by
   Pipecat's Smart Turn v3 model (local ONNX, audio-based, 23 languages) on short VAD silences, with a silence fallback.
2. **She can be interrupted.** "Hey Hollie" or "stop" while she speaks stops her and (for the wake word) starts a new
   turn. Her own voice is removed from the mic by echo cancellation so she doesn't interrupt herself.
3. **She answers only what was said to her.** In the follow-up window (no wake word), speech must pass a "said to
   Hollie and a complete request" check before she answers; otherwise she stays silent and keeps listening until the
   window ends.
4. **Local first, cloud for a reason.** The fast Studio model answers by default. The cloud brain (Gemini via agy) is
   used only when the request needs current information, web search, a photo, or is genuinely long reasoning. Every
   turn logs why it went where it went.
5. **Faster first sound.** Fast-model answers stream sentence by sentence into the voice; cloud hand-offs start with
   a short pre-recorded bridge line immediately.
6. **Nothing that works today is lost** (see "Must keep").
7. **Measured before switching.** The new service runs beside the old one and replaces it only after it beats the old
   one on the replay and decision evals below.

## Must keep (behaviour that exists and is tested today)

- Wake word "Hey Hollie" via openWakeWord (custom room model, threshold 0.7) and the wake chime.
- The 15 s follow-up window after an answer finishes (owner's rule), then the wake word is required again. Follow-up
  history (last 3 exchanges, cleared after 30 s) goes to both brains.
- House control through `house.py` (checked actions, the allowed kinds only, vacuum rooms, status), the blocked list
  (garage, alarms, locks, doors, cameras, security, oven) checked on the utterance and on device names, no thermostat or
  vacuum start from follow-up speech, the claim guard (no "Turned on…" unless control_home ran).
- Calendar (read-only, all calendars the household account can see), camera `look` (never on follow-up speech), one
  kitchen timer, "stop", status phrase, the Pro-allowance usage gate on agy, record-only mode, the hearing log and
  turns.jsonl (local only), mic stall watchdog and speaker-reconnect behaviour (or Pipecat's equivalent, proven).
- Self-knowledge (`persona.py`) sent to both brains, kept true.
- Subscription-only cloud: no paid API keys, no credits. Secrets stay where they are (M1 `secrets/`, config.json 0600).

## Non-goals

Fine-tuning; household memory; robot motion and the nod; speaker identification; new house abilities; the indicator
light; replacing the Studio model or the wake model.

## Anti-goals (failure even if it works)

- Answering background speech more often than today, or a slower first sound for questions the fast model handles.
- Any path where the cloud brain, a follow-up, or an overheard phrase can control the garage, alarms, locks, cameras or
  oven, or change the thermostat or start the vacuum.
- A framework upgrade silently changing behaviour: Pipecat is pinned, and upgrades re-run the evals.
- Losing the old service before the new one has been proven on the owner's real recordings.

## Constraints

- Runs on the robot's M1 Mac mini (8 GB RAM, macOS, Python 3.14 venv, launchd user agent after GUI login), where the
  Logitech C925e mic, the headphone-jack speaker and the head camera are. The fast model stays on the Studio
  (mlx_lm.server Qwen3.5-9B behind the token proxy at 192.168.86.46:18080).
- macOS TCC: the launchd Python already holds Microphone and Camera grants; a new binary path may need them again
  (owner action).
- Pin Pipecat to the newest release at least two weeks old at build time (1.15.0 on 2026-11-17); pin its model files.
- Real household device/room names and kids' names never go into committed files (eval data stays in the gitignored
  `software/tools/local/`).

## Approaches considered

- **A. Add the parts (Smart Turn, echo cancellation, a router) to the current loop.** Cheapest; keeps the 334 tests.
  Not chosen: the owner prefers a maintained framework for turn-taking and interruption over growing our own loop.
- **B. Rebuild the conversation loop on Pipecat (chosen).** Pipecat supplies the pipeline, VAD, Smart Turn, turn
  start/stop/mute strategies, interruptions, streaming LLM→TTS, async (long-running) function calls, MLX Whisper,
  Kokoro (the same `kokoro_onnx` engine Hollie uses) and Piper. Hollie's domain modules (house, ha, calendar, timer,
  persona, camera, usage, agy brain) are reused as Pipecat function tools rather than rewritten.
- **C. Let Home Assistant's Assist run the voice side.** Rejected: its LLM agents need paid model access, and routing
  and Hollie's safety rules would leave our control.

## Design

### Pipeline (one process on the M1)

```
mic ─► echo cancel ─► VAD (Silero) ─► wake gate ─► STT ─► turn end (Smart Turn) ─► "for me?" gate (follow-ups)
     ─► keyword fast paths (stop, timer, status) ─► fast LLM with tools ─► sentence TTS ─► speaker
                                                     │ tools: control_home, get_calendar, look, ask_big_brain
                                                     └─ ask_big_brain / look: bridge line, then agy (async)
```

- **Audio in/out:** Pipecat's local audio transport (PyAudio/PortAudio via Homebrew) or a small custom transport over
  the existing ffmpeg/sounddevice code if PortAudio can't hold the C925e reliably. Builder decides after a soak test;
  either way the stall watchdog and output-device reopen behaviour must hold.
- **Echo cancellation:** a Pipecat audio filter using WebRTC's canceller (`pywebrtc-audio`, Apache-2.0, cp314 arm64
  wheel) with the TTS output as the reference. Fallback if it doesn't converge on this speaker/mic pair: macOS
  VoiceProcessingIO through a small native helper.
- **Wake:** openWakeWord stays (the Wyoming service already running, or in-process); a custom processor turns a
  detection into a user-turn start (Pipecat's external turn-start strategy) and plays the chime. Pipecat's text wake
  phrase strategy is not used (it needs STT on all audio).
- **Turn end:** VAD stop ~0.2–0.3 s triggers Smart Turn v3 (`LocalSmartTurnAnalyzerV3`); "incomplete" keeps
  listening; silence fallback ~3 s; a safety cap ~30 s. Exact numbers are tuned on the replay eval.
- **Interruptions:** while Hollie speaks, only the wake word or "stop" interrupts (TV and family chatter must not).
  Plain speech during her speech is not a turn (Pipecat user-mute / min-words strategies).
- **STT:** multilingual (English, Mandarin, and the two mixed; owner, 2026-11-17), replacing English-only small.en.
  Options: a multilingual whisper.cpp model behind the existing Wyoming service, or Pipecat's MLX Whisper. Builder
  decides on the replay eval: accuracy on English and Mandarin clips, latency, and memory on the 8 GB M1.

### Mandarin (owner, 2026-11-17: in this build)

- Speech in English, Mandarin or both is understood; Hollie answers in the language used (both prompts already say so).
- "Stop" also works as 停 / 停下 / 别说了 / 算了, while she speaks and as a turn.
- A Chinese voice for Chinese replies (Kokoro's Mandarin voices if the `kokoro_onnx` engine handles them on the M1;
  otherwise another local voice), and Chinese bridge lines.
- Smart Turn v3 covers Mandarin; its end-of-turn behaviour on Mandarin is checked in the replay eval.
- The evals include Mandarin and mixed cases, recorded by the household members who speak it.
- The wake word stays "Hey Hollie".

### "Said to me?" gate (follow-up window only)

Speech heard without the wake word is answered only if all hold:
1. STT confidence is ordinary (whisper `no_speech_prob` / `avg_logprob` thresholds, tuned on the logs), and the text is
   not in the STT-noise list.
2. The fast model, given the previous exchange, judges it addressed to Hollie and a complete request (one short
   classification call, or a field on the main decision). Otherwise she stays silent and the window keeps running.

A wake-word turn skips the gate: being called by name means it's for her. If the turn is a fragment ("Um…"), she asks
once ("Yes?") instead of answering it.

### Routing

- **Order:** keyword fast paths (stop, timer, status) → fast LLM with tools. The fast LLM answers by default.
- **Prompt changes:** remove "anything you are not sure about"; `ask_big_brain` gets a "when" description: current or
  changing facts (news, prices, products, plans, schedules outside the calendar), web search, long planning, or the
  person asked for more detail. An empty or broken reply is retried once locally, not sent to the cloud.
- **Timeout:** a fast-model timeout plays the bridge line and goes to agy, as today, but is logged as `timeout`, not
  `handoff`; keep-warm pings keep the Studio prompt cache hot.
- **Calendar is answered locally (owner, 2026-11-17).** `get_calendar` loads the events for the range asked (up to
  14 days, all household calendars) and the fast model answers from them, so events stay inside the house and the
  answer takes about as long as any fast answer. The request must fit the Studio proxy's limits; Gemini is used only
  if the fast model hands off. Today's keyword calendar route goes to this path too.
- **Every turn logs** route, tool, reason (`answered`, `tool:<name>`, `handoff`, `timeout`, `gate_silent`), and
  timings. **Logging (owner, 2026-11-17):** in normal use only these fields, with no words and no audio. Transcripts and
  audio, including speech the gate ignored, are kept only in test sessions the owner starts (today's `debug_hearing`
  and record-only modes), on the M1 only.
- **Later, if logs justify it:** a semantic-router (MIT, local embeddings) layer trained on labelled turns, calibrated to
  a target cloud share. Not in the first build.

### Slow answers

`ask_big_brain` and `look` are async function calls: Hollie says a pre-rendered bridge line at once ("Let me think
about that." / "Let me take a look."), agy runs, and the answer is spoken when it returns. The wake word or "stop"
cancels it. The usage gate and conversation id behaviour carry over from `brain.py`.

### Evals (gate for switching)

1. **Replay eval.** The old recordings were cut by the old loop and never include Hollie's own voice, so they can't
   test where a turn should end, echo cancellation or interrupting. Builder's call:
   - Today's 202 recordings are frozen (copied 2026-11-17 to M1 `state/heard-frozen-2026-11-17/`). They're used only
     for STT accuracy and the follow-up gate on text.
   - The switch gate is a **new labelled set**, recorded in a few owner sessions with the record-only mode: long
     questions with pauses, a cut-off-prone question, "Hey Hollie" and "stop" while she talks, TV and family talk during
     follow-ups. Full audio is kept, with the speaker output saved alongside as the echo reference. I pre-label each
     clip from its transcript (for Hollie / not, where the question ends) and the owner confirms the labels.
   - Targets on that set: no cut-off question; at least half of the background-speech follow-ups stay silent; no owner
     question wrongly silenced; every "Hey Hollie" or "stop" said during her speech is heard.
2. **Decision eval:** `brain_eval.py` (53 cases plus new ones: thanks, fragments, needs-current-info, Claude message)
   against the live Studio model. Target: ≥ today's 52/53 and cloud share for the "should stay local" cases near zero.
3. **Live check:** the owner's real tries (office light, calendar this week, vacuum a room, a 15-second question,
   "Hey Hollie" while she talks, TV on during a follow-up).

### Rollout

New package `software/hollie_pipecat/` with its own venv and launchd job, installed beside `com.hollie.voice`. Only one
runs at a time (they share the mic). Switch by swapping the launchd job; the old service stays installed for rollback
until the owner says to remove it.

## Left to the builder

Exact turn and gate thresholds (from the replay eval); transport choice (PortAudio vs existing ffmpeg/sounddevice);
in-process vs Wyoming for wake and STT; how the bridge lines are pre-rendered; module layout inside `hollie_pipecat`;
which existing tests port as-is (domain modules) and which are rewritten for the pipeline.

## Later (separate designs)

- **Message to Claude Code ("tell Claude …").** A small channel server on the Studio pushes the transcript into the
  owner's open Claude Code session and speaks back the reply (Claude Code channels, research preview: needs
  `--dangerously-load-development-channels`, token-checked, LAN/tailnet only, notes only, no permission relay).
- Semantic router; nod on wake; indicator light; household memory.

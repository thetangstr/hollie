# Hollie voice service — design

Status: **draft for owner review, 2026-11-15; builder check done, owner answered its questions.** Supersedes the app-first design (`2026-11-15-hollie-subscription-assistant-design.md`) and its Task 5 foreground-listener amendment. Nothing here is deployed.

## Intent

Anyone in the house says “Hi Hollie” near the cart and gets a spoken answer: a general question, what's on the shared family calendar, or what Hollie can see through her camera. It has to work like an appliance: always listening for the wake phrase, recovering from crashes, USB unplugging and network loss, and running with no agent session, chat window or screen interaction. It uses the owner's existing Google AI Pro allowance with no separately billed model API.

Why now: the arms aren't trained yet, but conversation, calendar and sight make Hollie useful during assembly. The earlier prototype (local speech recognition scanning for the phrase, then this agent clicking the Gemini app) proved the pieces but was not robust; the owner asked for a durable architecture.

## Goals

1. Continuous, local wake detection; nothing leaves the house before the wake phrase.
2. Explicit first routing: stop/cancel and status locally, calendar through a deterministic read-only handler, camera and general questions through the subscription answer engine.
3. Persistent service with automatic restart and visible, audible failure states.
4. Same answers no matter who asks; calendar is open to anyone in the house (owner decision 2026-11-15).

## Non-goals

- Robot motion, head movement, arm training, navigation.
- Home Assistant household control (lights, locks). The router reserves a slot for it; it's a later phase.
- Email, contacts, other personal Google data, calendar writes.
- Voice identification, continuous video streaming, barge-in while Hollie is speaking.

## Anti-goals (fails even if it technically works)

- Any paid model call or credit overage, ever. Quota exhaustion must produce a spoken “I've hit my limit” and no paid fallback.
- A cloud request triggered by speech without the wake phrase.
- Saying “nothing on the calendar” when the calendar read failed.
- Depending on an open chat, an agent session, Screen Sharing or UI clicking.
- The answer engine able to write files, run commands or browse.

## Constraints

- Hardware: M1 Mac mini 8 GB on the cart, macOS 26.5.2; Logitech C925e (camera + microphone, no echo cancellation); owner-added external speaker. Mac mini has no microphone.
- Existing M1 services, all launchd with restart: openWakeWord `:10400` (stock models incl. `hey_jarvis`), faster-whisper `tiny.en` `:10300`, Piper `:10200`, Ollama `:11434`, plus Hermes gateways. Preserve all of them; don't change their configs except adding a custom wake model directory.
- macOS privacy: camera and microphone return nothing (mic) or hang (camera) from SSH. The service must run inside the logged-in GUI session as a LaunchAgent, and the owner grants camera/microphone permission to it once on the M1 desktop.
- Answer engine: Antigravity CLI `agy` 1.5.9 at `/Users/shisan/.local/bin/agy`, signed in with the owner's Pro account (Keychain). Gemini CLI consumer login was retired 2026-06-18; Home Assistant's Gemini integration requires an API key — both excluded.
- Never request or log passwords, OAuth codes or tokens.
- **Owner decisions 2026-11-15:** (1) The M1 logs in automatically after reboot, so Hollie recovers from power cuts unattended. This needs FileVault off and automatic login on for `shisan`; the owner makes that change on the M1 (admin password) and accepts that the disk is readable by anyone holding the M1. (2) Hollie keeps a reserve of the owner's allowance (below). (3) The Pro account has no purchased AI credits or credit payment method, so a paid call can't occur; `useG1Credits:false` per call is a second safeguard.

## Spike evidence (2026-11-15, `docs/hardware-checks/antigravity-cli-2026-11-15/spike.md`)

Text answer 5.6 s wall with `gemini-3.8-flash-low` (≈3 s is process start); synthetic image read correctly 2/2 (~8.5 s); real C925e frame described correctly (2.3 s capture + 8.9 s answer); usage limits visible via `agy -p /usage`; deny rules blocked writes and commands. Not yet tested: calendar path, follow-ups, quota-exhausted behaviour, long-run reliability.

## Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| **A. Antigravity CLI headless on Pro** | Programmable, persistent, subscription-only; coding-agent quotas and ~3 s start overhead; image input works via a narrow `read_file` rule | **Chosen** by owner after spike passed |
| B. Local script driving the Gemini Mac app | Keeps app memory and Calendar connector; breaks on app updates, slow, UI-dependent | Rejected: not robust |
| C. Local models (Ollama on M1/Studio) | Free, no quota; noticeably weaker answers | Kept only as a possible future fallback; not in this build |

For orchestration, a Home Assistant Assist pipeline was considered. Its satellite software is Linux-only (wyoming-satellite archived Jan 2026; Linux Voice Assistant is Linux/PipeWire), and HA's macOS route is a VM with fragile USB passthrough. Decision: a small native controller on the M1 speaks Wyoming directly to the existing local services; HA joins later as a router target over its REST conversation API.

## Architecture

```
C925e mic ─▶ hollie-voice (LaunchAgent, GUI session)
              ├─ stream 16 kHz PCM ─▶ openWakeWord :10400  (continuous)
              │       on detection: chime, capture utterance (VAD end, ≤8 s)
              ├─ Whisper :10300 ─▶ text
              ├─ Router (deterministic, in order)
              │     1. stop / cancel / never mind      → local
              │     2. status / "are you there"        → local
              │     3. calendar intents                → Calendar handler (read-only API)
              │     4. vision intents ("what do you see", "what am I holding") → capture frame → agy
              │     5. everything else                 → agy (text)
              ├─ Piper :10200 ─▶ speaker   (mic ignored while speaking)
              └─ state file + log  (idle / listening / thinking / speaking / error)
```

### Components

- **Wake.** Wyoming client streams mic audio to openWakeWord. Phase 1 uses stock `hey_jarvis` to prove the pipeline; Phase 2 adds a custom “hey hollie” model via the service's custom model directory. *My call: target phrase “Hey Hollie”, not “Hi Hollie” — two-syllable openers false-trigger less and match the existing project plan. Owner can override.* A short chime confirms detection. Refractory period after a detection to prevent duplicates.
- **Capture.** After the chime, record until ~1 s of silence or 8 s max. Mic audio is discarded (not sent to wake detection) while Hollie is speaking, plus a short tail, because the webcam mic has no echo cancellation.
- **Speech-to-text.** Existing Whisper service; upgrade the model from `tiny.en` to `base.en` if accuracy is poor (builder measures).
- **Router.** Ordered keyword/regex rules, unit-tested against a fixed phrase list. Ambiguous calendar-vs-general goes to calendar only on explicit words (calendar, schedule, today/tomorrow + plans/events). Every route decision is logged (route name only, not audio).
- **Calendar handler.** Reuses the existing `calendar.py`/`oauth.py`: exact read-only scopes, explicitly selected “Family” calendar, local timezone, pagination, private events masked. Answers are composed from a fixed template (count, times, all-day items), no model involved. A failed read says “I couldn't reach the calendar,” never “nothing scheduled.” Supports today and tomorrow. Needs a one-time Google OAuth client (Calendar API is free; no billing account) and owner consent on the M1.
- **Answer engine adapter.** One `agy -p` subprocess per turn, run in a dedicated empty work directory, with per-call `--settings` (`useG1Credits:false`, `toolPermission:request-review`, allow `read_file(<frames dir>/)`, deny `write_file(*)`, `command(*)`, `unsandboxed(*)`, `read_url(*)`, `execute_url(*)`, `download_url(*)`, `mcp(*)`), `--model gemini-3.8-flash-low`, `--output-format json`, `--print-timeout 30s`. A short system preamble asks for one or two spoken sentences, no markdown. Treat as failure: non-`SUCCESS` status, empty response (denied tool returns `SUCCESS` with empty text), timeout, quota/auth errors. Strip markdown/links before speaking.
- **Camera.** On vision intent, grab one 1280×720 frame from the C925e by device name (indices change), write to the frames dir, pass to agy, delete after the turn. No frames retained.
- **Follow-ups.** *My call:* within 30 s of an answer, a new “Hey Hollie” turn continues the same agy conversation (`--conversation <id>`); otherwise new conversation. No transcript stored beyond that id.
- **Stop.** “Hey Hollie, stop” kills any in-flight agy subprocess and playback. Late results are discarded (existing cancellation pattern in `voice.py`). *My call:* guaranteed while Hollie is thinking. While she is speaking, wake detection stays on but transcription is off; if the wake model fires over her own voice, playback stops (best effort, measured, not an acceptance gate). Answers are kept to one or two sentences, so speech lasts a few seconds. A `hollie stop` command on the M1 also works. Reliable voice interruption mid-speech needs an echo-cancelling mic array and is out of scope.
- **Privacy of agy history.** *My call:* agy keeps its own conversation history on the M1. After each follow-up window closes, Hollie deletes that conversation's agy history files, after the builder confirms deletion doesn't break agy. Frames are deleted after each turn, including follow-ups.
- **Listening indicator.** *My call:* a distinct chime on wake and a second tone when capture ends, in Phase 1. A visible light is a later hardware addition; the older project-plan wording calling for a visible indicator is satisfied by sound until then.

### Failure handling and recovery

| Failure | Behaviour |
|---|---|
| Service crash | launchd `KeepAlive` restarts; no replay of the interrupted turn |
| Mic/camera unplugged | Spoken/logged “my microphone is disconnected”; poll for device by name and resume |
| Local service down (wake/Whisper/Piper) | Retry with backoff; if Piper down, chime pattern + log |
| Network down / agy timeout | “I can't reach my brain right now” within 30 s |
| Quota exhausted | “I've used up my thinking allowance; it resets later.” Never enables credits |
| Reserve reached | When the cached `agy -p /usage` reading shows ≤ 20 % left on either the Gemini 5-hour or weekly limit, Hollie declines general and camera questions (“I'm saving the rest of today's allowance; ask me again later”) until it recovers. Calendar, status and stop keep working. *My call:* usage is refreshed every 10 minutes and after each agy turn, not before every call (each check costs ~3 s). |
| Reboot / power cut | Automatic login starts the LaunchAgent; Keychain unlocks with the login, so agy stays signed in. Verified in Phase 5 |
| agy auth expired | “I need to be signed in again,” plus a flag in the status file for the owner |
| Calendar read fails | “I couldn't reach the calendar” |

### Owner-visible status

A status file (`~/hollie-assistant/state/status.json`: state, last turn route, last error, agy quota summary refreshed hourly via `agy -p /usage`) and a log with no audio or transcripts beyond route names and error codes. *My call:* no new UI in this build.

## Delivery phases and acceptance (live evidence required for each)

*My call on testing:* the builder may run regression checks by playing recorded phrases through a separate speaker near the cart; each phase's acceptance also needs one owner-attended session (grouped to keep them few). Phase 4 needs household speakers. The quota-exhausted path is tested with a simulated agy error, not by deliberately using up the allowance; it is labelled “not verified live” until it happens naturally.

1. **Pipeline on stock wake word.** LaunchAgent runs; “Hey Jarvis, what's the capital of Australia?” answered aloud; 5 consecutive general questions; stop works while thinking; service survives `kill -9` and resumes.
2. **Calendar.** Owner creates the OAuth client and consents; spoken today/tomorrow summaries match the visible Family calendar, including all-day items; disconnected-network test says the calendar is unreachable.
3. **Vision.** Two changed scenes described correctly through the wake path.
4. **Custom “Hey Hollie” model.** Trained from synthetic speech plus household recordings (owner/family say it a few times). Acceptance: ≥ 9/10 wakes at ~2 m across household speakers; zero wakes during a 30-minute TV/conversation sample. (The project-plan target of ≥ 95 % at 3 m with motors running and < 1 false wake/day remains the long-term bar; it likely needs a mic array.)
5. **Recovery soak.** USB unplug/replug, network drop, M1 reboot with automatic login (Hollie answers afterwards with nobody touching the M1), 24-hour unattended run with status file showing no stuck state, reserve threshold triggered by a simulated usage reading.

## Left to the builder

Language/runtime (Python stdlib preferred, matching existing code), exact router phrase lists, VAD thresholds, chime sound, log rotation, Whisper model size choice after measurement, how to train the custom wake model (local trainer vs Colab), plist details.

## Reuse and retire

Reuse: `audio.py` (Wyoming client), `calendar.py`, `oauth.py`, `config.py` `private_write`, cancellation pattern from `voice.py`, device lookup from `foreground.py`. Retire (do not deploy): `model_proxy.py`, `budget.py` (replaced by the usage reserve), `bootstrap.py`, `agent.py` (Hermes API client), `context.py` (Hermes family memory export), the foreground listener CLI.

## Risks

- Antigravity is a coding product; Pro quotas are unpublished and could tighten. Monitor via the status file; Approach C is the fallback.
- agy self-updates in the background; a behaviour change could break parsing. Pin checks: the adapter validates the JSON envelope and fails loudly.
- 8.7k input tokens of agent preamble per call consumes quota faster than a plain chat would.
- Webcam mic far-field accuracy is unknown; a ReSpeaker-class array may be needed for Phase 4's long-term bar.

## Amendment 2026-11-16 — listening quality (owner-approved)

Live testing showed wrong answers (the question was misheard) and a second, unasked answer (Hollie likely heard herself). The owner approved these changes:

1. **Hearing log (test mode).** A config switch, off by default, saves each post-wake recording (WAV) with its transcript and route on the M1 only (`state/heard/`, mode 600, newest 200 kept). It's used to diagnose problems and to build the speech-to-text test set. This overrides "no audio or transcripts written to disk" **only while the switch is on**. Wake detections are always logged as a line with no content.
2. **Ignore her own voice.** Wake detections are ignored while Hollie speaks and for 1.5 s after. This drops the "stop while speaking" barge-in, which was best effort, until echo cancellation exists. Stop while thinking is still guaranteed.
3. **Silero VAD for end-of-speech.** It replaces the fixed loudness threshold. It needs `onnxruntime` and `numpy`, so the service moves to its own venv on the M1. This overrides "stdlib only" for this service. If the VAD can't load, the service falls back to the loudness threshold and logs that.
4. **Speech-to-text upgrade** after a side-by-side test on recorded samples: lowest word error, with p90 latency ≤ 1.0 s for a 3 s clip on the M1.
5. **"Hey Hollie"** replaces "Hey Jarvis" as soon as the custom model passes (Phase 4 moved up).
6. **Microphone hardware** is the owner's decision, after 1–5 have been measured.

A separate design will cover the layered brain (reflex → small on-device model → Antigravity): `2026-11-16-hollie-brain-layers-design.md`, pending owner approval.

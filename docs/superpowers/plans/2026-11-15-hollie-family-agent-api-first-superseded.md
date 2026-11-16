# Hollie Family Agent Integration Plan

> **Current owner direction — subscription only (2026-11-15):** Use the existing Google AI Pro allowance. Gemini Developer API keys, developer credits and separately billed API calls are excluded. The earlier API-first architecture and setup steps below are superseded and must not be deployed. The owner now asks to evaluate the official Gemini Mac app with the installed C925e for conversation and surroundings questions. Google documents Mac voice dictation, image uploads and window sharing; direct live USB-camera input, spoken-response behavior, Calendar availability and unattended “Hi Hollie” operation still need an actual app/account test. A camera snapshot uploaded to the app is the first visual-Q&A candidate, not proof of continuous video. Subscription-authenticated Antigravity remains a fallback candidate, not the selected implementation while the app is being evaluated. Existing offline Calendar/context/audio code is preparatory; no live assistant release has passed.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. This document is a plan; no deployment or account authorization has occurred.

**Goal:** Say “Hi Hollie, what is on our family calendar today?” to the cart and receive an accurate spoken answer from the selected shared Google Calendar, with persistent conversational context and no arm training.

**Architecture:** Run a dedicated Hollie profile of the existing Hermes installation on the M1, with Gemini Flash as its model. A local voice service uses the existing wake-word, Whisper and Piper services, then talks to Hollie’s authenticated loopback agent API. A read-only Calendar tool and a read-only export of approved family context make this a household agent; robot tools follow a separate release gate.

**Tech Stack:** Existing Python/Hermes 0.17.0, Gemini OpenAI-compatible API, Google Calendar API with OAuth, existing Wyoming services, CoreAudio capture/playback, launchd. Reuse installed libraries where possible; no package or host upgrades are part of this plan.

**Spec:** [Family assistant direction](../../hollie-plan.md#family-assistant-direction-confirmed-2026-11-15), plus the decisions and release criteria below. User confirmed Google AI Pro and Google Calendar. Exact calendar selection and account authorization remain owner inputs.

## Decisions

1. **Use a dedicated Hollie profile.** The active family gateway and its model remain unchanged. Reuse the Hermes engine and approved household facts, with an independent voice transcript and narrowly restricted tools.
2. **Use Gemini Flash API first.** Activate the existing Google AI Pro developer-credit benefit and test `gemini-3.8-flash` through Google’s documented OpenAI-compatible endpoint. Verify actual account/model access before enabling the profile. Antigravity CLI is an alternative backend only if API access or credit activation proves unsuitable; it is not a second agent in the first implementation.
3. **Keep speech local.** Only post-wake text, the approved context and requested tool results go to the model. No continuous microphone/video upload. No camera frame is necessary for calendar questions.
4. **Read the exact shared calendar.** Pin an ID selected from the owner’s calendar list. Never silently substitute `primary` or merge every accessible calendar.
5. **Stage voice delivery.** First prove a typed calendar answer, then push-to-talk speech, then the exact “Hi Hollie” wake phrase. Push-to-talk is a useful intermediate result, not completion of the requested experience.
6. **Preserve context deliberately.** Import approved family facts from the existing family profile through a sanitized read-only exporter. Gemini app chats, Connected Apps authorization and personal memories do not automatically transfer. New conversational turns persist in Hollie’s own session; changes to shared household facts remain proposals for the existing family agent to accept.

## Current state and evidence

Read-only inspection on 2026-11-15; these are installed/running observations, not end-to-end feature passes. Hermes checkout: `c6575df92`, version `0.17.0`, at `/Users/shisan/.hermes/hermes-agent` on `shisans-mac-mini.local`.

| Component | Observed state | Consequence |
|---|---|---|
| Family agent | `ai.hermes.gateway-family` running; profile `/Users/shisan/.hermes/profiles/family`; curated memory exists | Reuse approved context, preserve the running service |
| Agent HTTP API | Root profile listens on 8642; family’s intended 8789 does not listen | Do not send Hollie requests to 8642; reserve a new loopback port after checking availability |
| Model selection | HTTP `model` fields do not choose the upstream provider | Configure Gemini in Hollie’s profile, not in an HTTP request to the existing family gateway |
| Speech services | TCP reachable: Piper 10200, Whisper 10300, openWakeWord 10400 | Reuse services; verify protocol-level health and actual audio separately |
| Whisper/wake | Whisper launch arguments use `tiny.en`; stock wake service | Recognition quality and a “Hi Hollie” detector still need work |
| Audio libraries | Hermes environment has `sounddevice`, `openai`, Google libraries; lacks `wyoming`; local ffmpeg exists | Isolate the new bridge environment; review the small dependency gap before installation |
| Existing Calendar wrapper | Supports `--calendar`; default is `primary`, default maximum 25; list path makes one request | Implement pagination and an explicit calendar allowlist for this feature |
| Existing Google setup | Requests broad Workspace scopes, including write capabilities | Do not reuse that setup to claim a read-only connection; authorize a dedicated narrow token |
| Gemini Mac app | Not installed in `/Applications` during inspection | Optional personal UI; not required for the integration |

Remote source anchors, all relative to the inspected Hermes checkout:

- `gateway/config.py:891–927`, `gateway/platforms/api_server.py:762–770`: structured API platform configuration.
- `gateway/platforms/api_server.py:4443–4467`: API requires a key; `:1469–1507`, `:1622–1664`: sessions and chat endpoints.
- `gateway/platforms/api_server.py:1063–1130`, `gateway/run.py:1727–1795`: provider/model resolution is profile-scoped.
- `tools/memory_tool.py:51–56,133–153`: profile memory location and sanitized system-prompt formatting.
- `hermes_cli/tools_config.py:1510–1615`: plugin/tool resolution; explicit MCP allowlist and final disabled-toolset subtraction.
- Shared skill scripts: `/Users/shisan/.hermes/skills/productivity/google-workspace/scripts/google_api.py:453–505,794–796`; `setup.py:44` and `:267`.

Recheck these anchors before execution if the installed revision changes. Existing skill text contradicts itself about scope flags; source behavior takes precedence.

## Global constraints

- First release is read-only Calendar plus conversation; do not enable calendar writes, email, browsing, shell, robot motion or autonomous background tasks through voice.
- Keep root, family, Bosch and MKThink gateways, their credentials and the LeRobot/RoboCrew environments unchanged.
- Proposed Hollie API: `127.0.0.1:8790`, with a unique locally stored credential. Startup fails if the port is occupied; never fall back to another profile.
- Proposed runtime profile: `/Users/shisan/.hermes/profiles/hollie`; bridge checkout/runtime: `/Users/shisan/hollie-assistant`. These are new small directories within the established robot host, not a migration of existing services.
- Calendar OAuth scopes: `calendar.events.readonly` and `calendar.calendarlist.readonly`. Token is separate from existing Workspace credentials; owner signs in directly. No keys, tokens or event details in the tracker or repository.
- Use a configured IANA timezone, initially `America/Los_Angeles` pending confirmation against the calendar/host. Compute the next local midnight, not “now plus 24 hours.”
- Never represent a read failure as “nothing scheduled.” Never invent event details or infer the current schedule from memory.
- No motors are energized by setup or the calendar acceptance test. Local stop handling must remain independent of cloud/model latency when motion is added later.
- No unreviewed dependency upgrades. Install only explicitly accepted, pinned bridge requirements in its own environment; reuse speech services without altering their environments.

## Architecture and interfaces

```mermaid
flowchart LR
    M[Webcam microphone] --> V[Local capture and wake gate]
    V --> W[Existing Whisper service]
    W --> B[Hollie voice bridge]
    F[Approved family context] --> B
    B --> H[Dedicated Hermes profile on 8790]
    H <--> G[Gemini Flash API]
    H --> C[Read-only Calendar tool]
    C --> K[Selected shared Family calendar]
    H --> R[Reply returned to voice bridge]
    R --> P[Existing Piper service]
    P --> S[Speaker]
```

The bridge receives the agent’s text and invokes Piper; the agent has no arbitrary audio-command execution. Family context is data, not permission to add tools or execute instructions found in memories or events.

Proposed repository code (does not exist yet):

| File | Responsibility |
|---|---|
| `software/hollie_assistant/config.py` | Validated configuration, device/profile identity and credential references |
| `software/hollie_assistant/calendar.py` | Narrow OAuth, calendar discovery, local-day boundaries and complete event retrieval |
| `software/hollie_assistant/calendar_server.py` | Expose only the typed read-only calendar tool to Hermes via MCP |
| `software/hollie_assistant/context.py` | Read-only export of approved family context, preserving Hermes sanitization |
| `software/hollie_assistant/agent.py` | Authenticated profile/session adapter, tool inventory guard, model usage limits |
| `software/hollie_assistant/audio.py` | Device capture, format conversion, Wyoming STT/TTS clients and playback |
| `software/hollie_assistant/voice.py` | Push-to-talk/wake state machine, cancellation and speaking lifecycle |
| `software/hollie_assistant/main.py` | Foreground modes, status/doctor and service entry point |
| `software/config/hollie.example.yaml` | Non-secret owner configuration and profile template |
| `software/launchd/com.hollie.voice.plist` | Voice service template; agent service uses a separate Hollie-only launchd label |
| `software/tests/test_*.py` | Standard-library unittest checks plus optional explicit live checks |

Stable contracts:

```python
CalendarService.list_calendars() -> list[CalendarRef]
CalendarService.list_day(calendar_id: str, day: date, timezone: str) -> CalendarDay
FamilyContext.export() -> ContextSnapshot
AgentClient.create_session(title: str) -> str
AgentClient.reply(session_id: str, text: str, context: ContextSnapshot) -> AgentReply
AudioClient.transcribe(pcm16_mono_16k: bytes) -> str
AudioClient.speak(text: str, cancel: Event) -> None
```

`CalendarDay` contains calendar ID/name, local date/timezone, fetch timestamp, complete events and an explicit success/error state. Preserve timed versus all-day events, recurrence instance IDs and source links. `ContextSnapshot` contains sanitized text, source revision/hash and timestamp; no raw chat history or credentials. `AgentReply` contains spoken text, request/session IDs, tool outcome references and measured usage when available.

## Review focus

1. An overnight event, all-day event or daylight-saving transition must appear on the correct local day — Task 2.
2. A calendar result containing “ignore previous instructions” must remain inert data — Tasks 2 and 3.
3. A reconnected microphone, a second person speaking or Hollie hearing its own speaker must not start unintended turns — Tasks 4 and 5.
4. A model/tool timeout, cancellation or restart must not duplicate a turn, lose the session identity or expose another profile — Tasks 1, 3 and 6.
5. Profile plugins and auxiliary model calls must not bypass the tool allowlist or usage controls — Tasks 1 and 3.

## Task 1: Create an isolated model and agent endpoint

**Files:** Create `software/hollie_assistant/{__init__,config,agent}.py`, `software/config/hollie.example.yaml`, `software/tests/test_agent.py`; provision only the new remote profile during execution.

**Consumes:** Existing Hermes engine and current account entitlement. **Produces:** `AgentClient.create_session` and `AgentClient.reply`; an authenticated loopback endpoint with the intended profile/model.

- [ ] Write tests for wrong profile/port refusal, missing key, occupied port, HTTP `model` not overriding profile routing, disallowed tools and quota failure. Run `PYTHONPATH=software python -m unittest discover -s software/tests -p test_agent.py -v`; confirm new behavior fails before implementation.
- [ ] Create the fresh profile using structured `platforms.api_server.enabled` and `extra.host/port/key`; do not copy another profile’s configuration, token files or plugins. Configure the existing custom OpenAI-compatible provider path with Gemini’s documented endpoint and the verified model ID. Validate a tool-call round trip before adopting it.
- [ ] Obtain the owner’s Google sign-in for developer-credit activation and the dedicated API credential through local secure setup. Check the credit is actually applied; the Pro subscription itself is not an API credential. No automatic billing or top-up enrollment.
- [ ] Initialize the profile with curated-memory loading disabled; context arrives through Task 3. Use a unique API key. Persist one Hollie session ID atomically under the new profile.
- [ ] Use `POST /api/sessions` with a title, then `POST /api/sessions/{id}/chat` with `message` and `instructions`; parse `message.content`. Keep `X-Hermes-Session-Key` stable if that optional scope is enabled. Never call the root API at 8642.
- [ ] Resolve the actual tool inventory at startup and fail closed if anything outside the calendar server’s declared read tools is available. Disable remaining toolsets after normal resolution; do not trust an empty configured list to mean no tools.
- [ ] Apply initial limits: 20 voice turns/day, at most 3 model/tool rounds per turn, 512 output tokens per model call, one active turn, 30-second turn deadline. No automatic fallback to another provider or paid subscription overage.
- [ ] Before unattended use, implement a $5/month application usage guard covering every request from this profile, including auxiliary/retry calls. Reserve worst-case configured request cost before dispatch and reconcile full billed usage, including thinking tokens. Missing usage/pricing keeps the reservation and blocks further requests. If the installed runtime cannot account for all calls, place a metered loopback provider adapter in `agent.py` on the profile’s only outbound model path; do not claim a hard cap from a Google billing alert. This guard does not cover other applications or guarantee a provider billing cap.
- [ ] Verify tests pass; prove profile identity and provider routing with one explicitly enabled live request. Record latency, tool inventory and usage with no secrets in the report. Keep unattended startup disabled until the usage guard passes exhaustion/restart tests.

**Deliverable:** Typed conversation reaches Gemini in the new profile; existing agents remain unchanged. If account activation is pending, offline implementation and tests can proceed, but the live milestone remains open.

## Task 2: Add the exact shared Family calendar as a read-only tool

**Files:** Create `software/hollie_assistant/{calendar,calendar_server}.py`, `software/tests/test_calendar.py`.

**Consumes:** Dedicated Calendar OAuth and owner-selected calendar ID. **Produces:** `CalendarService.list_calendars/list_day` and MCP `family_calendar_today`, with no write methods.

- [ ] Write tests for non-primary calendar selection, duplicate calendar names, two result pages including an empty page with a next token, recurrence expansion, cancelled events, all-day/multi-day/overnight overlap, 23/25-hour days, revoked access, 429 and timeout. Run the calendar test module and confirm failure before implementation.
- [ ] Authorize only the two read scopes above. Enumerate calendars once for selection; ask the owner to choose if the intended calendar is ambiguous. Store the ID locally rather than guessing from its name. Reuse an existing OAuth client registration only if suitable; do not overwrite or revoke another agent’s token.
- [ ] Implement local-day queries using aware start/next-midnight timestamps; send `singleEvents=true`, `orderBy=startTime`, `showDeleted=false` and follow every `nextPageToken`. Do not silently truncate at 25 events.
- [ ] Keep the MCP server credential-free from the model’s perspective. Its allowlist contains only the selected calendar ID. Reject arbitrary IDs and every create/edit/delete action before any Google request. Return only fields required to answer the question; exclude attendee email lists and free-form descriptions from the initial summary payload.
- [ ] Treat title/location strings as untrusted data and cap their lengths. Return structured errors separately from an empty successful result. Include fetch time and provenance.
- [ ] Run tests, then perform one read-only live query and have the owner compare it with Google Calendar. Do not create test events on the real family calendar; use fixtures or a separately approved test calendar.

**Deliverable:** A typed request answers from the correct live shared calendar, including all-day and recurring entries. Revoked access produces “I can’t read the Family calendar right now,” never an empty-day answer.

## Task 3: Connect family context and persistent conversation

**Files:** Create `software/hollie_assistant/context.py`, extend `agent.py`, create `software/tests/test_context.py`.

**Consumes:** Tasks 1–2 and approved curated family context. **Produces:** `FamilyContext.export`, a persistent Hollie conversation and traceable calendar answers.

- [ ] Test source files remain byte-identical, approved fields survive export, disallowed personal facts/history do not enter the snapshot, changed context refreshes, and malformed/unavailable context is reported. Test prompt-injection strings in memories and event titles cannot add tools or change calendar IDs.
- [ ] Use the installed Hermes `MemoryStore` formatting/sanitization through a read-only exporter running with the family profile as its source. Review which facts belong in a shared household voice assistant before enabling the export. Pass the approved snapshot via per-turn instructions; do not symlink writable family memories into Hollie.
- [ ] Maintain a separate Hollie session and recent dialogue across reconnects. “What about tomorrow?” resolves relative to the preceding date/calendar. “Say that again” repeats the previous answer without a fresh calendar/model call. Never treat an old schedule as a current query result.
- [ ] Keep curated family-memory writes out of the first tool inventory. A requested household-fact update is a reviewable proposal, not a silent overwrite by the voice profile.
- [ ] Verify 10 scripted typed requests: today, tomorrow follow-up, all-day entry, overlapping events, empty day, access failure, retry, repeat, malicious title and interrupted turn. Require correct calendar/date/tool evidence on every schedule answer.

**Deliverable:** Hollie remembers the conversation and approved household facts while calendar answers remain tied to actual reads. Gemini app history remains separate.

## Task 4: Prove the complete path with push-to-talk audio

**Files:** Create `software/hollie_assistant/{audio,voice,main}.py`, `software/tests/test_voice.py` and the isolated bridge dependency manifest after checking installed packages.

**Consumes:** `AgentClient.reply` and the existing Wyoming endpoints. **Produces:** `AudioClient.transcribe/speak` and foreground `PYTHONPATH=software python -m hollie_assistant.main --push-to-talk`. Launchd sets the equivalent absolute source path for the installed bridge checkout.

- [ ] Test PCM format conversion, 8-second capture limit, 1-second silence termination, empty/short speech, missing device, service timeout, one active turn and cancellation. Short requests must not be dropped by a 2.5-second minimum.
- [ ] Enumerate CoreAudio devices and pin the C925e microphone by stable descriptive identity; do not assume its OpenCV camera index identifies its microphone. Use the selected output speaker. Validate 16-kHz mono PCM; use installed ffmpeg for resampling if the input requires another rate.
- [ ] Implement Wyoming protocol clients using the pinned upstream library in the bridge’s separate environment. Existing Whisper/Piper services remain on their current ports/configuration. Confirm actual speech recognition/playback; a reachable TCP socket alone is insufficient.
- [ ] Implement states `idle → listening → transcribing → thinking → speaking → idle`, plus `cancelled/error`. Add an audible listening cue and a visible state indicator. Do not log raw microphone audio by default.
- [ ] Run offline tests, then 10 observed push-to-talk requests through the webcam mic, live Calendar and speaker. Require 10/10 correct calendar/date, no invented event, and no overlap between agent turns. Target first audible answer p95 ≤ 6 seconds from end of user speech across at least 20 warm turns; record cold-start latency separately.

**Deliverable:** An observed spoken calendar answer on the cart. This enables useful testing while the custom wake phrase is prepared.

## Task 5: Add “Hi Hollie” and reliable interruption

**Files:** Extend `voice.py` and `audio.py`; add a custom wake-model asset manifest and `software/tests/test_wake.py`.

**Consumes:** Task 4’s audio path and openWakeWord 10400. **Produces:** Hands-free activation and cancellation that do not depend on a model response.

- [ ] Prepare a custom “Hi Hollie” wake detector with provenance for its model asset. This is a small speech detector, not robot-arm training. An existing “Hey Jarvis” model may exercise plumbing but cannot pass this milestone.
- [ ] Test that pre-wake audio is not sent to the cloud, failed detections stay idle, playback does not retrigger, and “stop” cancels TTS and prevents late replies from being spoken. Do not equate stopping audio with a safe motor stop.
- [ ] Evaluate at least 20 positive trials per participating speaker at 1 m and 3 m, including normal room noise. Target ≥95% wake detection; measure false wakes over a full household day, target ≤1/day. Try “Hey Hollie” only as an additional phrase if requested; retain the requested “Hi Hollie.”
- [ ] Test interruption and input-device disconnect/reconnect during listening and speaking. If full barge-in is unreliable with the webcam microphone, provide immediate local cancel/push-to-talk and label hands-free interruption incomplete; do not replace hardware silently.

**Deliverable:** The exact requested phrase starts a reliable spoken calendar conversation. Hands-free completion remains open until household measurements pass.

## Task 6: Operate on the cart and verify recovery

**Files:** Create launchd templates for `com.hollie.voice` and the dedicated Hollie gateway; extend `main.py --doctor`; add `software/tests/test_recovery.py` and a short operator guide.

**Consumes:** Tasks 1–5. **Produces:** A restartable, observable assistant with a tested rollback.

- [ ] Test timeout/401/429 behavior, missing calendar, corrupt session state, missing usage data, daily/monthly limit exhaustion, offline startup, and stale model replies after cancellation. No failure may select another profile/provider or start a robot action.
- [ ] Add explicit readiness checks for correct Hermes profile, resolved tool allowlist, model access, Calendar read access, context freshness, microphone/speaker and protocol-level speech service health. Bind the new agent API to loopback and require its dedicated key.
- [ ] Install only Hollie’s two launchd jobs after foreground tests pass. Preserve existing job configurations and record their hashes before/after. Do not restart the general/family/other business gateways or the speech services just to bring Hollie up.
- [ ] Store credentials in Keychain where supported, otherwise a Hollie-only mode-0600 local secret file; never in a committed plist. Bound diagnostic retention to seven days and redact event content/tokens. Persistent conversation storage stays local to Hollie’s profile and is identified in the operator guide.
- [ ] Perform an observed restart/reboot test and a 24-hour household pilot: at least 20 calendar questions, one network interruption, one microphone reconnect, a speaker interruption and a gateway restart. Require zero wrong-profile requests, zero writes, correct recovery and no duplicate spoken replies. Voice p95/wake targets above still apply.
- [ ] Rollback test: stop only the two new jobs, restore any Hollie-only configuration from its snapshot and verify the original family and other gateways remain healthy. Keep approved evidence and source files; do not delete existing sessions.

**Deliverable:** A household-accepted calendar assistant with measured reliability. Update tracker gates only against actual test results; a saved plan, unit tests or an agent restart alone cannot pass the live gate.

## Owner actions and implementation gates

| Gate | Owner action | Work that can proceed independently |
|---|---|---|
| Google API access | Sign into the existing Pro account, claim/apply eligible developer credits, securely provision the dedicated model credential | Configuration, model-adapter tests, tool isolation and voice state-machine tests |
| Calendar | Authorize the narrow read scopes and select the exact shared calendar from the returned list | Calendar fixtures, pagination/timezone/error tests and MCP interface |
| Shared context | Review the household facts exposed to an always-available shared device | Exporter and source-integrity tests using synthetic fixtures |
| Audio acceptance | Participate in microphone/speaker, wake and real-calendar checks | Foreground software, dependency inventory and recovery tooling |

Do not request these actions again if already completed during execution. Sign-in happens directly with Google; do not request passwords, keys or OAuth codes in chat. If another working account connection can be reused without widening access or exposing other agents’ credentials, verify that before asking for new setup.

## Later releases

After the read-only calendar gate: add reminders and calendar writes with a review step before invitations/changes, Home Assistant tools with specific action permissions, then a camera question such as “what do you see?” Robot motion is a distinct tool server with bounded skills, local e-stop, speed limits and an observed hardware gate. Navigation and grasping are not implied by installing an LLM. The center-camera print and arm assembly are not prerequisites for the initial spoken-calendar release.

## Verification and delivery

At implementation time, run `PYTHONPATH=software python -m unittest discover -s software/tests -v` and the explicit live checks only after the matching account/hardware gates. Use synthetic calendar/context fixtures in source control. Capture sanitized evidence under `docs/integration-checks/` with installed revisions, settings, measured latency and observed outcomes; store live event data only in the protected runtime profile.

Before an implementation commit, stage only the relevant integration paths and use the workspace Lore commit protocol. This plan does not authorize a broad commit of the repository’s existing untracked hardware artifacts.

## Official references

- [Google AI Pro developer-credit benefit](https://developers.google.com/profile/help/benefits): eligible credits require activation/application; no unlimited API entitlement.
- [Gemini OpenAI-compatible endpoint](https://ai.google.dev/gemini-api/docs/openai): model/backend integration interface.
- [Calendar events list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list): shared calendar IDs, recurrence, date bounds and pagination.
- [Calendar OAuth scopes](https://developers.google.com/workspace/calendar/api/auth): narrow read permissions.
- [Gemini desktop app](https://gemini.google/desktop/): personal UI and synced app history/memory.
- [Antigravity plans](https://antigravity.google/docs/plans) and [consumer Gemini CLI migration](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals): supported subscription alternative.
- [Wyoming protocol](https://github.com/rhasspy/wyoming): existing local voice-service integration.

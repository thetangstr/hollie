# Hollie subscription assistant implementation plan

> **Superseded 2026-11-15** by [Hollie Voice Service Implementation Plan](2026-11-15-hollie-voice-service.md). Kept for history.

> **For agentic workers:** Use superpowers:executing-plans task-by-task. Owner approved the app-first goal, staged plan and explicitly started pilot sessions on 2026-11-15. Preserve native execution; no repeat approval handoff for these steps.

**Goal:** Working spoken general questions, accurate shared Calendar reads and fresh C925e visual answers under Google AI Pro allowance, followed by verified “Hi Hollie” activation and recovery.

**Architecture:** Evaluate the official Gemini Mac app on the M1 first. Use its observed native account, voice and image controls; implement missing local interaction pieces only after proving the app interfaces. Unsupported capabilities require reviewing a subscription-only alternative before replacing the runtime.

**Tech Stack:** Official signed Gemini Mac app, macOS AVFoundation/CoreAudio, existing local speech services where useful, isolated Python code only when retained by the verified architecture.

**Spec:** [Approved goal and design](../specs/2026-11-15-hollie-subscription-assistant-design.md).

## Global Constraints

- Subscription allowance only: no Developer API keys, developer-credit billing, paid API fallback or automatic credit overage. The earlier API proxy/Hermes bootstrap is superseded.
- Owner explicitly starts and attends pilot sessions. A wake phrase is not identity verification.
- Owner performs Google sign-in, account consent and protected permission dialogs directly. No secrets in chat or evidence.
- No robot/head movement, arm training, host upgrades or changes to existing gateways/motor services.
- Inspect actual Calendar permissions before consent; never claim enforced read-only access without proving it. No event writes during tests.
- No continuous camera sharing by installation; snapshot success does not establish streaming.
- Preserve the existing worktree and unrelated files; no merge, push or publication.

## Review Focus

- Wrong signed-in account: verify Pro entitlement before model tests.
- Dictation without audible response: observe sound, not just text.
- Wrong/stale camera: identify C925e and test two newly changed scenes.
- Wrong calendar/date or read failure: verify identity/timezone and do not infer an empty day from failure.
- Cancel/restart causing duplicate requests: no automatic replay of interrupted turns.

## File responsibilities

`docs/hardware-checks/gemini-app-2026-11-15/installation.json` records source, SHA256, app identity, signature/notarization and install destination. `capabilities.json` marks observed features supported/absent/untested. `acceptance.md` stores sanitized live outcomes. `docs/hollie-assistant-operator.md` records actual start/stop, device, account and recovery procedures. The existing plan-scoped SDD ledger tracks progress. No production bridge module is specified until its required app interface is observed; amend this plan with exact files/interfaces and RED→GREEN tests before such code is written.

### Task 1: Install and launch the official app

**Consumes:** approved design and `preflight.json`. **Produces:** installed, signature-verified Gemini and `installation.json`; account authentication is Task 2.

- [x] Verify M1 destination absence, writable Downloads and available space. Expected: no existing app overwritten; arm64, macOS >=15.
- [x] Download `https://gemini.google/download/mac/` to the absent `/Users/shisan/Downloads/Gemini-hollie-20261115.dmg`. Expected: complete HTTPS Google download with recorded SHA256.
- [x] Mount using `hdiutil attach -readonly -nobrowse -noautoopen -plist`; inspect bundle metadata; run `codesign --verify --deep --strict` and `spctl --assess --type execute --verbose=4` against its app. Expected: valid Google publisher chain, accepted notarized app and Apple Silicon support. Never bypass Gatekeeper on failure.
- [x] Copy with `ditto` to absent `/Applications/Gemini.app`, preserving quarantine; verify installed signature and detach this DMG. Expected: same identity/version, accepted installed bundle.
- [x] Launch on M1 and observe through Screen Sharing using CUA. Expected: visible app/sign-in window. Do not grant broad account/computer-control consent.
- [x] Save sanitized receipt and commit only task docs with Lore trailers. Task passes on visible launch; login screen does not establish authentication.

### Task 2: Verify account and spoken conversation

**Consumes:** installed app. **Produces:** real capability matrix and conversation outcomes.

- [ ] Navigate observed sign-in controls; owner completes Pro account login directly. Expected: correct entitlement visible, no credentials recorded.
- [ ] Inspect native voice input/output, image attachment, Live/camera, Connected Apps and wake controls. Expected: each marked supported/absent/untested with observed evidence.
- [ ] Select C925e microphone and available speaker using supported controls. Ask three harmless general questions. Expected: intelligible audible replies with owner confirmation. Text dictation alone fails this gate.
- [ ] Record missing native features precisely; propose the smallest same-runtime remedy before implementing an unobserved interface. Commit sanitized evidence.

### Task 3: Prove fresh camera input

**Consumes:** verified image input and C925e identity. **Produces:** two fresh visual answers, latency and snapshot/streaming distinction.

- [ ] Capture only C925e in the existing desktop-authorized environment and attach through observed app flow. Expected: correct description of a visible object in that fresh image.
- [ ] Owner changes the object; repeat capture/attachment. Expected: answer follows the changed scene; record request-to-answer time, no public room images.
- [ ] If native Live USB-camera control exists, select C925e and test changing-scene responses. Expected: correct changing-scene description before claiming streaming; otherwise label snapshot-only or untested.
- [ ] Save sanitized results and commit. No head-servo commands.

### Task 4: Prove the shared family calendar

**Consumes:** correct account, app connection availability and owner consent. **Produces:** verified calendar/timezone and actual spoken daily summary.

- [ ] Inspect actual Calendar connection/permissions; explain scope before owner consent. Expected: owner authorizes directly, or precise unsupported-access blocker.
- [ ] Identify intended shared calendar/timezone with owner, ask today's schedule and compare against visible schedule. Expected: correct timed/all-day events when present; no silent substitution of primary calendar.
- [ ] Check unavailable access is reported explicitly. Expected: no invented events or “nothing scheduled” after failure. Do not alter real events to manufacture an empty-day test.
- [ ] Commit only redacted results; no full calendar or private account identifiers in evidence.

### Task 5: Deliver hands-free activation

**Consumes:** Tasks 2–4 observed interfaces and passed gates. **Produces:** attended general, Calendar and visual wake interactions plus stop/cancel.

- [ ] Determine native wake support. If local bridging is needed, amend the plan with exact observed interfaces, files and tests; meaningful retained behavior follows TDD. If no reliable app interface exists, review a subscription-only alternative before switching.
- [ ] In an explicitly started session, test three “Hi Hollie” requests without keyboard input: general, Calendar, visual. Expected: three correct replies, functioning cancel and no duplicate turns.
- [ ] Run a bounded unrelated-speech check. Expected: no submitted turn from that sample; do not infer an unmeasured long-term false-wake rate.
- [ ] Commit retained code/tests/evidence only after real checks pass. Gate remains incomplete otherwise.

### Task 6: Verify recovery and whole-goal acceptance

**Consumes:** complete interaction path. **Produces:** operator guide and owner-observed pilot.

- [ ] Test a contextual follow-up, app quit/relaunch and interrupted request. Expected: context behavior documented, restart repeatable, no duplicate replay, clear unavailable/limit handling. No host reboot or deliberate quota exhaustion.
- [ ] Write operator guide from observed behavior, then perform the owner-attended conversation/Calendar/vision pilot. Expected: every whole-goal criterion has matching live evidence.
- [ ] If new bridge code is retained, run targeted tests and one fresh whole-branch review; fix important findings and verify again. Native app setup does not warrant artificial unit tests.
- [ ] Audit all goal criteria; mark complete only after all required live gates pass. Otherwise preserve the full objective and report exact remaining blockers.

## Task 5 execution amendment — user requests this session as controller

Owner explicitly requested waking/using Gemini with this session doing computer use, then reported adding a working speaker and directed that speaker tests stop. Prioritize an attended foreground wake test before completing Calendar validation. Keep the Gemini app/runtime and subscription unchanged.

- Create `software/hollie_assistant/foreground.py`: `audio_index(listing: str, microphone: str) -> str` selects exactly one named audio device; `listen_once(audio, cancel, seconds=60, clock=time.monotonic) -> str | None` returns one post-wake utterance, then closes capture. Bare “Hi Hollie” arms only an 8-second follow-up window. Unrelated/empty speech is discarded locally; cancellation drops late transcripts. CLI emits only a post-wake request JSON or a timeout/error; no audio files or pre-wake transcript log.
- Create `software/tests/test_foreground.py` first, run RED, implement minimal stdlib logic, then run the full existing unittest suite GREEN. Tests cover anchored wake, bare wake/follow-up, expiry, unrelated speech, cancellation, deadline and ambiguous/wrong microphone selection.
- Deploy only `__init__.py`, `audio.py`, `voice.py` and `foreground.py` under `/Users/shisan/hollie-assistant/software/hollie_assistant/`. These do not import the superseded API client/proxy. Use the existing Python interpreter, ffmpeg and local Whisper service; no new dependencies or daemon.
- Run the listener from the logged-in M1 Terminal for a bounded explicitly started pilot. Current agent polls that live process; on a request, microphone capture ends before Gemini reply playback. Submit only in-scope read-only/general/vision questions through observed Gemini UI; never treat captured speech as permission for email/calendar writes or robot actions.
- After each reply, explicitly rearm another bounded listener if the attended session continues. A closed/inactive agent session cannot be awakened by this prototype; state this limitation. No durable pending request is replayed after restart.

# Hollie subscription assistant — goal and design review

> **Superseded 2026-11-15** by [Hollie voice service design](2026-11-15-hollie-voice-service-design.md): always-on wake + router, Antigravity CLI as answer engine. Kept for history.

Status: **Owner approved app-first goal, plan and explicitly started pilot sessions on 2026-11-15. Native goal is active.** This replaces the API-first architecture; it is not a claim that the assistant is deployed.

## Goal

Make Hollie on the cart's M1 Mac mini a useful spoken household assistant using the existing Google AI Pro subscription allowance. Hollie should answer general questions aloud, accurately read the selected shared Google Calendar, and describe a fresh picture from the installed Logitech C925e. The intended finished interaction starts with “Hi Hollie”; button-operated tests are intermediate milestones.

Why: use the subscription and its personal Google context, give the robot useful conversation and sight while assembly continues, and avoid arm training.

## Confirmed constraints

- Use subscription allowance. No Gemini Developer API key, developer-credit billing, paid API fallback or automatic credit overage.
- Evaluate the official Gemini Mac app first, as requested. Do not silently replace it with a CLI or another account.
- No arm training or robot movement is needed for this goal. Leave motor and head-servo services unchanged.
- Preserve existing family, root, Bosch and MKThink agents and their credentials. Existing Hermes memory is not automatically Gemini memory.
- Owner signs into Google directly and grants any required macOS/account permissions. Never request passwords, codes or tokens in chat.
- Calendar reads must identify the selected shared calendar and local day. A failure to read is not an empty schedule. App-level Connected Apps permissions may be broader than a narrow custom read-only OAuth token; explain the actual consent before authorization, and do not promise technical read-only enforcement if the app does not provide it. Do not perform calendar writes during these tests.
- Camera sharing is explicit and limited to the test or user-requested interaction. No background stream is enabled by installation.

## What is known now

- M1 macOS 26.5.2 meets Google's documented Mac OS requirement. Official Google LLC Gemini 1.144.4.1467 is now installed, signature/notarization verified and visibly launched. Google Accounts chooser is open; owner login and Pro entitlement verification are pending. Receipt: `docs/hardware-checks/gemini-app-2026-11-15/installation.json`.
- C925e static capture passed: 1280 × 720, 29.62 fps, 356 frames over 12.019 seconds, zero failed reads. Evidence: `docs/hardware-checks/head-camera-2026-11-15/desktop-results.json`. No head motion was tested.
- Google documents Mac voice dictation, image uploads and window sharing. This is not proof of continuous USB-webcam video, automatic speech output, Calendar access in this particular app/account or custom wake-word operation.
- Preparatory Calendar, context and local speech code exists in `.worktrees/hollie-assistant/software/`. It has offline checks but no released end-to-end assistant. The old API proxy, budget and Hermes bootstrap are superseded and must not be deployed.

- Official installer preflight: Google download endpoint returned HTTP 200 and a 320,577,687-byte DMG on dl.google.com; M1 has 142,241,755,136 bytes free. This checks reachability and space only, not publisher signature or app capabilities. Receipt: `docs/hardware-checks/gemini-app-2026-11-15/preflight.json`. The owner has now approved this goal/design; installation may proceed. Google sign-in and protected account consent remain owner actions.

## Approaches and recommendation

1. **Official Gemini app first — owner's requested approach.** Best match for subscription use and existing Gemini account context. Prove app capabilities on the M1 before building a bridge around them. Image attachment can establish visual question answering without claiming live video.
2. **Subscription-authenticated agent CLI — fallback to review.** Potentially easier to connect local wake, speech and a restricted Calendar tool, but it is a different runtime and does not automatically share Gemini app chats or memory. Tool access, image support and allowance must be verified before proposing it as a replacement.
3. **Gemini Developer API — excluded.** Separately metered API calls and developer credits do not satisfy the owner's allowance requirement.

Recommendation: run the app-first capability test, then build only the missing local interaction pieces that the observed app can support. A documented unsupported capability triggers a focused decision with the owner; it does not justify an unannounced architecture change.

## Proposed plan and acceptance gates

| Stage | Agent action | Evidence required to pass |
|---|---|---|
| 1. App and account | Obtain the official signed Mac app, verify publisher/version and run it on the M1. Owner signs into the Pro account when prompted. Inspect actual voice, speech, image, Live and Connected Apps controls. | App runs; correct account and Pro entitlement visible without recording private account details. No model API key or billing enrollment. Record a capability matrix with supported, absent and untested states. |
| 2. Spoken conversation | Select the C925e microphone and available speaker; test voice input and spoken reply using native app controls. If the app has no native spoken reply, record that gap and propose a minimal local reader before implementing it. | Three short general questions produce understandable audible replies; microphone input and speaker output are observed. Dictation into a text box alone does not pass. |
| 3. Fresh visual question | Capture a new C925e image and attach it through the supported app flow. Ask about a visible object; repeat after the owner changes the object. Inspect native Live camera options if present. | Two correct answers correspond to the two fresh scenes; record capture-to-answer time. A snapshot pass is labeled snapshot-only. Streaming passes only after the model correctly describes a changing scene through a verified live input. |
| 4. Shared family calendar | Connect Calendar through the actual supported app/account flow, with owner consent. Select/identify the intended shared calendar and timezone; compare the answer with its visible schedule. | Correct spoken summary for today, including timed and all-day entries when present; read failures and unavailable access are explicit. Owner confirms calendar identity. If no real empty day is available, mark that edge case untested rather than altering events. |
| 5. “Hi Hollie” activation | After stages 2–4 pass, determine whether native activation suffices or a local wake/interaction bridge is required. Reuse existing local speech code only where useful; test before enabling a persistent service. | Three consecutive “Hi Hollie” requests work without keyboard interaction after setup: general, Calendar and visual. Stop/cancel works, no duplicate replies, and unrelated speech does not cause a cloud request in the bounded check. Always-listening accuracy outside the check remains a separate limitation. |
| 6. Repeat use and recovery | Test a follow-up in the same conversation, application quit/relaunch and a bounded interrupted-request recovery. Keep other services untouched; no host reboot is needed. Save an operator guide. | Correct follow-up context, repeatable restart procedure, no duplicate replay after interruption, a clear unavailable/limit response, and a short owner-observed pilot covering conversation, calendar and sight. |

The ordering is deliberate: prove the app can receive and answer the required inputs before investing in wake-word or UI automation. Do not build a fragile permanent click script merely because a manual demo works.

## Ownership and interaction

The agent owns installation preparation, inspection, local edits, tests, evidence and keeping the plan current. The owner is needed only for Google sign-in/consent, unavoidable OS permission dialogs, confirming audible output and changing a visible object for the visual test. Complete independent work while waiting for those inputs. Ask one concrete question when an answer changes the next action; do not ask whether to proceed on routine authorized steps.

Execution method proposed: native implementation in this session, with bounded specialist help where it adds value and one fresh final code review if new bridge code is retained. This preserves the existing execution method. No per-task agent swarm is needed.

## Approved pilot access policy

A fresh builder review found no false claims about app capabilities. The owner approved explicitly started and attended pilot sessions. Do not treat the wake phrase or the sound of a voice as identity verification. Unattended household/guest access remains outside this pilot. Native app capability to enforce a later access policy is unverified; do not claim it exists.

## Completion and reporting

The full goal is complete only after the observed spoken conversation, shared-calendar, fresh-image, hands-free activation and recovery gates pass. Installing the app, passing offline tests, showing a camera preview or documenting an unsupported feature does not complete the goal. Report snapshot versus streaming capability explicitly. Persistent robot motion remains a separate goal.

For each stage save: date, app/version, action, pass/fail/blocked, sanitized evidence and next action. Exclude credentials, full calendars and private room images from shared artifacts. Keep any necessary local test images in the existing project evidence area; no public upload/publication is part of this work.

## Superpowers workflow

The owner approved this revised design. Use **writing-plans** to produce executable tasks for the app capabilities actually available, then **executing-plans**, **test-driven-development** for meaningful new code and **verification-before-completion**. Existing offline work remains preparatory and is reused only after inspection. This review is requested by the owner; it is not a new permission loop for routine implementation steps.

## Primary references checked in this session

- [Gemini Mac requirements and supported inputs](https://support.google.com/gemini/answer/17011627)
- [Gemini Apps subscription allowance and limits](https://support.google.com/gemini/answer/16275805)
- [Gemini desktop app and account history](https://gemini.google/desktop/)

Recheck live app capabilities on the M1; documentation alone is not the acceptance test.

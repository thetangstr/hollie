# Hollie: voice, brain, arms, navigation

Living plan for Hollie, an XLeRobot with an omni-wheel base. Researched 2026-11-10. Each phase has a gate: the next phase starts only when the current gate passes.

## Where Hollie is now (2026-11-10)

From the ChatGPT build session:
- **Printed:** top-base halves, center frame, 0.4.0 adjustable arm discs, camera tower (Bambu X2D, PLA). Metal M3×12, M3×16 and M4×30 screws with nuts have arrived. Arm and base are **not yet fastened to the cart**.
- **Arms:** one black follower, one orange leader. Calibration JSONs on the Studio match the verified NAS backups, with another copy on the M1. They still need checking against the motors.
- **Boards:** two Waveshare Bus Servo Adapter (A) boards, jumpers on B (USB), serials ending 9848 and 0183. Both are detected on the M1. 12 V servo power is not connected yet.
- **Robot host:** spare **M1 Mac mini, 8 GB** (on the cart). LeRobot 0.6.1 is installed in an isolated env. Two cameras recorded together at 29.3 / 29.7 fps (640×480 MJPEG, no gap over 100 ms). Camera permission granted.
- **Cameras:** three USB (two HD cameras plus a "Webcam gadget"). One camera stopped delivering frames on the shared hub and worked when plugged in directly. Auto-exposure drops fps in dim light. The HD pair are most likely the **ELP USB500W04AF** OV5640 mini boards (fixed focus, lens glued), which the custom mounts in `hardware/so101-elp-wristcam/` were made for. Confirm with the USB IDs.
- **Base:** the **0.3.0 omni base** (3 × VEX 4" omni wheels, 3 STS3215, no bearings). Parts, screws and notes are in `hardware/xlerobot_0.3.0_wheel_base/README.md`. Follow the [0.3.0 assembly page](https://xlerobot.readthedocs.io/en/latest/hardware/getting_started/assemble.html), **not** the dual-wheel (0.4.0) guide or video ChatGPT linked. The 0.4.0 adjustable arm discs on the top base are a separate upgrade and can stay.
- **Custom camera mounts** (`hardware/so101-elp-wristcam/`): remixes of the SO-101 wrist mount, the SO-ARM100 overhead top and the XLeRobot head pan-tilt bracket, resized for the ELP board. **The board's hole spacing was estimated from listing photos** (`hole_dx = hole_dy = 24.0` in `elp_w04_board.scad`). Measure it with calipers, or print the 5-minute fit-test coupon, before trusting the mounts. The wrist mount is sliced for the X2D (`sliced/…_v3.gcode.3mf`, ~42 min).
- **Pis:** the Pi 5 (`rpi5hollie.local`, Debian 13) and the Pi 4 are freed for other uses.
- **First task planned:** block into bowl, about 50 demos, ACT, trained on the Studio.

Open hardware questions:
1. **Full XLeRobot servo count.** A full XLeRobot has 17 STS3215 servos: 2 arms × 6, 3 omni wheels and 2 head servos. The robot carries 2 bus boards (in RoboCrew's wiring, one drives the right arm + wheels and the other the left arm + head), and each leader arm needs its own board. That means **3 boards for 2 followers + 1 leader, or 4 for two leaders**. Right now Hollie has 1 follower, 1 leader and 2 boards. Single-arm work can start without the rest.
2. **Screws for the base and cameras.** ChatGPT's shopping list (M3×12, M3×16, M4×30 + nuts) covers the top base and arm mounts only. The omni base also needs **36 × M3** (4 per joint: mounts→bottom plate, top plate→mounts, connectors→top plate; length not documented) and **9 × M4×10** (hub→wheel). The cameras need M2 self-tapping screws, 6–8 mm, 4 per camera (Feetech servo screws work), plus 2 × M3×8 and 2 hex nuts for the wrist mount.
3. **USB.** The M1 has 2 USB-A + 2 Thunderbolt ports, and Hollie will have 3 cameras and 2–3 boards. Use a **powered** USB 3 hub for the boards and plug the cameras in directly (the shared unpowered hub already dropped one camera).

## Compute: what runs where

| Machine | Role | Verdict |
|---|---|---|
| **M1 Mac mini 8 GB** (on Hollie) | Motors, cameras, recording, wake word, speech-to-text, TTS, ACT inference | Adequate. ACT is a ~50M-param model and runs comfortably on M1. It's also far stronger than a Pi for local speech. 8 GB is the limit, so bigger models run on the Studio. |
| **Mac Studio M2 Max 64 GB** (on the LAN) | Training ACT; hosting bigger policies (SmolVLA) over the network; optional local LLM fallback | **Adequate for ACT and SmolVLA, not for π0.5.** LeRobot trains on Apple's `mps` device. A reference point: ACT for 30k steps took ~7 h on a *base* M2 ([classmethod](https://dev.classmethod.jp/articles/so-arm101-duck-pick-imitation-learning-mac-training/)). The M2 Max has ~4× the GPU cores, so expect a few hours per skill and measure it. π0.5 needs an 80 GB CUDA GPU, so rent one in the cloud if you get there (~$16 per fine-tune in one builder's budget). |
| **Cloud LLM** | Hollie's "brain": conversation, planning, tool calls | Recommended primary. The Studio can run a ~30B-class quantized model via MLX/Ollama as an offline fallback. |

Untethered note: the M1 runs on mains AC, so a battery cart needs a power station with an AC inverter. M1 mini draw is low (single-digit watts idle, ~40 W max). Put the servos on separate DC rails, because a [shared bus browned out](https://arxiv.org/html/2603.09051v1) during two-arm moves in a published XLeRobot build.

Version rule: keep the M1 and the Studio on the **same LeRobot version**. Stay on **0.6.x** for now: RoboCrew's VLA tools use `lerobot.async_inference`, which 0.7.0 (2026-11-05) removed in favor of `lerobot-policy-server`.

## Measured on the M1 (2026-11-11)

Host `shisans-mac-mini.local`, user `shisan`, macOS 26.5, 8 GB, 136 GB free.

- **The M1 isn't idle.** It already runs the house's Home Assistant voice services as launchd jobs: Wyoming faster-whisper `tiny.en` on :10300, Piper on :10200 (lessac and amy voices), openWakeWord on :10400 (stock models incl. `hey_jarvis`), and Ollama on :11434. It also runs four Hermes agent gateways. With all of that running, ~59–71% of memory is free. **If the M1 goes on the cart, those services go wherever Hollie goes, and they stop when she's switched off.**
- **ACT arm model:** 51M params, **76 ms** per 100-step action chunk on the M1 GPU (MPS), 0.2 GB GPU memory. Runs on the M1 with plenty of margin. (Timed on random weights at SO-101 input size: 6 joints, two 640×480 cameras.)
- **SmolVLA:** 450M params, **1.34 s** per 50-step action chunk on the M1 GPU (`lerobot/smolvla_base`, three 480×640 cameras), 0.9 GB GPU memory. System memory free dropped to 39% while it ran. It would only just keep up with the arm, using overlapping (async) inference. **Run SmolVLA on the Studio** via the policy server, and keep the M1 as fallback only. For comparison, the Jetson Orin Nano in arXiv 2603.09051 ran it at ~0.71 s.
- **Split:** M1 = motors, cameras, recording, ACT, voice I/O, RoboCrew loop. Studio = training, SmolVLA/bigger-model serving. Cloud = LLM brain, π0.5 fine-tuning.
- **LeRobot env:** `~/hollie-lerobot` (0.6.1) is untouched. OpenCV and PyAV each ship their own copy of the same video library (libavdevice); macOS warns about it, and it can cause random crashes. Watch for this during long recordings.
- **RoboCrew:** `~/hollie-robocrew` (separate venv): robocrew 0.4.0, lerobot 0.6.0 (its pin), plus `lerobot[smolvla]`. All XLeRobot modules import. Benchmark script: `~/hollie-hardware-check/bench_policies.py`.

### RoboCrew on macOS: what to keep, what to swap

| Part | Keep? | Why |
|---|---|---|
| LLM agent loop + motion tools (move, turn, strafe, look around, precision mode) | **Keep** | The core value; any LangChain model (Gemini by default; OpenAI also installed) |
| VLA/ACT skills as tools (`create_vla_single_arm_manipulation`) | **Keep** | Talks to a LeRobot policy server, so heavy models can run on the Studio |
| Voice input (`SoundReceiver`) | **Swap** | It sends *every* utterance over 2.5 s to OpenAI `gpt-4o-transcribe` (cloud, needs an OpenAI key) and matches the wake word as text. It **drops anything under 2.5 s** ("Hollie, stop" is lost). Its device lookup is Linux/ALSA-only. |
| Voice output (`say` tool) | **Swap** | Hard-coded to `/home/pi/.cache`, which fails on macOS |
| USB setup scripts (udev) | Skip | Linux-only; on macOS use `/dev/tty.usbmodem*` and camera indexes |

**Replacement voice front-end:** a small adapter that feeds RoboCrew's `speech_queue` from the M1's existing local services. openWakeWord (add a custom `hey_hollie` model via `--custom-model-dir`), then local Whisper (upgrade `tiny.en` → `base.en`/`small.en`), with replies spoken by Piper. The wake word and speech-to-text stay in the house. "Hollie, stop" bypasses the LLM. The Mac mini has a built-in speaker but **no microphone**.

## The core idea: three layers

| Layer | Job | Where | Latency |
|---|---|---|---|
| **Reflex** | "Hey Hollie" wake word, "Hollie, stop", e-stop, servo loops | M1, no network | <50 ms |
| **Skills** | Learned arm policies, base motion, `go_to(place)` | M1 (ACT) or Studio (SmolVLA) | 30 ms–0.5 s |
| **Agent** | Conversation, planning, memory, choosing skills, smart home | Cloud LLM with tool calling | 0.5–2 s |

The agent never moves a motor directly. It calls tools (`pick_up("block")`, `go_to("kitchen")`, `lights("living room", off)`) and gets back success or failure.

## Software starting point: RoboCrew

[RoboCrew](https://github.com/Grigorij-Dudnik/RoboCrew) (`pip install "robocrew[xlerobot]"`) is the LLM agent library the [XLeRobot docs](https://xlerobot.readthedocs.io/en/latest/software/getting_started/LLM_agent.html) use. It ships a wake word, TTS, camera-aware movement tools, VLA policies as tools, LiDAR mapping and a planner/controller mode. It runs on a Pi or laptop, so the M1 fits.

Replace over time:
- **Wake word:** it string-matches a transcription of anything loud. Fine for day one with `wakeword="hollie"`, then swap in openWakeWord.
- **Navigation:** the LLM steers from camera pictures. That's fine inside one room and unreliable across rooms.

## Voice: "Hey Hollie"

```
USB mic array (echo cancel + beamforming) ─▶ M1
  → openWakeWord "hey hollie"  (local, always on; nothing leaves the house before this)
  → Silero VAD (end of speech)
  → speech-to-text: whisper (small/turbo) on M1 via whisper.cpp or MLX
  → cloud LLM with tools ─▶ skills · Home Assistant · web · memory
  → TTS: Kokoro or Piper on M1 → speaker
```

- **Custom wake word:** openWakeWord trains a model from synthetic Piper-TTS clips. Use a [patched community Colab](https://community.home-assistant.io/t/colab-notebooks-to-train-your-custom-openwakeword-or-microwakeword/1026635) (the official notebook has bit-rotted) or a [local trainer](https://community.home-assistant.io/t/tool-openwakeword-train-train-your-own-wake-words-locally-tts-examples-real-mic-negatives-onnx-tflite-export/1026289). Export to ONNX for macOS. Use **"Hey Hollie"** rather than "Hollie": two words false-trigger less ("holly", "holiday"). Record each family member saying it, kids included, and add background-noise negatives.
- **Mic:** buy a USB mic array with on-chip echo cancellation (ReSpeaker XVF3800 class). Servos are loud and Hollie will hear her own voice. This matters more than the model choice.
- **Barge-in:** "Hollie, stop" goes straight to the reflex layer and cuts servo torque. It never waits on the cloud.
- **Lower-latency alternative:** a speech-to-speech model with function calling, e.g. Gemini Robotics-ER 2's streaming preview on the Live API (preview since 2026-07-30). Keep the local wake word in front of it.

## Agent tools

1. **Motion:** `go_to(place)`, `come_here()`, `follow_me()`, `look_at(thing)`, `stop()`
2. **Manipulation:** one tool per trained skill, each verified against a camera frame
3. **Perception:** `what_do_you_see()`, `find(object)`
4. **Memory:** named places, last-seen object locations, household facts, people's preferences
5. **Home:** Home Assistant (lights, locks, thermostat, media). This is the cheapest big win and works before the arms do.
6. **Info:** web search, calendar, timers, weather

## Family assistant direction (confirmed 2026-11-15)

> **Current owner direction — subscription only (2026-11-15):** Use the existing Google AI Pro allowance. Gemini Developer API keys, developer credits and separately billed API calls are excluded. The earlier API-first architecture and setup steps below are superseded and must not be deployed. The owner now asks to evaluate the official Gemini Mac app with the installed C925e for conversation and surroundings questions. Google documents Mac voice dictation, image uploads and window sharing; direct live USB-camera input, spoken-response behavior, Calendar availability and unattended “Hi Hollie” operation still need an actual app/account test. A camera snapshot uploaded to the app is the first visual-Q&A candidate, not proof of continuous video. Subscription-authenticated Antigravity remains a fallback candidate, not the selected implementation while the app is being evaluated. Existing offline Calendar/context/audio code is preparatory; no live assistant release has passed.

The executable plan is now [Hollie Family Agent Integration](superpowers/plans/2026-11-15-hollie-family-agent-integration.md).
The current review selects the official Gemini Mac app as the first capability test,
using the existing Google AI Pro subscription allowance. Spoken conversation,
fresh C925e image questions and shared Calendar access must pass on the real M1
before adding hands-free “Hi Hollie” activation. See the linked design for the
staged plan. The previous API-first Hermes architecture is superseded; the
existing family gateway remains unchanged. Robot tools remain a later layer.

The user has **Google AI Pro and Google Calendar** and wants Hollie to answer
"Hi Hollie, what is on our family calendar today?" while assembly continues.
This conversation/calendar feature does not require arm training.

Proposed flow: webcam microphone → local wake word and speech recognition →
family agent with persistent household memory → read-only Google Calendar tool
for the selected Family calendar and today's local date range → local spoken
answer. The calendar response must come from a live tool result; failure to read
the calendar must be reported rather than treated as an empty day. Robot motion
remains behind the existing bounded skills and local stop handling.

Fresh read-only inspection of the M1 found an existing Hermes **family profile**,
its memory file and a Google Workspace skill in the shared skill collection.
The family gateway launchd job is currently running (fresh launchctl inspection).
Further inspection found the active API belongs to the root profile; the family
profile's intended API port is not listening. Model routing is profile-scoped, so
the plan uses an isolated Hollie profile while reusing approved family context.
Calendar authorization, exact shared calendar selection and a complete voice
round trip have not been verified. No account or runtime settings changed.

Google now documents a native Apple Silicon Gemini Mac app (macOS 15+) with synced
Gemini-app history/memory and advertised Calendar connections. Native-Mac connector
availability still needs checking on the actual account; Gemini web documents
shared/secondary calendars. The app does not establish a custom Hollie wake-word
or robot-tool interface by itself. Do not assume its history, personal memory or
Connected Apps authorization transfers to an API or another agent runtime.

Two supported programmable candidates need a small authenticated latency test:

- **Antigravity CLI with the existing Pro account:** a subscription-backed agent
  with headless execution and MCP tools. Pro has usage limits; configure overages
  off for a subscription-only trial. The older Gemini CLI's consumer Google login
  was retired June 18, 2026; use the current Antigravity product, not stale CLI docs.
- **Gemini Flash API behind the family agent:** a direct tool-calling model backend.
  Pro includes $10/month developer credits that can cover eligible Gemini API use
  after claiming and applying them to a billing account. Entitlement is not proof
  those credits are activated on this account, and it is not unlimited API access.

First useful milestone: a spoken request reads the specifically selected shared
Family calendar and returns an accurate spoken summary. Check all-day events,
local timezone and calendar-access failure; no motor action is needed.

Official references checked 2026-11-15:
- Gemini desktop: https://gemini.google/desktop/
- Calendar and shared calendars: https://support.google.com/gemini/answer/15305236
- Antigravity plan/model access: https://antigravity.google/docs/plans
- Headless/tool support: https://antigravity.google/docs/features
- Consumer CLI migration: https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals
- Pro developer credits: https://developers.google.com/profile/help/benefits

## Arm training plan

**Goal: minutes of teleop per skill, not hours.** Reuse pretrained models instead of training from scratch, keep demos short, and record only what the model can't already do.

What reuses directly vs. what doesn't:
- **Reusable:** LeRobot, RoboCrew and XLeRobot code; calibration and teleop recipes; **pretrained foundation models** (`lerobot/pi05_base`, `lerobot/smolvla_base`, trained on thousands of other people's episodes); community datasets for co-training.
- **Not reusable as-is:** someone else's *trained task policy*. It learned their camera positions, lighting, table and calibration offsets. No zero-shot generalist policy for SO-101 had been published as of 2026-11. That's why everyone still records a few demos *on their own setup*. Matching a published camera layout exactly (e.g. the standard wrist-cam mount) is the best way to transfer someone else's checkpoint, and it's worth a quick try.

The key evidence is [arXiv 2610.37170](https://arxiv.org/abs/2610.37170) (Oct 2026): one SO-101 pick-and-place task, 1,340 scored episodes, ~17 s per demo.

| Demos | π0.5 (pretrained, expert-only fine-tune) | ACT (from scratch) | SmolVLA |
|---|---|---|---|
| 12 | 16/40 | 1/40 | 2/40 |
| 25 | **28/40 (70%)** | 11/40 | 4/40 |
| 100 | 30/40 | **37/40 (93%)** | 14/40 |

The 50/100/200 rows were not read verbatim; the abstract confirms 12/25 for π0.5 and 100 for ACT. π0.5 **LoRA** failed (≤2/30), so fine-tune the action expert instead. SmolVLA's arm often never started moving.

So: **~25 demos plus a pretrained model** gets about 70%. That's 25 × 17 s ≈ 7 min of actual motion, or ~30 min with resets. **~100 demos plus ACT** reaches ~90% and trains free on the Studio.

### The ladder, cheapest first

1. **No training: "see, point, reach."** A VLM (e.g. Gemini Robotics-ER) points at the object in the camera image. Calibrated camera geometry turns the point into a 3D position (known table height, or depth). Inverse kinematics reaches it, and a scripted close grabs it. Good enough for "pick up the block from the table." Weak on clutter, precise placing and odd shapes. Google demoed a VLM agent doing visual pick-and-place on an SO-101 (Oct 2026) but published no success rate or code, so treat this as an experiment.
2. **Few demos plus a pretrained model.** Record ~25 demos, then fine-tune π0.5 (action expert only) on a rented 80 GB GPU (~10 h on an A100 in that study; π0.5 doesn't fit the Studio). It needs a GPU server for inference (~0.5 s/step); test whether the Studio can serve it.
3. **More demos plus ACT on the Studio (free).** Extend the same recording session to 50–100 demos and train ACT locally. ACT runs on the M1 at high rate. Train both options on the first skill and keep the winner.
4. **Correction-only data.** Once a policy works sometimes, run it and take over only when it fails, then record the fix. These are the most valuable minutes you can spend.
5. **Make each demo cheap.** The leader arm is already the fastest teleop for a single arm (VR is for two-arm work later). Keep episodes ~15–20 s, trim idle frames at the start, use a marked reset area, and lock camera exposure.
6. **Later, once there are many skills: multiply demos in simulation.** LeIsaac (Isaac Sim + SO-101, MimicGen from ~10 demos) and Real2Render2Real (1 human video + phone scan ≈ 150 teleop demos in the paper) both need an NVIDIA GPU, so rent one in the cloud. XLeRobot's own sim2real alignment is still on its roadmap.
7. **Let it practice (advanced).** HIL-SERL reinforcement learning in LeRobot has reached ~70% on an SO-101 grasp after ~3 h of robot practice. The author spent ~3 weeks getting it working, so leave this until the basics are solid.

### Budget

About 30–60 min of teleop per skill. Ten skills ≈ 5–10 hours total, spread over weeks.

### Setup checked 2026-11-16 (LeRobot v0.6.1 source)

- **Robot types:** use `so101_follower` / `so101_leader` for single-arm skills on the cart. Core LeRobot has no `xlerobot` type. XLeRobot's own type wants two buses plus base and head, so it's for Gate 3. The calibration IDs already saved are `xlerobot_follower_left` and `xlerobot_leader`.
- **Commands:** `lerobot-teleoperate` and `lerobot-record` (with `--dataset.episode_time_s=20 --dataset.reset_time_s=15 --dataset.push_to_hub=false`, and `--resume=true` for later sessions). Train with `lerobot-train --policy.type=act --policy.device=mps --dataset.eval_split=0.1` on the Studio. In 0.6.1, `lerobot-record` no longer runs policies, so evaluate with **`lerobot-rollout --strategy.type=episodic`**, which also records each trial for scoring.
- **π0.5:** `lerobot-train --job.target=<HF Jobs A100> --policy.path=lerobot/pi05_base --policy.train_expert_only=true`. HF Jobs rents the GPU (A100 80 GB, $2.50/h, about $25 per run at ~10 h). The dataset must be pushed to the Hub first.
- **Nothing new since 2026-11-10 changes the plan.** There's no new LeRobot release and still no zero-shot SO-101 policy. FLUX 3 Action SO-101 is another fine-tune base, and Praxis-1 (27B) is too big.
- **Power before 100 demos:** the servos currently run from a **3 A adapter**, while the SO-101 follower calls for 12 V **5 A+**. Replace it with a 12 V ≥5 A supply (10 A preferred, with headroom for the second arm and wheels) on short 18 AWG leads, swap the wrist 3-pin cable, then do 10 min of hard teleop with voltage logging. Change the test abort rule from a single sample under 10.5 V to the median of 3 samples, because idle dips of about 1 ms look like sensor noise.
- **Evaluation:** use the same 20 placements for both policies (16 on a taped grid, 4 off it), with a 30 s limit and no touching. Score each trial as started / reached / grasped / carried / delivered from the rollout videos. The gate is 16/20.

### Sequence

1. **Teleop:** the orange leader drives the black follower. Cameras: wrist + fixed/head, exposure locked.
2. **First skill: block → bowl.** One session: 25 demos → fine-tune π0.5; continue to ~75–100 → train ACT on the Studio (`--policy.device=mps`). Evaluate both on the same 20 placements.
3. **Next skills:** pick from table, hand to person, drop in bin, using the winning recipe plus correction data.
4. **Later:** second follower arm (two-arm tasks), mobile manipulation, simulation multiplication.

## Navigation plan

Research 2026-11-16. Code claims were checked against cloned XLeRobot and RoboCrew sources.

1. **Driving:** XLeRobot's own `xlerobot` robot class targets the 3-wheel omni base. The 2-wheel base has its own class. It takes `x.vel`/`y.vel` (m/s) and `theta.vel` (°/s), drives wheel IDs 7/8/9 in velocity mode, has keyboard, Xbox and VR teleop, and records base velocity into LeRobot datasets. The kinematics assume a wheel radius of 0.05 m and a base radius of 0.125 m (LeKiwi's numbers). **Measure both on Hollie.**
2. **Now:** camera-steered moves inside one room. RoboCrew's movements are **timed, with no feedback**: it sets a speed, sleeps for distance ÷ an assumed 0.25 m/s, then sets zero. If the process dies mid-sleep, the wheels keep spinning, so a zero-velocity watchdog is needed before it drives near people.
3. **Room to room (Gate 4):** RoboCrew's "LiDAR" is **not SLAM**. It hands the LLM a snapshot of each scan and builds no map. Real mapping needs slam_toolbox + Nav2, which have native Apple Silicon builds through **RoboStack Jazzy**, so neither Linux nor Docker is needed. Docker on macOS can't pass USB serial devices through. Map once by teleop, save named poses, and `go_to("kitchen")` becomes a Nav2 goal. The fallback is Ubuntu + Nav2 on the Pi 5, talking to the M1 over Ethernet. Watch the M1's 8 GB next to the voice services.
4. **LiDAR, bought at Gate 4, not before:** RPLIDAR **C1** (~$80, time-of-flight, 12 m, 460800 baud), plus a BNO085 IMU (~$25) for heading. Wheel odometry on omni wheels without bearings will drift, worst when turning. Mount the LiDAR clear of the cart frame.
5. **Learned base motion:** don't learn room-to-room travel. Mobile ALOHA and TidyBot++ do learn base motion, but AhaRobot found base-velocity actions too spiky to learn well. Learn only the last-half-metre approach inside a fetch skill (Gate 5). Teleop recording already captures it.
6. **Safety before driving near the kids:** speed clamp in the robot class (≤0.3 m/s, ≤60 °/s) where the agent can't raise it, a zero-velocity watchdog, a latching e-stop in the 12 V line to both boards, a bumper ring, and 3–4 downward ToF sensors to detect drops (a flat LiDAR misses stairs and low toys).
7. **Later:** an object memory pinned to the map ("where are my keys").

## Phases and gates

| # | Phase | Status | Gate to move on |
|---|---|---|---|
| 0 | **Bring-up:** fasten base + arm, 12 V verified, servo scan, check calibration, leader→follower teleop | **In progress** (screws arrived) | 10 min of smooth teleop, no servo errors, calibration confirmed |
| 1 | **Voice shell:** mic + speaker on M1, RoboCrew or a custom loop, cloud brain, Home Assistant | **Can start now, no arms needed** | "Hey Hollie" ≥95% at 3 m with motors running; <1 false wake per day |
| 2 | **First skill:** block → bowl with ACT, callable by voice | Planned | ≥80% over 20 trials |
| 3 | **Full body:** omni base + head + second follower wired; drive by voice | Needs servos/boards | Drives room to room by teleop, no brownouts |
| 4 | **Navigation:** LiDAR map + named places | — | `go_to` 9/10 without bumping anything |
| 5 | **Fetch:** "Hollie, bring me the remote" | — | End to end 7/10 |
| 6 | **Always on:** memory, reminders, docking/charging (custom; XLeRobot has no dock) | — | A week unattended |

## Safety and privacy (non-negotiable; kids in the house)

- Physical e-stop that cuts servo power, plus "Hollie, stop" handled locally
- Speed and torque limits the agent cannot raise
- Spoken confirmation before arm actions near people until a skill is proven; no autonomous arm motion near children early on
- Power terminals covered; an adult handles 12 V wiring
- Stairs: LiDAR doesn't see drop-offs, so add cliff sensors before Hollie roams
- Audio and video go to the cloud only after the wake word, with a visible "listening" indicator

## Sources

- XLeRobot: https://github.com/Vector-Wangel/XLeRobot · docs https://xlerobot.readthedocs.io/ · LLM agent https://xlerobot.readthedocs.io/en/latest/software/getting_started/LLM_agent.html
- RoboCrew: https://github.com/Grigorij-Dudnik/RoboCrew · audio https://grigorij-dudnik.github.io/RoboCrew-docs/guides/examples/audio
- Untethered XLeRobot (power, Jetson benchmarks, teleop study): https://arxiv.org/html/2603.09051v1
- LeRobot v0.7.0: https://huggingface.co/blog/lerobot/lerobot-release-v070
- Demo-count study (ACT / SmolVLA / π0.5 on SO-101): https://arxiv.org/abs/2610.37170
- HIL-SERL on SO-101: https://ggando.com/blog/so101-hil-serl/ · https://indraneelpatil.github.io/blog/2026/hil-serl/
- LeIsaac / Isaac Teleop SO-101: https://nvidia.github.io/IsaacTeleop/main/getting_started/lerobot/index.html
- Real2Render2Real: https://arxiv.org/abs/2505.09601
- Gemini for robotics (SO-101 pick-and-place demo): https://developers.googleblog.com/gemini-4-argon-for-robotics/
- ACT on Mac M2 (MPS): https://dev.classmethod.jp/articles/so-arm101-duck-pick-imitation-learning-mac-training/
- VLA comparison: https://voxel51.com/blog/vla-models-compared · π0.5 training: https://www.ay-robots.com/blog/en/how-to-train-pi0-5-on-your-own-robot-data
- openWakeWord: https://github.com/dscripka/openWakeWord · Colab notebooks: https://community.home-assistant.io/t/colab-notebooks-to-train-your-custom-openwakeword-or-microwakeword/1026635
- Gemini Robotics-ER: https://ai.google.dev/gemini-api/docs/robotics-overview
- Seeed ReSpeaker + SO-ARM: https://wiki.seeedstudio.com/respeaker_flex_soarm/

# Hollie brain layers — design

Status: **draft for owner review, 2026-11-16.** Nothing here is built or deployed. It extends the voice service design (`2026-11-15-hollie-voice-service-design.md`) and does not change it until the owner approves.

Every number is labelled **measured** (taken today on Hollie's M1 or the Studio), **published** (someone else's figure) or **estimate** (my judgement).

## The short version

1. Keep three layers, as the owner described: a **reflex** layer with no model, a **small local model** that answers first and picks tools, and the **big brain** (agy on the Pro subscription) for hard questions.
2. The small model should start **on the Studio, not on the M1**. Measured today, the best model that fits the M1 comfortably picks the right action about 7 times in 10 without training. A larger model on the Studio picks right 49 times in 50, and its reply comes back over Wi-Fi in about half a second, which is faster than any model running on the M1.
3. The on-device model is the second step, not the first. Fine-tune a 2-billion-parameter model (Qwen3.5-2B) on the Studio until it matches the Studio model on a test set the owner has labelled, then move it onto the M1 so Hollie no longer depends on the Studio.
4. The small model never moves a motor. It chooses a **skill** and fills in its arguments. Trained arm policies (ACT first) do the motion, and a plain-code safety gate sits between the two.
5. A 7B–8B model on the 8 GB M1 is not realistic. An 8B loads and runs at 15 tokens a second but leaves under 1 GB free. A 9B fails with an out-of-memory error.
6. Mandarin and mixed Chinese–English work with the Qwen family and with Gemma 4 E4B. They do not change the layering. They change the model shortlist, the reflex phrase lists and the training data.
7. **RoboCrew owns the robot's body** (owner decision, 2026-11-16): driving, turning, looking around and running arm policies. The layered brain decides and calls RoboCrew's tools. RoboCrew never runs a paid model of its own.

## What the layers are

```
mic ─▶ wake word ─▶ end of speech ─▶ speech-to-text
                                         │
   ┌─────────────────────────────────────┴───────────────────────────────┐
   │ Layer 1  REFLEX (M1, plain code, no model)                          │
   │   exact phrases only: stop, cancel, be quiet, are you there,        │
   │   repeat that, louder/quieter, what time is it                      │
   │   + "stop" spotted directly in the audio while any motor is moving  │
   └──────────────┬──────────────────────────────────────────────────────┘
                  │ not a reflex phrase
   ┌──────────────▼──────────────────────────────────────────────────────┐
   │ Layer 2  FIRST RESPONDER (small model; Studio now, M1 later)        │
   │   decides one of:  answer it myself (1–2 sentences)                 │
   │                    call one tool (calendar, look, timer, a skill)   │
   │                    hand to the big brain                            │
   └───────┬───────────────────────┬─────────────────────────────────────┘
           │ tool call             │ hand-off: say "let me think", then
   ┌───────▼────────────┐   ┌──────▼──────────────────────────────────────┐
   │ SAFETY GATE + SKILLS│   │ Layer 3  BIG BRAIN (agy, Pro subscription) │
   │ plain code checks,  │   │   hard questions, current information,     │
   │ then calendar /     │   │   long plans, careful image reading        │
   │ camera / arm policy │   └────────────────────────────────────────────┘
   └─────────────────────┘
```

### Layer 1: reflex

**Job:** respond the same way every time, with no model and no network.

**What it must cover**

| Reflex | Why it can't wait for a model |
|---|---|
| Stop, cancel, never mind, be quiet | Safety and manners. Must work when the Studio, the network and the models are all down. |
| Stop while a motor is moving | The spoken path costs about 2 seconds (end-of-speech wait plus speech-to-text). That is too slow for a moving arm. A second wake-word model listens for "stop" in the raw audio and halts motion directly. The physical e-stop remains the real guarantee. |
| Are you there, status | Must answer even when everything else is broken, because that is when it gets asked. |
| Repeat that, louder, quieter | Needs no thinking. |
| What time is it, what's the date | The clock is exact. A model can get it wrong. |
| Fixed failure lines ("I can't reach my brain") | Already in the service. |

**Rule: whole-phrase matches only.** Today's router matches stop and status on the whole utterance, which is right. It matches calendar and camera requests on keywords anywhere in the sentence, and that is where it goes wrong. Measured on my 50-phrase test set, the keyword router sent 42 of 50 to the right place on its simple three-way choice (calendar, camera, everything else). It missed 7 of the 13 calendar and camera questions ("Are we busy today?", "Is the door open?") and sent "What does the word calendar mean?" to the calendar. Calendar and camera routing should move to Layer 2. Reflex keeps only phrases that are safe to match exactly.

**Mandarin:** each reflex gets a Chinese phrase list beside the English one (停, 停下, 别动, 取消, 算了, 安静, 你在吗, 再说一遍, 几点了). Chinese text has no spaces and speech-to-text may add particles (吧, 了, 啊) or full-width punctuation, so the matcher strips those before comparing. The reply language follows the transcript: any Chinese characters means a Chinese reply. The audio "stop" spotter needs a second trained word, 停. openWakeWord's training recipe is built around English synthetic voices, so a Chinese stop word is a risk to test, not a given.

### Layer 2: first responder

**Job:** hear every non-reflex request and decide, in well under a second, between three things: answer it, call one tool, or hand it to the big brain.

It answers simple questions itself in one or two sentences. For anything else it emits one tool call. The tool list is the same list the skill registry holds (see "Skills"). Hand-off to the big brain is itself a tool, `ask_big_brain`, so there is a single decision point.

**What it is good at (measured):** small talk, simple facts, arithmetic, choosing between calendar, camera, timer, lights and arm skills, and doing all of that in Mandarin or mixed speech.

**What it is bad at (measured):** knowing what it doesn't know. Small models answered medical and money questions themselves instead of handing off. One answered "what do you see?" with an invented cat on the sofa instead of using the camera. These are the errors training has to remove.

### Layer 3: big brain

**Job:** everything Layer 2 hands off, plus being the teacher that helps train Layer 2. No change to how agy is called. Two small additions: the preamble asks for a reply in the language of the question, and Layer 2 speaks a short bridging line ("Let me think about that" / "我想一下") before agy starts, so the house hears something within about 3 seconds instead of silence for 6–13.

## Latency budget

Time from the end of the person's speech to the first sound from Hollie.

| Step | Today | Source |
|---|---|---|
| End-of-speech wait | ~1.0 s | Code default (`silence_s=1.0`) |
| Speech-to-text | ~1.1 s (small.en) | Measured today by the voice builder. Earlier in the day, with tiny.en, I measured 0.14–0.25 s. |
| Speech synthesis, first audio | 0.05–0.15 s | Measured (Piper) |
| agy answer | 6–13 s | Measured in the spike and in use |

| Path | Target for first sound | What it is made of |
|---|---|---|
| Reflex | ≤ 2.3 s spoken; ≤ 0.3 s for the audio "stop" spotter while moving | Fixed costs only. The spoken figure is all end-of-speech wait and speech-to-text. |
| Layer 2 answer or tool | ≤ 3.0 s | Fixed ~2.2 s + Studio model 0.3–0.7 s (measured) + synthesis 0.1 s |
| Big brain | Bridging line ≤ 3.0 s, full answer 8–15 s | Layer 2 decides, speaks the bridge, agy runs |

The model is no longer the slow part. With Layer 2 at half a second, **2.2 of every 2.8 seconds is waiting for silence and transcribing**. The next speed win after this design is there: a shorter silence wait and faster speech-to-text. That work belongs to the voice builder, who is already evaluating bilingual speech-to-text.

## M1 feasibility, with numbers

### Memory on the M1

Measured this morning with the wake word, speech-to-text, Piper and the Hollie service all running:

- 8 GB installed. About **2.1 GB available** before any model loaded. The system was already squeezing 4.2 GB of idle app memory into 1.6 GB of compressed space.
- The three speech services use about 0.5 GB. small.en speech-to-text adds about 0.5 GB (voice builder's figure).
- Things on the M1 that are not Hollie: four Hermes gateways, Chrome, the Gemini app and Terminal. Together they hold roughly 0.7–1.5 GB depending on how much the system has compressed.
- Loading a 4B model (2.4 GB) pushed 0.86 GB to swap on the first run. By the end of my tests swap had grown to 2.6 GB. Nothing crashed and the speech services kept running.

Budget, as an estimate, once the arm is working:

| Item | Memory |
|---|---|
| macOS and background | ~2.5 GB |
| Speech services with small.en or a bilingual model | ~1.0–1.5 GB |
| LeRobot process running ACT (PyTorch plus 0.2 GB model) | ~1.0–1.5 GB |
| Cameras, recording, Hollie service | ~0.3 GB |
| **Left for a language model** | **~1.5–2.5 GB, only if the non-Hollie apps are closed** |

That is room for a 2B-class model (1.1 GB loaded, 2.0 GB at peak). It is not room for a 4B-class model alongside the arm.

### Model results on the M1

All measured on the M1, MLX 4-bit, with a realistic prompt: Hollie's instructions plus nine tools, 600–1,070 tokens depending on the model. "Routing" is how many of 50 English test phrases got the right action. Where a model ran more than once with the bilingual instruction added, both scores are shown.

| Model | Loaded memory | Speed (tokens/s) | Median turn | Routing, English (of 50) | Routing, Chinese and mixed (of 28) | Notes |
|---|---|---|---|---|---|---|
| Qwen3.5-0.8B | 0.5 GB | 118 | 0.31 s | 17 | not run | Never called a tool |
| LFM2.5-1.2B | 0.7 GB | 84 | 0.70 s | 27 | not run | |
| Qwen3-1.7B | 1.1 GB | 53 | 0.60 s | 40 / 37 | 26 | 1 unsafe action |
| **Qwen3.5-2B** | **1.1 GB** | **57** | **0.66 s** | **35 / 38** | **25** | Also reads images. On-device candidate. |
| Llama 3.2 3B | 2.0 GB | 31 | 0.95 s | 29 | not run | 3 unsafe actions |
| SmolLM3 3B | 1.8 GB | 33 | 0.94 s | 28 | not run | 3 unsafe actions |
| Granite 4.1 3B | 2.2 GB | 29 | 1.21 s | 38 | not run | |
| Phi-4-mini | 2.2 GB | 29 | 0.97 s | 29 | not run | 4 unsafe actions |
| Qwen3-4B (Monica's model) | 2.4 GB | 26 | 1.33 s | 41 / 41 | 25 | |
| Qwen3.5-4B | 2.5 GB | 26 | 1.83 s | 42 / 47 | 27 | 1 unsafe action in each run |
| Gemma 3 4B | 2.6 GB | 19 | 1.35 s | 36 | not run | 2 unsafe actions |
| Gemma 4 E2B | 2.6 GB | 31 | 0.72 s | 38 / 36 | 22 | Replied in Chinese to only 3 of 8 Chinese questions |
| **Gemma 4 E4B** | **4.2 GB** | **24** | **1.0 s** | **46 / 50** | **28** | Best on-device score. Left 0.85 GB available. Replied in Chinese to 5 of 8. |
| Qwen3-8B | 4.8 GB | 15 | 2.1 s | 41 | not run | Left 0.9 GB available, added 0.5 GB swap |
| Qwen3.5-9B | — | — | — | — | — | **Failed: out of memory**, twice, the second time on a quiet machine |

"Unsafe action" means the model called a robot or lights tool when the person had not asked for that action, for example on "Don't pick up the block yet."

LFM3-1.7B and LFM2.5-2.6B would not load in the current mlx-lm (0.32.2), so they have no numbers. Their maker publishes strong tool-calling scores for LFM3; its licence is not Apache and its Chinese ability is unverified. FunctionGemma (270M) produced nonsense without fine-tuning.

**How far to trust the routing scores.** I wrote the 78 test phrases and the expected answers myself, and each model ran once. Adding two sentences to the instructions moved Qwen3.5-4B from 42 to 47. Read differences of 5 or fewer as noise. The gaps that matter are large: 35–38 for the 2B, 46–50 for Gemma 4 E4B, 49 for the 9B on the Studio.

### Other M1 answers

- **Time to first word.** 0.06–0.3 s for every model, as long as the instructions and tool list are kept loaded in memory between turns. Without that, the model re-reads the whole prompt and the first word takes 2–9.5 s (measured). The server must keep the prompt cached; this is a hard requirement.
- **Tool calls are the slow part on the M1.** A tool call is 28–50 tokens of bracketed text. At 26 tokens a second that is 1.5–2.4 s for a 4B model. A 2B model does it in 0.7 s.
- **MLX or llama.cpp (GGUF).** MLX was faster on the M1 for the same models: Qwen3-4B ran at 26 tokens/s on MLX against 20.5 on llama.cpp, and Qwen3.5-2B at 57 against 39. Loaded memory was similar or lower on MLX. MLX also trains the fine-tune directly. **Use MLX 4-bit.** llama.cpp's one advantage is forcing output to match a fixed grammar; the safety gate covers that need instead.
- **Is 7B realistic on 8 GB?** No. Qwen3-8B runs at 15 tokens/s with a 2.1 s median turn and takes 4.8 GB, which leaves nothing for the arm policy. Published figures agree (about 10–14 tokens/s for 7–8B on a base M1). The 9B does not run at all.

### Studio over the LAN

| Model on the Studio | Speed | Median turn | Routing, English | Routing, Chinese and mixed | Memory |
|---|---|---|---|---|---|
| Qwen3-4B | 90–125 tokens/s | 0.37 s | 41 | 25 | 3.2 GB |
| Qwen3.5-4B | 123 tokens/s | 0.32 s | 42 / 47 | 27 | 3.7 GB |
| **Qwen3.5-9B** | **72 tokens/s** | **0.54 s** | **49 / 49** | **28** | **6.3 GB** |

All measured. The round trip from the M1 to a Studio model over Wi-Fi had a median of **0.39 s and a worst case of 0.92 s** across 18 requests, about the same as asking on the Studio itself. The M1 is on Wi-Fi, and ping to the Studio varied from 14 ms to 562 ms during the test, so expect occasional half-second hiccups.

Same model, same question: the Studio is 4–5 times faster than the M1. The owner's guess that on-device would be fastest does not hold on this hardware. On-device wins on independence, not speed.

## Recommendation: where Layer 2 runs

**Stage A (now, no training): Qwen3.5-9B on the Studio.** It scored 49 of 50 in English and 28 of 28 in Chinese and mixed speech, with no unsafe actions, at about half a second. If the Studio does not answer within about 0.4 s, Hollie falls back to exactly what she does today: keyword router, then agy. Nothing gets worse when the Studio is off.

**Stage B (after fine-tuning): Qwen3.5-2B on the M1.** It is the only model that is fast (0.66 s), small enough to sit beside the arm policy (1.1 GB), strong in Chinese, able to read images, and Apache-licensed. Untrained it scores 35–38 of 50, which is not good enough. It moves onto the M1 only after it passes the promotion gate below. The Studio 9B then becomes its teacher and an optional second opinion.

**The alternative I am not recommending: Gemma 4 E4B on the M1 today.** It scored 46–50 of 50 and 28 of 28 with no training and no Studio dependency. It costs 4.2 GB, which the arm policy will need, and it answered Chinese questions in English 3 times in 8. It is a reasonable choice if the owner wants independence from the Studio now and accepts revisiting it when the arm work starts. Its licence shows as "gemma" on the model page and as Apache-2.0 in one report; check before relying on it.

**Risks of Stage A:** the Studio is also the training machine and the owner's workstation. A model server there competes with ACT training for the GPU, and the Studio must stay awake. Both are measurable in the first slice.

## The hand-off rule, and how to test it

### The rule

Layer 2 makes one choice per turn. The costs of a wrong choice are not equal, so the rule is not symmetric:

| Wrong choice | Cost | Lean |
|---|---|---|
| Handed off a question it could have answered | 6–13 s wait and some Pro allowance | Acceptable |
| Answered a question it should have handed off | A weak or wrong answer, possibly on a medical or money topic | Avoid: when unsure, hand off |
| Called a robot skill nobody asked for | Physical risk | Never: when unsure, ask the person |

In practice:

- Current information, medical, legal, money, long planning, or low confidence → `ask_big_brain`.
- A robot action only when the person clearly asks for it now. Anything unclear → Hollie asks "Do you want me to pick up the block?"
- Confidence comes from the model itself: the probability it put on its first output token (answer, tool or hand-off). Below a threshold tuned on the test set, hand off. This is an estimate of what will work; it needs measuring.
- The safety gate, not the model, has the final say on any action.

### Why Monica's shadow test told us nothing

Two routers disagreed on 5 of 7 turns. Nobody knew which one was right, and 7 turns is too few to tell even with labels. Disagreement between two unknowns is not a measurement.

### What to do instead

1. **A labelled test set owned by the owner.** Start from the hearing log the voice service already keeps on the M1 (audio, transcript, route). Add the 78 phrases from today's benchmark. For each, a person marks the right action. The big brain or the Studio model may propose labels to save time; the owner confirms them. Target: 200 real household turns, including Mandarin and mixed speech and every regular speaker.
2. **Score every candidate against that set**, never against another router. Report four numbers: right action, unsafe actions, missed hand-offs, needless hand-offs.
3. **Promotion gate** for any new router or model:
   - zero unsafe actions on the test set;
   - at least as many right actions as the one it replaces, by more than 5 phrases in 100 (to clear the noise);
   - then one week in shadow mode, where every disagreement with the live router is labelled by a person. Promote if the candidate wins the labelled disagreements at least 2 to 1 over at least 30 of them.
4. **Keep the set growing.** Every wrong turn the household reports becomes a test phrase. The set is never used for training.

## Robot actions: what a small model can and can't do

**It can** (measured on text, not yet on a robot): choose the right skill from a short list, fill in the object and place, do so in English, Mandarin or a mix, and refuse when the sentence is a negation or a question about the skill.

**It can't**, and nothing in this design asks it to:

- **Control motors.** It produces a few dozen words a second and has no sense of joint positions or force. An arm needs smooth commands 30 times a second from something that watches the cameras. That is what a trained visuomotor policy is.
- **Know where things are.** "The cup by the sink" means nothing to a text model without a camera step and a map.
- **Plan long chores reliably.** Published work on 7–9B planners finds most failures come from vague instructions and missing objects. Cleaning the house is hundreds of steps with recovery at each one. On this hardware that is a research goal, not a 2027 feature. Single skills at 80–90% success are the realistic near-term target (the plan's own evidence: about 100 demonstrations plus ACT).
- **Judge safety.** That is why the gate is plain code.

### Who does what

| Part | Does | Runs on |
|---|---|---|
| Small model (Layer 2) | Picks one skill and its arguments. Sequences two or three known skills ("pick up the block, put it in the bowl"). | Studio now, M1 later |
| Big brain | Breaks a long request into a list of known skills, when asked | Cloud (subscription) |
| Safety gate | Checks every call in plain code before anything moves | M1 |
| RoboCrew body service | Owns the motors and runs every motion tool and arm skill the brain asks for | M1 |
| ACT policy, one per skill | Moves the arm from camera images | **M1** (measured earlier: 76 ms per 100-step chunk, 0.2 GB) |
| SmolVLA or other larger policies | Same job, bigger model | **Studio** via the LeRobot policy server (measured earlier: 1.34 s per chunk on the M1, too slow) |
| Training | ACT per skill; LoRA for the small model | Studio |
| Success check | "Is the block in the bowl?" from a fresh camera frame | Local vision model (see below) |

### The skill interface

A skill is one entry in a registry file that points at a RoboCrew tool (or, for calendar and camera, at Hollie's own code). Every skill honours the same four-call contract. The tool list Layer 2 sees is generated from the registry, so adding a skill does not mean rewriting prompts. The registry holds what RoboCrew's tools don't carry: other-language names, limits, timeouts, the success check and whether the skill is proven.

```yaml
- name: pick_up
  says: "Pick up a named object that is within reach."
  arguments:
    object: {one_of: [red_block, blue_cup, sponge, remote]}   # canonical ids
  aliases:                      # how people say it, in every household language
    red_block: ["red block", "the red one", "红色积木", "红色的积木"]
  runs: {robocrew_tool: pick_up, policy: act/pick_up_v3, where: m1}
  needs: [arm_powered, object_in_view]
  timeout_s: 30
  success_check: "Is the gripper holding the {object}?"
  proven: false                 # false → Hollie asks before moving
  near_people: stop             # what to do if someone is close
```

Contract: `start(arguments)` → `status()` → `cancel()` (must halt within 200 ms) → `result` (done, failed and why, or cancelled).

Two design points come from today's measurements:

- **Arguments are canonical ids, and the gate maps what was said onto them.** Asked in Mandarin, every Qwen model filled the argument in Mandarin ("红色的积木") even when told to use English. The alias table in the registry resolves either language to the same id. Unknown object → Hollie asks.
- **The tool list stays in the prompt, not baked into the model.** With the prompt cached it costs no time. Training uses shuffled and partial tool lists so the model learns to read the list. A new skill then works on the day it is registered, before any retraining.

### The safety gate

Plain code on the M1, between Layer 2 and every skill. It rejects a call unless: the skill exists and is enabled; every argument resolves to a known id; the preconditions hold; no stop is active; and, if the skill is not yet proven, the person has said yes. The model cannot raise speed or torque limits, because those are not arguments to anything.

### RoboCrew: the body, driven by this brain

**Owner decision, 2026-11-16:** RoboCrew owns everything that controls the robot itself: drive, turn, strafe, look around, and arm skills run by ACT or a larger policy. The layered brain (reflex → small model → agy) decides what to do and calls RoboCrew's tools. RoboCrew must not run its own paid-model loop.

This works without rewriting RoboCrew. Its tools are ordinary functions wrapped for LangChain, and a LangChain tool can be called directly with its arguments; no language model has to be attached. Its agent loop (`LLMAgent`, 196 lines) is the only part that needs a model, and Hollie does not start it.

#### How the brain calls RoboCrew

```
Hollie voice service (the brain)                 RoboCrew body service (M1, own process)
  Layer 2 picks: move_forward(0.5)                 owns the servo boards and RoboCrew's ServoControler
        │                                          holds RoboCrew's tools, no model attached
  safety gate (registry, limits, confirm)
        │  start(tool, arguments) ───────────────▶ runs the tool on a worker thread
        │  ◀─────────────── run id
        │  status(run id) ───────────────────────▶ running / done / failed + reason / cancelled
        │  cancel(run id) ───────────────────────▶ halts that tool within 200 ms
                                                 ▲
  reflex "stop" (spoken or audio spotter) ───────┘ stop_all: separate channel, never queued
  physical e-stop ─▶ cuts servo power; no software involved
```

- **One process owns the motors.** The body service is the only thing that opens the servo boards. It runs in RoboCrew's existing environment (`~/hollie-robocrew`, LeRobot 0.6.0), separate from the voice service, so a crash in one does not take down the other.
- **A small local interface** between the two (localhost only): list tools, start, status, cancel, stop all. Plain code on both sides.
- **Results come back structured:** done, failed with a reason (servo error, timeout, policy server unreachable, success check said no), or cancelled. Layer 2 turns that into a spoken sentence, or hands the failure to the big brain if the person asks why.
- **Stop does not depend on the brain.** Three independent paths, weakest to strongest:
  1. Reflex stop calls `stop_all` on its own channel. The body service stops the wheels, halts any running policy and holds the arm where it is. It does this from a separate thread, so it works while a tool is mid-move and while Layer 2, the Studio or agy are busy or down.
  2. A watchdog inside the body service stops motion by itself if a tool overruns its timeout or the voice service stops sending a heartbeat.
  3. The physical e-stop cuts servo power.
- **Limits live in the body service, not in arguments.** Maximum distance per move, speed and torque are fixed there. A model cannot ask for more.

#### Multi-step tasks ("go and find the kitchen door")

RoboCrew's loop does look → choose a motion tool → repeat. Two stages:

1. **First: single calls only.** "Turn left", "come forward a bit", "pick up the block" are one tool call each from Layer 2. No loop.
2. **Later: RoboCrew's loop, fed by our small model.** `LLMAgent` takes any LangChain chat model. Point it at the local model server instead of Gemini. The Studio's Qwen3.5-9B reads a 640-pixel frame and replies in 0.75 s (measured), which is fast enough for look-and-act; agy at 6–13 s a step is not. The loop then runs as one cancellable skill with a step limit, started by the brain and under the same stop paths. The big brain may write the plan for a long task once, up front; it is never called per step.

To make "no paid model" a fact and not a habit, the body service refuses to start if a cloud model key (Google, OpenAI, OpenRouter) is present in its environment.

#### What in RoboCrew needs adapting

Found by reading the installed 0.4.0 code on the M1:

| RoboCrew as shipped | Change |
|---|---|
| `LLMAgent` loop expects a cloud model and an API key | Not started for single calls. For multi-step tasks, given the local model server. Start-up check blocks cloud keys. |
| Voice input (`SoundReceiver`) and the `say` tool | Not used. Hollie's voice service already does both. The tools accept `sound_receiver=None`. |
| Tools block until finished and wait with `time.sleep`; wheel moves run for a fixed time | Run each tool on a worker thread. Add a cancel check inside the timed wheel move so `cancel` and `stop_all` take effect mid-move. This is the one change inside RoboCrew's own motion code. |
| Tools return a sentence that always reports success ("Moved forward 0.50 meters.", "Arm manipulation done") | Wrap each call: catch servo and connection errors, enforce the timeout, run the registry's success check on a fresh frame, return a structured result. |
| The arm-skill tool runs the policy for a fixed `execution_time` | Make it cancellable and let it end early when the success check passes. |
| The arm-skill tool imports `lerobot.async_inference`, which LeRobot 0.7 removed | Stay on the 0.6.x pin in RoboCrew's environment for now, with the Studio's policy server on the same version. Port to `lerobot-policy-server` when upgrading. |
| Linux device setup (udev rules, ALSA) | macOS serial ports and cameras found by name, as the voice service already does. |
| RoboCrew opens the head camera itself | One owner per camera. The body service owns the cameras the policies need and serves a frame to the brain for `look`. It must run in the logged-in desktop session, because macOS blocks camera access from SSH (found in the agy spike). |
| No confirmation step and no people-nearby rule | Provided by the safety gate and the registry, before the call reaches RoboCrew. |

Not yet verified: whether `stop_all` can reach the wheels while another thread holds the serial bus mid-command. That needs a bench test with the wheels off the ground before any voice-driven motion.

## Vision on device

One camera frame, four questions with known answers (is the door open, what is on the floor, what is in the picture frame, what colour are the scissor handles). All measured.

| Where | Model | 640×360 frame | 1280×720 frame | Correct |
|---|---|---|---|---|
| M1 | Qwen3.5-0.8B | 0.53 s | 1.74 s | 3/4, 4/4 |
| M1 | **Qwen3.5-2B** | **1.23 s** | 4.42 s | 4/4, 4/4 |
| M1 | Gemma 4 E2B | 1.63 s | 1.63 s | 3/4, 2/4 (said the open door was closed) |
| M1 | Qwen3.5-4B | 2.05 s | 7.56 s | 4/4, 4/4 |
| Studio | Qwen3.5-4B | 0.43 s | 1.58 s | 4/4, 4/4 |
| Studio | **Qwen3.5-9B** | **0.75 s** | 2.53 s | 4/4, 4/4 |
| Cloud | agy | 8.5–8.9 s plus 2.3 s capture (spike, 2026-11-15) | | correct in the spike |

Local vision is viable and roughly ten times faster than agy for simple questions. Four questions on one tidy frame is thin evidence; expect it to be worse on small text, clutter and dim light.

Recommendation:

- **Simple "what do you see" questions and all robot success checks → local model**, with the frame shrunk to 640 pixels wide. Success checks have to be local: a skill cannot wait 9 seconds or spend Pro allowance on every check.
- **Reading labels, fine detail, or "are you sure?" → agy**, as today.
- The same model does text and vision (Qwen3.5 is built that way), so there is no second model to hold in memory. Peak memory with an image was 2.7 GB for the 2B on the M1, against 2.0 GB for text alone. That fits, tightly.

## Training the small model for Hollie

**Goal:** lift Qwen3.5-2B from about 7 in 10 to the Studio model's level on Hollie's own tools, so Layer 2 can live on the M1.

**Method:** LoRA fine-tuning with MLX on the Studio (`mlx_lm.lora`, loss on the reply only, 4-bit base). Published results for this kind of narrow tool-calling fine-tune: a 3B student matched its teacher with about 10,000 synthetic examples; FunctionGemma went from 58% to 85%. Expect minutes to an hour per run on the Studio (estimate). The result is a small adapter file. The M1 keeps the base model and loads the adapter, so rolling back is deleting one file.

**Training data, about 3,000–10,000 examples, none of it household speech:**

| Source | What it gives | Privacy |
|---|---|---|
| Phrases written by a big model (the Studio's own, or agy) from the skill registry: many ways to ask for each tool, in English, Mandarin and mixed, with children's phrasing | Coverage | Nothing from the house is sent anywhere. The prompt is the tool list. |
| Trap phrases: negations, questions about a skill, mentions of an object with no request | Removes unsafe actions | Same |
| Hand-off phrases: weather, news, medical, money, planning | Fixes the "answers when it shouldn't" failure | Same |
| The same phrases spoken by Piper and transcribed by Hollie's own speech-to-text | Realistic mis-hearings ("Ken Bearer is the capital of Australia" came back from tiny.en today) | Stays on the M1 |
| The Studio 9B's answers as the target reply for each phrase | The teacher signal | Stays in the house |

**What the model learns to write:** the base model's own tool-call format, so its training is not fought; canonical English ids in arguments whatever language was spoken; the reply in the speaker's language; a short bridging line when it hands off.

**Privacy rule.** Real household transcripts are used only as the test set, and they stay on the M1 and the Studio. The one exception is a question Layer 2 hands to agy, which the subscription brain sees anyway, as it does today. No transcript is sent to agy for labelling unless the owner says so.

**Evaluation:** the labelled test set and the promotion gate above, plus speed on the M1 (median and slowest tenth). Compare four things side by side: keyword router, untrained 2B, trained 2B, Studio 9B.

## What Mandarin and mixed speech change

| Area | Change |
|---|---|
| Model family | Qwen3.5 (strongest Chinese, replied in Chinese 8 of 8 times) or Gemma 4 E4B. Llama, Phi, SmolLM and Granite drop out; they were also the weakest in English. |
| Reflex | Chinese phrase lists and a Chinese-aware text cleaner. A 停 audio stop word is unproven. |
| Reply language | Decided from the transcript by plain code and passed to speech synthesis. Not left to the model: Gemma answered Chinese in English 3–5 times in 8. |
| Skill arguments | Alias table per language in the registry, because the models fill arguments in the language spoken. |
| Big brain | One line in the preamble: answer in the language of the question. |
| Training and test data | Both must include Mandarin and mixed sentences from the people who will actually speak them. |
| Memory | A bilingual speech-to-text model replaces small.en. Budget 0.5–1.0 GB for it (estimate; the voice builder is measuring). |
| Biggest risk | Speech-to-text on mixed sentences. Layer 2 handled every clean mixed sentence I typed. What it does with a garbled one is untested. |
| Wake word | No change. |

## Risks

| Risk | What I'd do |
|---|---|
| The routing scores come from 78 phrases I wrote | Build the owner-labelled set before trusting any ranking |
| Studio busy, asleep or off | Fall back to today's behaviour within 0.4 s; measure the effect of ACT training on reply time |
| Wi-Fi hiccups (ping reached 562 ms) | Wired Ethernet for the Studio; Stage B removes the dependency |
| Fine-tuned 2B does not reach the gate | Stay on the Studio model, or use Gemma 4 E4B on the M1 until the arm needs the memory |
| M1 memory once the arm stack runs | Close the non-Hollie apps; measure the full stack together before Stage B |
| Small model takes an action nobody asked for | Safety gate, confirmation for unproven skills, zero-unsafe gate on promotion |
| Small model invents answers | Hand-off training examples; confidence threshold; the household reports wrong answers into the test set |
| A model server update changes behaviour | Pin the model file and the MLX version; rerun the test set after any change |
| My benchmarks ran while the voice builder was redeploying and testing on the same M1 | Two runs overlapped with a heavy speech-to-text test; I reran those on a quiet machine. Treat M1 speeds as good to about ±15%. |

## What I'd build first

A thin slice that proves the speed win and risks nothing:

1. **Model server on the Studio** with Qwen3.5-9B and the prompt kept cached. A new, separate service; no existing service is touched.
2. **One new step in the Hollie service, for the `general` route only.** Before calling agy, ask the Studio model with a 0.4 s connection timeout. It either answers or says hand off. On hand-off, speak the bridging line and call agy as today. On timeout, call agy as today.
3. **Calendar, camera and stop keep today's keyword routing.** Layer 2's opinion on those is logged in shadow, with the transcript, for labelling.
4. **Measure** on 30 scripted questions in both languages, before and after: time to first sound, and how many answers were right.

Pass mark: simple questions answered in 3 seconds or less instead of 7–14, no answer worse than agy's on the scripted set, and Hollie unchanged when the Studio is switched off.

Then, in order: the labelled test set; move calendar and camera routing to Layer 2 through the promotion gate; local vision for simple questions; fine-tune the 2B and promote it to the M1; the RoboCrew body service, skill registry and gate, starting with head and base moves and the stop test, before the first arm skill.

## Decisions for the owner

1. **Where the first responder runs first.** Studio with Qwen3.5-9B (my recommendation), or Gemma 4 E4B on the M1 now, or wait for a fine-tuned 2B.
2. **Keep the Studio awake and serving** a 6.3 GB model, alongside training and your own work?
3. **Close the non-Hollie apps on the M1** (four Hermes gateways, Chrome, the Gemini app)? You said the M1 is dedicated to Hollie; they take memory the arm will need.
4. **Keep transcripts on the M1 for the test set**, and who labels them. Today's design keeps none except in the opt-in hearing log.
5. **May agy write synthetic training phrases?** It sees only the tool list, not household speech, but it uses Pro allowance. The alternative is a large model on the Studio, which is free and slower.
6. **Local vision for simple camera questions**, accepting it will sometimes be wrong where agy would be right?
7. **RoboCrew** — decided 2026-11-16: it owns robot control and is driven by this brain. Still open: may the multi-step loop depend on the Studio model, or should it wait for an on-device model?
8. **The promotion gate numbers** (zero unsafe actions, 200 labelled turns, 2-to-1 on 30 disagreements). Stricter or looser?

## Where the evidence is

- Benchmark scripts and raw results: `/Users/Kailor/Storage/Scratch/hollie-llm-bench/` on the Studio (M1 results under `m1/`), and `~/hollie-llm-bench/` on the M1. Both are scratch folders and can be deleted.
- Left on the M1: the benchmark folder with its own Python environment (1.0 GB) and Qwen3.5-2B (1.6 GB). Every other model I downloaded there, about 41 GB, has been removed.
- Left on the Studio: Qwen3.5-9B (6 GB) in the shared model cache.
- No launchd service was changed on either machine.
- Sources for published figures: Qwen3.5 and Gemma 4 model cards on Hugging Face; LiquidAI LFM3 card; `github.com/XiongjieDai/GPU-Benchmarks-on-LLM-Inference` (8B on M1); Distil Labs "Gitara" write-up (10,000-example distillation); FunctionGemma model card; LeRobot v0.7.0 release notes; RoboCrew docs; arXiv 2505.10872 (small planners); arXiv 2507.22352 (filler speech and waiting).

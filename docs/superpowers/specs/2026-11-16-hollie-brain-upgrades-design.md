# Hollie brain upgrades: self-knowledge, conversation context, camera on demand

Approved by the owner on 2026-11-16 ("ok go") after the session review of real turns. Short design (small change).

## Why

Real turns on 2026-11-16 showed three failures, none of them a model limit:

- She offered things she cannot do ("Would you like me to check around the house?", talked about a live arm-camera feed).
  Neither brain is told what Hollie is or can do.
- Follow-ups now arrive without the wake word (15 s window), but the fast Studio model sees each question alone.
- "Who just entered my room?" went to Gemini with no picture. The fast model has a `look` tool, but Hollie treats it as
  a plain hand-off.

## Goals

1. **Self-knowledge (system prompt).** One true description of Hollie's body and abilities, sent to both brains. It says
   what she can do (answer, web search through Gemini, one timer, read the family calendar, look through the head
   camera) and what she cannot yet do (move, drive, turn her head, use the arm or its camera, see other rooms or live
   video, control devices, remember between conversations). When asked for something she can't do, she says so in one
   sentence and offers what she can.
2. **Conversation context.** Hollie keeps the last 3 spoken exchanges. While a follow-up is live (`follow_up_s`, 30 s
   since the last answer) they go to the fast model as prior chat turns and to Gemini as a short "Earlier in this
   conversation" note (Gemini's own conversation id only covers answers Gemini gave).
3. **Camera on demand.** When the fast model calls `look`, Hollie takes a head-camera photo and asks Gemini with it, the
   same path as a keyword "what do you see" question, with the bridge line first. The fast model's instructions say to
   use `look` for anything about what or who is in front of her right now.
4. **Evals.** A small set of real questions (from the 2026-11-16 turns plus the 30-question set) with the expected
   decision, runnable against the live Studio model, scored before and after.

## Non-goals

Fine-tuning; household memory; Home Assistant; robot motion; changing the wake word.

## Anti-goals

- No claim of an ability Hollie does not have. The self-description is updated when her abilities change.
- No slower answers: the prompt grows by a few hundred tokens; first-sound time must stay about the same.
- History never outlives the follow-up window (no long-term memory by the back door).

## Approaches considered

- **Chosen: shared self-description + history in prompts + honour `look`.** Smallest change, uses the existing tools.
- Keyword routing for "who / anyone / came in" to the vision route. Rejected: brittle, and the fast model already makes
  this call.
- Fine-tune the fast model. Rejected for now (no measured, persistent failure yet; see the session discussion).

## Builder's calls

- The self-description lives in one module (`persona.py`) used by both prompts.
- History is recorded for every spoken reply (any route), not only brain answers.
- Evals score the fast model's decision (`answer`, `ask_big_brain`, `look`, `get_calendar`) and, for answers, banned
  phrases. Gemini is not part of the eval run (it spends the Pro allowance).

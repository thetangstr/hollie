# Hollie controls the house through Home Assistant (first slice)

Approved by the owner on 2026-11-16 ("sounds good"). Short design (small change).

## Why

Home Assistant on the Synology (`http://192.168.86.180:8123`, version 2026.7.1) already controls the house. Letting Hollie
pass spoken house commands to it is the cheapest big jump in usefulness, and works before the arms do.

## Decisions (owner)

- **Option A:** Hollie forwards house commands to Home Assistant's built-in conversation agent
  (`conversation.home_assistant`, local, free) and speaks its reply. The "Bluey" agent is not used.
- **Allowed:** the 13 lights, the hallway thermostat, TVs and speakers (play, pause, volume), the robot vacuum.
- **Off:** garage door, both alarm panels, locks, security-camera switches, oven settings, scripts.
- Token: a long-lived token saved by the owner to `~/hollie-assistant/secrets/ha-token` on the M1 (0600). Never in the
  repo, the chat or a log.

## Design

- **Two layers of safety.** (1) In Home Assistant, only the allowed devices are exposed to Assist (the owner sets this
  in Settings → Voice assistants → Expose). (2) Hollie refuses any request that mentions the garage, an alarm, a lock,
  a door, a camera, security or the oven, before anything is sent.
- **Routing.** The fast Studio model gets a `control_home` tool (no arguments; the whole utterance is forwarded). The
  self-description says she can control lights, the thermostat, TVs and speakers, and the vacuum, and not the garage,
  alarms, locks or cameras.
- **Client.** `POST /api/conversation/process` with `{"text", "language": "en", "agent_id":
  "conversation.home_assistant"}`, 5 s timeout. Hollie speaks `response.speech.plain.speech`. Unreachable or failed:
  "I can't reach the house controls right now."
- **Config.** `ha_url` (empty = off). Off or no token: she says house control isn't set up.

## Non-goals

Reading sensors ("is anything on downstairs?") through Hollie's own tools; scripts; voice confirmation for risky
devices; speaker identification.

## Builder's calls

- House commands are allowed on follow-up turns too (lights and media are low-risk; the blocked list applies always).
- The blocked-word check is deliberately broad (any "door", "camera"): a refusal costs a repeat, a wrong action costs more.

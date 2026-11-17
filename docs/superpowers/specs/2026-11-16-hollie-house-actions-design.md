# Hollie understands house commands herself (option B)

Approved by the owner on 2026-11-16 ("go with B, rooms start stop dock for now"). Replaces the pass-through in
`2026-11-16-hollie-home-assistant-design.md` as the main path; the pass-through stays as the fallback.

## Why

Home Assistant's built-in assistant is a sentence-pattern matcher, not a model: "is the office light on" fails because
no pattern matches "Office Main Lights", and it cannot clean chosen vacuum rooms at all. The fast Studio model already
understands loose phrasing; it lacks the list of devices. Give it the list and let Hollie call Home Assistant's
actions directly.

## Design

- **Catalog.** Hollie reads from Home Assistant (`/api/states`, plus `roborock.get_maps` for vacuum rooms) only the
  allowed kinds: `light`, `climate`, `media_player`, `vacuum`. Names that match the blocked words (garage, alarm, lock,
  door, camera, security, oven) are left out, so they cannot be targeted. Refreshed at start and every 10 minutes;
  a failed refresh keeps the last catalog.
- **Tool.** The fast model's `control_home` tool takes `action` (turn_on, turn_off, dim, set_temperature, play, pause,
  volume, start, stop, dock, clean_rooms, status), `devices` (names from the catalog, as an enum), `rooms` (vacuum
  rooms, as an enum) and `value` (percent or degrees).
- **Check, then act.** Hollie validates the action against each device's kind and the value range (dim 1–100,
  volume 0–100, thermostat 50–85 °F), then calls `POST /api/services/<domain>/<service>`. Vacuum rooms use
  `vacuum.send_command` with `app_segment_clean` and the room ids. A request that doesn't check out makes no call.
- **Speaking.** Hollie confirms in her own words ("Turned off the Office Main Lights.", "Cleaning the Kitchen and the
  Living room."). Status questions are answered from live states ("The Hallway Thermostat is set to 70 degrees; it's
  68 now.", "These lights are on: …").
- **Fallback.** No catalog yet, or the model gave no arguments: the utterance goes to the built-in assistant as before.
- **Blocked words** are still checked on the utterance before anything is sent.

## Non-goals

Suction and mop settings, scripts, scenes, colours, the garage, alarms, locks, cameras, the oven.

## Builder's calls

- Several entities with the same name (for example two "Hallway speaker" entries) are all acted on together.
- "Oven / microwave Light" is left out with the oven: the blocked word is "oven", and a split rule isn't worth it.
- Real device and room names never go into committed files; the eval reads a local snapshot that git ignores.

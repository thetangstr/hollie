# Hollie: a backup brain that is known to work (short design)

Approved by the owner on 2026-12-14 ("ok").

## Why
Hollie's answering model (Qwen4-35B-A3B in LM Studio on the owner's M1 Max MacBook Pro, 192.168.86.57, behind the
:18080 proxy) is a laptop: it can sleep or leave. The backup, Gemini through Antigravity (`agy`, the owner's
subscription), was signed out on the Mini on 2026-12-14 and nothing reported it, so the backup silently did not exist.

## Goals
1. When the MacBook is unreachable, questions go to Gemini at once, without the 2.5 s wait on a dead server first;
   she returns to the MacBook by herself when it comes back.
2. A broken brain is never silent: a periodic harmless test question to each brain; a failure shows as a red banner on
   the dashboard and is said once the next time she is woken.
3. On the backup she is honest: Gemini answers questions but has no house tools; asked to change the house, she says
   the house controls are offline right now. Fast paths (stop, timer, status) keep working.

## Non-goals
- House control on the backup (would need a Gemini API key, not the subscription; later).
- Signing Antigravity in: the owner does that (`~/.local/bin/agy` on the Mini).
- Moving answering onto the Mini.

## Approaches
- **Health probe plus routing (chosen):** a background probe of the MacBook every 30 s, and an hourly test question to
  both brains. The existing StudioWatch fallback path is reused; the probe only removes the wait when the MacBook is
  known down.
- Per-turn only (status quo): every turn waits 2.5 s on a dead server, and a signed-out backup goes unnoticed.
- A second local model on the Mini as backup: ruled out, the M1 has 8 GB and the owner chose the MacBook model.

## Acceptance checks (written first, must fail on the starting revision)
- MacBook refusing connections, and MacBook hanging: a question reaches the cloud answer without the wait, and the
  bridge line is said at once.
- Probe recovery: once the MacBook answers again, questions go to it again.
- A failing hourly check (either brain) produces a dashboard error and one spoken notice at the next wake, not repeated.
- Live: the hourly check's own result for both brains, read from the dashboard after deploy.

## Left to the builder
Probe interval and timeouts, the exact notice wording (English and Mandarin), where the health state lives.

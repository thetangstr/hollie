# Hollie live conversation update — 2026-11-21

Activated nine allowlisted Python modules on the M1 at 14:14 PST. Source was implemented in the existing isolated `codex/hollie-conversation-20261120` worktree, reviewed, then integrated into the original checkout after checking every original file against the saved baseline. Existing unrelated workspace changes were preserved. No packages were added.

## Behavior now running

- Local Whisper decodes 15-second chunks with 0.5-second overlap while speech continues. Only assembled VAD-segment transcripts reach conversation/tools; internal partial chunks do not authorize actions.
- A single explanation can run up to 300 seconds. Short completed questions have a 0.8-second minimum pause; turns longer than 15 seconds get a 3-second minimum thinking pause. Incomplete turns have a 6-second silence fallback. Final transcription has a finite 30-second budget.
- Keep up to 24 recent whole exchanges plus bounded historical notes (2,400 characters), within a 40,000-byte history budget. Notes include bounded source excerpts because model summaries can forget early facts. Current/recent corrections override historical excerpts.
- Existing local Studio model generates summaries when responsive. Timeout or network failure uses deterministic local notes and backs off summary requests for 60 seconds. Conversation expires after 15 minutes idle; cloud session identity resets with it. This is not persistent family memory.
- Both normal requests and SDK upstream tool-result continuations pass history/request-size checks. An oversized mandatory exchange gets spoken feedback rather than a silently rejected HTTP request.

## Evidence and limits

Actual M1/Pipecat 1.15 activated-source regression suite: **274 tests passed in 61.46 seconds**, with actual model assets and no skips. Compilation and diff checks passed. Independent SDK review found and verified the upstream continuation fix.

Accelerated replay of clean, synthesized PCM through the actual local MLX decoder and chunk worker (not a room microphone/VAD acceptance test):

| Fixture | Checkpoints retained | Maximum chunk decode | Final chunk decode |
| --- | --- | --- | --- |
| English, 300 seconds | 3/3 | 1.20 seconds | 0.85 seconds |
| Mandarin, 180 seconds | 2/3 | 1.43 seconds | 0.70 seconds |
| Mixed language, 180 seconds | 1/3 | 1.36 seconds | 0.59 seconds |

All three produced one assembled transcript without processing errors, with decoding occurring before speech ended. Mandarin/mixed checkpoint misses are unresolved speech-recognition accuracy gaps. These results do not establish ChatGPT/Gemini Live parity or reliable noisy-room performance. Generated audio was held in memory; no microphone recordings or speaker playback were used by these checks.

A separate synthetic 30-exchange text test retained all four initial facts (pangolin, Momo, Cedar Gate, purple). It exercised bounded fallback notes because the local summarizer exceeded its deadline; total test time after backoff was 5.34 seconds. A slower model-summary probe exposed forgetting, which prompted the source-anchor regression/fix. This does not prove unlimited conversation recall.

Startup receipt: service PID 3584, fresh audio age 0.01 seconds, zero overflows, wake connected, seven prepared voice lines, matching live source hashes and no startup errors. Human hearing and conversation acceptance remain unverified. Proactive calendar reminders and robot wrist calibration were not activated by this update.

## Files and rollback

Production modules: `stt.py`, `turns.py`, `settings.py`, `wake_gate.py`, `guards.py`, `conversation_memory.py`, `bot.py`, `directed.py`, `slow.py` under `software/hollie_pipecat/`.

M1 evidence: `~/hollie-pipecat/checks/live-conversation-20261121/`, including deployment manifest, activation receipts, full test logs and benchmark JSON. `live-before-update/` contains the eight previous modules; `conversation_memory.py` was new. Rollback requires restoring those backups, removing only that newly introduced module, and restarting `com.hollie.pipecat`. No Git commit or publication was made.

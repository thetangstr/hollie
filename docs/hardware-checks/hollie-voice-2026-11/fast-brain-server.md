# Fast-brain model server on the Studio (2026-11-16)

**Service:** launchd `com.kailor.hollie-fastbrain`.
- It runs `mlx_lm.server` 0.32.2 with Qwen3.5-9B MLX 4-bit, thinking off, `--max-tokens 160`, on port 18080.
- Install script: `software/studio/install.sh`.
- It lives on the Studio's internal disk (`~/Library/Application Support/hollie-fastbrain`, 5.6 GB model plus venv) because macOS blocks launchd agents from reading the external SSD (`PermissionError: Operation not permitted` on the venv).
- The Studio's `pmset` sleep setting is 0.

**Reaching it from the M1.** Each address was timed with curl:

| Address | Result |
|---|---|
| `192.168.86.46` | 0.08 s |
| `mac-studio.local` (mDNS) | 0.31 s |
| `Mac-Studio.local` | 1.25 s |
| Tailscale name | failed |

Python on the M1 couldn't resolve `Mac-Studio.local`. By IP it got `No route to host`, which is macOS Local Network privacy (curl is exempt). The Hollie LaunchAgent's Python needs the owner to click Allow once on the M1's Local Network prompt. Until then, every request fails fast and Hollie uses agy as today.

**Latency from the M1.** Measured with curl, 10 questions, after one warm-up request:

| | |
|---|---|
| Warm-up request (cold prompt cache) | 5.31 s |
| Median | **0.82 s** |
| Worst | **1.29 s** |
| Plain answers | 0.42–0.87 s (one cooking answer 1.29 s) |
| `ask_big_brain` hand-offs | 1.08–1.09 s |

The model handed off weather, medicine and trip planning. It answered the capital of Australia, spider legs, 7×8, a joke and the Pride and Prejudice author itself, all correctly.

**Pass:** median < 1.0 s and worst < 2.5 s.

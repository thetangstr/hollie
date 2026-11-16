# Antigravity CLI spike — M1, 2026-11-15 (throwaway)

Purpose: decide whether Antigravity CLI (`agy`) on the owner's Google AI Pro plan can be Hollie's headless answer engine. Owner approved the spike.

## Install
- `curl -fsSL https://antigravity.google/cli/install.sh` read before running (sha256 62966c07…e5042). Installs `~/.local/bin/agy`, strips quarantine, appends a PATH line to `~/.zshrc` and `~/.zprofile` (backups in `~/hollie-assistant/agy-spike/*.before`).
- Version 1.5.9. `codesign --verify --strict` OK; Developer ID Application: Google LLC (EQHXZ8M8AV). spctl "not an app" is expected for a bare CLI. Self-updates in background.
- Sign-in: owner, via `ssh -t … agy` link-and-code flow. Credentials in Keychain; headless calls over SSH then work.

## Results (all calls passed `--settings` with `useG1Credits:false`)
| Check | Result |
|---|---|
| Usage display (`agy -p /usage`) | Gemini 5-hour and weekly limits shown, 100% remaining |
| Text Q (gemini-3.8-flash-low) ×2 | Correct; 5.6 s wall (≈2.4 s model, ≈3 s process start); ≈8.7k input tokens per call (agent prompt overhead) |
| Text Q (gemini-4-argon-low) | Correct; 14.1 s wall |
| Synthetic image (ZEBRA 47, red circle) ×2 | Correct both times; ≈8.5 s wall |
| Real C925e frame (desktop-launched capture) | Correct scene description; capture 2.3 s + answer 8.9 s |
| Write/command attempt under deny rules | Blocked; no files written |

## Findings that shape the design
- `toolPermission: strict` ignores allow rules → image reads fail. Working profile: `request-review` + `allow read_file(<workdir>/)` + deny `write_file(*)`, `command(*)`, `unsandboxed(*)`, `read_url(*)`, `execute_url(*)`, `download_url(*)`, `mcp(*)`.
- A denied tool still returns `status: SUCCESS` with an empty `response` → the router must treat empty responses as failure.
- `agy` rewrites settings.json and drops default-valued keys (`useG1Credits:false` disappeared) → pass settings per call with `--settings`.
- Camera capture over SSH hangs (macOS camera privacy), like the earlier zero-PCM mic capture → the Hollie service must run in the logged-in GUI session (LaunchAgent) and be granted camera/mic there.
- Not tested: calendar, follow-up context (`--conversation`), quota exhaustion behavior, long-run reliability, terms review beyond the Additional Terms (no clause found restricting non-coding or scripted use).

Test frame deleted after the run; no images or credentials stored in the repo.

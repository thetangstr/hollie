# Hollie Live Conversation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Support five-minute explanations and longer continuous conversations on the existing local speech and Studio model hardware.

**Architecture:** Bounded background STT chunks assemble final VAD-segment transcripts. Patient turn-stop timing and bounded rolling notes preserve the conversation without giving partial text or historical notes action authority.

**Tech Stack:** Existing Python3.14 / Pipecat1.15 / MLX Whisper / Kokoro / local MLX Studio HTTP service; no new packages.

**Spec:** docs/superpowers/specs/2026-11-21-hollie-live-conversation.md

## Global Constraints

- Preserve dirty checkout; implement in verified existing isolated worktree.
- No new dependencies, raw household recordings or home/robot actions during tests.
- Chunk15 seconds; cap300 seconds; normal min silence0.8s; long minimum3s after15s; incomplete fallback6s; finite STTwait30s.
- Summary untrusted historical data, bounded and conversation-only; idle expiry honored.
- Production activation uses allowlisted files and rollback backups.

## Review Focus

- Early chunk finalization, empty tails and cancellation must not lose/duplicate words or answer stale speech.
- Continued speaking during slow decode and pause timers must not trigger a partial reply.
- Summary failures or malicious old utterances must not grant home/tool permission.
- Multibyte Mandarin context must respect byte budget and keep complete tool exchanges.
- Startup/live source parity and human hearing acceptance must be separated.

## Task1: Incremental local transcription

- [x] Write failing queued audio/lifecycle/overlap tests, run red against installed runtime in isolated source.
- [x] Implement bounded chunk processing and VAD-segment assembly in stt.py; consume new settings from parent.
- [x] Verify cancellation, resumed speech, decoder error, short/empty tail and first/final anchors; independent task review.

## Task2: Rolling history

- [x] Write failing eviction/summary/idle/UTF8/authority regressions.
- [x] Implement injected summary callback and bounded historical-note fallback in guards.py; expose summary+recent to cloud/classifier.
- [x] Verify failure/idle/tool-exchange boundaries and independent task review.

## Task3: Patient turns and integration (parent)

- [x] Add failing minimum-pause/resumption/stop/cap tests.
- [x] Add settings, patient turn-stop strategy, local summary factory, bot wiring; preserve immediate stop/wake.
- [x] Run targeted tests, five-minute STT fixtures and 20+turn local-model recall; measure latency and memory bounds. Mandarin/mixed accuracy acceptance remains partial; see result report.

## Task4: Verify and activate

- [x] Full Pipecat suite and compile/diff checks; independent whole-change review; fix important findings.
- [x] Integrate minimal session delta into original checkout after SHA drift check.
- [x] Back up/hash-check live source, activate allowlisted files, restart and verify audio/wake/warmup; retain rollback/receipt.
- [x] Report verified functionality, measurements and remaining human acceptance limits.

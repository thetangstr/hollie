# Speech-to-text side-by-side on the M1 (2026-11-16)

**Setup.** 20 household questions were played from the Mac Studio speakers (volume 95, about 1–2 m away) in two macOS voices, Karen and Samantha. They were recorded through the C925e mic on the M1 at input volume 1.0. The Daniel take was discarded because VAD found only 10 of its 20 segments.
- Engine: faster-whisper 1.2.1, int8, CPU, beam 5. Measured on the M1 with the voice service running.
- Tool: `software/tools/stt_compare.py`.
- Scores only; transcripts were not kept.

| Model | WER (40 clips) | Median latency | p90 latency | Peak RSS (cumulative) |
|---|---|---|---|---|
| tiny.en (before) | 0.107 | 0.16 s | 0.19 s | 425 MB |
| base.en | 0.093 | 0.37 s | 0.42 s | 671 MB |
| **small.en (chosen)** | **0.053** | 1.06 s | 1.12 s | 926 MB |
| distil-small.en | 0.077 | 0.87 s | 0.89 s | 926 MB |

**Tuning small.en.**
- 8 threads was slower (p90 1.67 s).
- Beam 1 gave the same WER: median 0.82 s, but p90 1.20 s.
- Kept: 4 threads, beam 5.

**Live captures through the service.** Three post-wake captures that tiny.en got wrong ("Once the capital of Australia", "I'll find a way to the moon") were all transcribed exactly by base.en, small.en and distil-small.en.

**Decision.** small.en. It misses the plan's p90 ≤ 1.0 s by 0.12 s. That's accepted because the answer step takes 6–13 s, and a misheard question gives a wrong answer. The service plist was backed up to `~/voice-stack/com.smart-home.whisper.plist.before-small-en`.
- After the switch, live check: "How far away is the moon?" and "How long should I boil an egg?" were both transcribed exactly.

**Still hard for every model.**
- "Hollie" is heard as "Holly". The router should accept both.
- Short words ("cats", "sky") are lost in room echo. A far-field mic would help.

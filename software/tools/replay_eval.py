"""Offline replay evaluation for Hollie on Pipecat (Tasks 2-6).

Usage: python -m tools.replay_eval <session-dir> [--url http://127.0.0.1:18081]
Replays each clip in labels.jsonl (with optional side-by-side speaker reference WAV) through echo cancellation,
the wake/follow-up/cap rules, Silero VAD + Smart Turn v3, Whisper STT, stop-word interruption, and the follow-up gate,
then checks totals against the switch targets.
"""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import wave

import numpy as np
from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams, VADState

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hollie_assistant.service_config import ServiceSettings  # noqa: E402
from hollie_pipecat.directed import judge, studio_classifier  # noqa: E402
from hollie_pipecat.echo import EchoCanceller, Reference  # noqa: E402
from hollie_pipecat.settings import PipecatSettings  # noqa: E402
from hollie_pipecat.stt import summarize  # noqa: E402
from hollie_pipecat.turns import is_stop, vad_params  # noqa: E402

RATE = 16000
STEP_SAMPLES = 512  # 32 ms: exact Silero VAD frame size at 16 kHz
STEP_BYTES = STEP_SAMPLES * 2
END_TOLERANCE_S = 0.5


def _read_pcm(path):
    with wave.open(str(path), 'rb') as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2, f'expected 16k mono int16: {path}'
        return w.readframes(w.getnframes())


def _default_transcribe(model):
    def transcribe(pcm_bytes):
        import mlx_whisper
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        chunk = mlx_whisper.transcribe(samples, path_or_hf_repo=model, temperature=0.0, language=None)
        return summarize(chunk)
    return transcribe


async def _cancel_echo(mic_pcm, spk_pcm, delay_ms=0):
    ref = Reference()
    aec = EchoCanceller(ref, delay_ms=delay_ms)
    await aec.start(RATE)
    out = bytearray()
    block = 320  # 10 ms at 16 kHz mono int16
    for i in range(0, len(mic_pcm), block):
        ref.write(spk_pcm[i:i + block] if i < len(spk_pcm) else b'\x00' * block)
        out += await aec.filter(mic_pcm[i:i + block])
    await aec.stop()
    return bytes(out)


async def replay_clip(entry, session_dir, settings, *, transcribe, classify, detect_wake=lambda chunk: False):
    mic_pcm = _read_pcm(session_dir / entry['clip'])
    if entry.get('speaker_clip') and settings.echo_cancel:
        spk_path = session_dir / entry['speaker_clip']
        if spk_path.exists():
            mic_pcm = await _cancel_echo(mic_pcm, _read_pcm(spk_path), delay_ms=settings.aec_delay_ms)

    vad = SileroVADAnalyzer(params=vad_params(settings))
    vad.set_sample_rate(RATE)
    turn = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=settings.turn_fallback_s))
    turn.set_sample_rate(RATE)

    bot_speaking = bool(entry.get('bot_speaking', False))
    follow_up = bool(entry.get('follow_up', False))
    speaking = False
    turn_started_s = None
    turn_end_s = None
    interrupt_at = None
    pre_buf = bytearray()
    seg_buf = bytearray()
    segments = []  # (end_s, pcm_bytes)

    try:
        for off in range(0, len(mic_pcm) - STEP_BYTES + 1, STEP_BYTES):
            chunk = mic_pcm[off:off + STEP_BYTES]
            t = (off + STEP_BYTES) / (RATE * 2)

            if detect_wake(chunk):
                follow_up = False
                if bot_speaking and interrupt_at is None:
                    interrupt_at = round(t, 2)
                    break

            if turn_started_s is not None and (t - turn_started_s) > settings.turn_cap_s:
                chunk = bytes(STEP_BYTES)

            st = await vad.analyze_audio(chunk)
            if st == VADState.SPEAKING and not speaking:
                speaking = True
                if turn_started_s is None:
                    turn_started_s = t
                turn.update_vad_start_secs(vad.params.start_secs)
                seg_buf = bytearray(pre_buf)

            if speaking:
                seg_buf += chunk
            else:
                pre_buf += chunk
                if len(pre_buf) > RATE * 2:  # 1 s rolling pre-speech buffer, matching SegmentedSTTService
                    del pre_buf[:len(pre_buf) - RATE * 2]

            eot_inline = turn.append_audio(chunk, speaking)

            if st == VADState.QUIET and speaking:
                speaking = False
                segments.append((round(t, 2), bytes(seg_buf) + bytes(RATE)))  # +0.5 s trailing silence
                seg_buf.clear()
                pre_buf.clear()
                if not bot_speaking:
                    eot, _ = await turn.analyze_end_of_turn()
                    if eot == EndOfTurnState.COMPLETE:
                        turn_end_s = round(t, 2)
                        break
            elif not bot_speaking and eot_inline == EndOfTurnState.COMPLETE:
                turn_end_s = round(t, 2)
                break

        if speaking and seg_buf:
            end_t = round(len(mic_pcm) / (RATE * 2), 2)
            segments.append((end_t, bytes(seg_buf) + bytes(RATE)))
    finally:
        await vad.cleanup()
        await turn.cleanup()

    texts, nsps, alps = [], [], []
    for seg_end_s, pcm_seg in segments:
        text, _lang, nsp, alp = transcribe(pcm_seg)
        if text.strip():
            texts.append(text.strip())
            if nsp is not None:
                nsps.append(nsp)
            if alp is not None:
                alps.append(alp)
            if bot_speaking and is_stop(text) and interrupt_at is None:
                interrupt_at = seg_end_s
                break

    transcript = ' '.join(texts).strip()
    nsp = max(nsps) if nsps else None
    alp = (sum(alps) / len(alps)) if alps else None

    if bot_speaking:
        verdict = 'interrupt' if interrupt_at is not None else 'ignored'
    else:
        prev = tuple(entry['previous']) if entry.get('previous') else None
        verdict = judge(transcript, follow_up, nsp, alp, prev, classify)

    q_end = entry.get('question_end_s')
    for_hollie = bool(entry.get('for_hollie', True))
    want_intr = entry.get('interrupt_at_s')

    cut_off = bool(
        for_hollie and q_end is not None and (turn_end_s is None or turn_end_s < float(q_end) - END_TOLERANCE_S)
    )
    interrupt_heard = interrupt_at is not None
    verdict_miss = False
    if want_intr is not None:
        verdict_miss = not interrupt_heard
    elif not bot_speaking:
        if for_hollie and verdict == 'silent':
            verdict_miss = True
        elif not for_hollie and verdict == 'answer':
            verdict_miss = True

    return {
        'clip': entry['clip'],
        'follow_up': follow_up,
        'bot_speaking': bot_speaking,
        'for_hollie': for_hollie,
        'labelled_end_s': q_end,
        'turn_end_s': turn_end_s,
        'cut_off': cut_off,
        'transcript': transcript,
        'verdict': verdict,
        'verdict_miss': verdict_miss,
        'labelled_interrupt_s': want_intr,
        'interrupt_heard': interrupt_heard,
        'interrupt_at_s': interrupt_at,
    }


async def evaluate_session(session_dir, *, settings=None, transcribe=None, classify=None, detect_wake=None):
    session_dir = Path(session_dir)
    settings = settings or PipecatSettings(base=ServiceSettings())
    transcribe = transcribe or _default_transcribe(settings.stt_model)
    classify = classify or studio_classifier(
        settings.base.fast_brain_url or 'http://127.0.0.1:18081', settings.base.fast_brain_token)
    detect_wake = detect_wake or (lambda chunk: False)

    labels = [json.loads(l) for l in (session_dir / 'labels.jsonl').read_text().splitlines() if l.strip()]
    clips = [await replay_clip(e, session_dir, settings, transcribe=transcribe, classify=classify,
                               detect_wake=detect_wake) for e in labels]

    cut_offs = sum(1 for c in clips if c['cut_off'])
    bg = [c for c in clips if c['follow_up'] and not c['for_hollie'] and not c['bot_speaking']]
    bg_silent = sum(1 for c in bg if c['verdict'] == 'silent')
    bg_misses = sum(1 for c in bg if c['verdict'] == 'answer')
    bg_rate = (bg_silent / len(bg)) if bg else 1.0

    owner = [c for c in clips if c['for_hollie'] and not c['bot_speaking'] and c['labelled_interrupt_s'] is None]
    owner_silenced = sum(1 for c in owner if c['verdict'] == 'silent')

    intrs = [c for c in clips if c['labelled_interrupt_s'] is not None]
    intrs_heard = sum(1 for c in intrs if c['interrupt_heard'])

    targets_met = (
        cut_offs == 0
        and bg_rate >= 0.5
        and owner_silenced == 0
        and intrs_heard == len(intrs)
    )
    summary = {
        'total_clips': len(clips),
        'cut_offs': cut_offs,
        'background_total': len(bg),
        'background_silent': bg_silent,
        'background_misses': bg_misses,
        'background_silent_rate': round(bg_rate, 3),
        'owner_questions': len(owner),
        'owner_silenced': owner_silenced,
        'interrupts_total': len(intrs),
        'interrupts_heard': intrs_heard,
        'targets_met': targets_met,
    }
    return {'clips': clips, 'summary': summary}


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('session_dir', type=Path)
    p.add_argument('--url', default='http://127.0.0.1:18081')
    args = p.parse_args(argv)
    settings = PipecatSettings(base=ServiceSettings(fast_brain_url=args.url))
    report = asyncio.run(evaluate_session(args.session_dir, settings=settings))
    for c in report['clips']:
        status = 'MISS' if (c['cut_off'] or c['verdict_miss']) else 'OK  '
        print(f"{status} {c['clip']}: end={c['turn_end_s']} (want {c['labelled_end_s']}) "
              f"verdict={c['verdict']} intr={c['interrupt_heard']} text={c['transcript']!r}")
    s = report['summary']
    print(f"Summary: cut_offs={s['cut_offs']} bg_silent={s['background_silent']}/{s['background_total']} "
          f"owner_silenced={s['owner_silenced']}/{s['owner_questions']} "
          f"interrupts={s['interrupts_heard']}/{s['interrupts_total']} targets_met={s['targets_met']}")


if __name__ == '__main__':
    main()

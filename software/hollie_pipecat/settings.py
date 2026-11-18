"""Settings for the Pipecat service: the shared config.json plus its own "pipecat" section."""
from dataclasses import dataclass, fields
import json
from pathlib import Path

from hollie_assistant.config import ConfigError
from hollie_assistant.service_config import ServiceSettings


@dataclass
class PipecatSettings:
    base: ServiceSettings
    vad_stop_s: float = 0.25        # a short silence asks Smart Turn whether the person is done
    turn_fallback_s: float = 3.0    # Smart Turn said "not done": end anyway after this much silence
    turn_cap_s: float = 30.0        # longest single turn
    stt_model: str = 'mlx-community/whisper-small-mlx'  # measured 2026-11-17: RTF 0.18 on the M1, multilingual
    voice_en: str = ''              # empty: the base voice
    voice_zh: str = 'zf_xiaobei'
    echo_cancel: bool = True        # off only to compare (barge-in needs it)
    aec_delay_ms: int = 0           # speaker-to-mic delay hint for echo cancellation, measured on the M1
    studio_wait_s: float = 4.0      # no words or tool call from the Studio by then: the cloud answers (p90 was 2.1 s)

    def __post_init__(self):
        self.voice_en = self.voice_en or self.base.voice

    def validate(self):
        if not 0.1 <= self.vad_stop_s <= 1: raise ConfigError('pipecat.vad_stop_s must be 0.1..1.')
        if not 1 <= self.turn_fallback_s <= 10: raise ConfigError('pipecat.turn_fallback_s must be 1..10.')
        if not 10 <= self.turn_cap_s <= 120: raise ConfigError('pipecat.turn_cap_s must be 10..120.')
        if not self.stt_model: raise ConfigError('pipecat.stt_model must be set.')
        if not 1 <= self.studio_wait_s <= 10: raise ConfigError('pipecat.studio_wait_s must be 1..10.')
        if not 0 <= self.aec_delay_ms <= 500: raise ConfigError('pipecat.aec_delay_ms must be 0..500.')
        return self

    @classmethod
    def load(cls, path, extra=None):
        """config.json (shared with the old service), its "pipecat" section, and optionally a separate pipecat.json
        (used while the old service, which rejects unknown keys, is still installed)."""
        data = json.loads(Path(path).read_text())
        own = data.pop('pipecat', {})
        if extra is not None and Path(extra).exists():
            own = {**own, **json.loads(Path(extra).read_text())}
        known = {f.name for f in fields(cls)} - {'base'}
        if set(own) - known: raise ConfigError('Unknown pipecat fields: ' + ', '.join(sorted(set(own) - known)))
        return cls(base=ServiceSettings.from_dict(data), **own).validate()

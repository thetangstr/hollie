"""Settings for the Pipecat service: the shared config.json plus its own "pipecat" section."""
from dataclasses import dataclass, field, fields
import json
from pathlib import Path
import re

from hollie_assistant.config import ConfigError
from hollie_assistant.service_config import ServiceSettings


@dataclass
class PipecatSettings:
    base: ServiceSettings
    vad_stop_s: float = 0.25        # a short silence asks Smart Turn whether the person is done
    vad_gain: float = 5.0           # the speech detector hears the mic boosted: a person across the room was missed
    turn_fallback_s: float = 6.0    # Smart Turn said "not done": end anyway after this much silence
    stt_wait_s: float = 30.0        # budget for the latest local transcript after speech ends
    stt_chunk_s: float = 15.0       # decode while speech continues; assembled segments only reach tools
    stt_overlap_s: float = 0.5      # audio context across chunk boundaries
    turn_min_silence_s: float = 0.8
    turn_long_silence_s: float = 3.0
    turn_long_after_s: float = 15.0
    turn_text_done_s: float = 1.2   # Smart Turn unsure, but Whisper's final text is a finished sentence: end after this
    turn_cap_s: float = 300.0       # allow a deliberate explanation, not just a short command
    follow_up_listen_s: float = 45.0  # hands-free replies; a base setting of zero still disables them
    history_keep: int = 24
    history_idle_s: float = 900.0   # conversation inactivity, independent of microphone follow-up window
    history_max_chars: int = 24000
    history_max_bytes: int = 40000
    history_summary_chars: int = 2400
    stream_wait_s: float = 10.0     # recover if an answer stalls after its first text chunk
    stt_model: str = 'mlx-community/whisper-small-mlx'  # measured 2026-11-17: RTF 0.18 on the M1, multilingual
    stt_prompt: str = ''            # optional spelling hints for local names
    voice_en: str = ''              # empty: the base voice
    voice_zh: str = 'zf_xiaobei'
    echo_cancel: bool = True        # off only to compare (barge-in needs it)
    aec_delay_ms: int = 0           # speaker-to-mic delay hint for echo cancellation, measured on the M1
    studio_wait_s: float = 4.0      # no words or tool call from the Studio by then: the cloud answers (p90 was 2.1 s)
    dashboard_host: str = '127.0.0.1'  # localhost only for privacy; set dashboard_port=0 to disable
    dashboard_port: int = 8765
    roborock_vacuum: str = ''  # explicit binding to the HA guarded area dispatcher
    roborock_areas: dict = field(default_factory=dict)  # owner label -> canonical dispatcher key
    retired_vacuums: list = field(default_factory=list)

    def __post_init__(self):
        self.voice_en = self.voice_en or self.base.voice

    def validate(self):
        if (not isinstance(self.retired_vacuums, list)
                or any(not isinstance(v, str) or not re.fullmatch(r'vacuum\.[a-z0-9_]+', v)
                       for v in self.retired_vacuums)):
            raise ConfigError('pipecat.retired_vacuums must be a list of vacuum entity IDs.')
        if (not isinstance(self.roborock_vacuum, str)
                or (self.roborock_vacuum and not re.fullmatch(r'vacuum\.[a-z0-9_]+', self.roborock_vacuum))):
            raise ConfigError('pipecat.roborock_vacuum must be a vacuum entity ID.')
        if (not isinstance(self.roborock_areas, dict)
                or any(not isinstance(k, str) or not k.strip() or not isinstance(v, str)
                       or not re.fullmatch(r'[a-z][a-z0-9_]*', v) for k, v in self.roborock_areas.items())
                or (self.roborock_areas and not self.roborock_vacuum)):
            raise ConfigError('pipecat.roborock_areas needs owner labels, canonical keys and a vacuum binding.')
        if not 0.1 <= self.vad_stop_s <= 1: raise ConfigError('pipecat.vad_stop_s must be 0.1..1.')
        if not 1 <= self.vad_gain <= 20: raise ConfigError('pipecat.vad_gain must be 1..20.')
        if not 1 <= self.turn_fallback_s <= 10: raise ConfigError('pipecat.turn_fallback_s must be 1..10.')
        if not 5 <= self.stt_wait_s <= 120: raise ConfigError('pipecat.stt_wait_s must be 5..120.')
        if not 2 <= self.stt_chunk_s <= 30: raise ConfigError('pipecat.stt_chunk_s must be 2..30.')
        if not 0 <= self.stt_overlap_s < min(2, self.stt_chunk_s / 2): raise ConfigError('pipecat.stt_overlap_s must fit inside the chunk.')
        if not 0 <= self.turn_min_silence_s <= 3: raise ConfigError('pipecat.turn_min_silence_s must be 0..3.')
        if not self.turn_min_silence_s <= self.turn_long_silence_s <= 8: raise ConfigError('pipecat.turn_long_silence_s must be minimum..8.')
        if not 1 <= self.turn_long_after_s <= 60: raise ConfigError('pipecat.turn_long_after_s must be 1..60.')
        if not 0 <= self.turn_text_done_s <= 6: raise ConfigError('pipecat.turn_text_done_s must be 0..6.')
        if not 10 <= self.turn_cap_s <= 300: raise ConfigError('pipecat.turn_cap_s must be 10..300.')
        if not 4000 <= self.history_max_bytes <= 48000: raise ConfigError('pipecat.history_max_bytes must be 4000..48000.')
        if not 200 <= self.history_summary_chars <= 4000: raise ConfigError('pipecat.history_summary_chars must be 200..4000.')
        if not 0 <= self.follow_up_listen_s <= 120: raise ConfigError('pipecat.follow_up_listen_s must be 0..120.')
        if (not isinstance(self.history_keep, int) or isinstance(self.history_keep, bool)
                or not 1 <= self.history_keep <= 100):
            raise ConfigError('pipecat.history_keep must be 1..100.')
        if not 30 <= self.history_idle_s <= 3600: raise ConfigError('pipecat.history_idle_s must be 30..3600.')
        if (not isinstance(self.history_max_chars, int) or isinstance(self.history_max_chars, bool)
                or not 1000 <= self.history_max_chars <= 100000):
            raise ConfigError('pipecat.history_max_chars must be 1000..100000.')
        if not 1 <= self.stream_wait_s <= 60: raise ConfigError('pipecat.stream_wait_s must be 1..60.')
        if not self.stt_model: raise ConfigError('pipecat.stt_model must be set.')
        if not isinstance(self.stt_prompt, str) or len(self.stt_prompt) > 240:
            raise ConfigError('pipecat.stt_prompt must be text of at most 240 characters.')
        if not 1 <= self.studio_wait_s <= 10: raise ConfigError('pipecat.studio_wait_s must be 1..10.')
        if not 0 <= self.aec_delay_ms <= 500: raise ConfigError('pipecat.aec_delay_ms must be 0..500.')
        if not isinstance(self.dashboard_host, str) or not self.dashboard_host:
            raise ConfigError('pipecat.dashboard_host must be set.')
        if (not isinstance(self.dashboard_port, int) or isinstance(self.dashboard_port, bool)
                or not 0 <= self.dashboard_port <= 65535):
            raise ConfigError('pipecat.dashboard_port must be 0..65535.')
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

"""Settings for the always-on Hollie voice service. No credentials live here."""
from dataclasses import dataclass, field, fields
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import ConfigError


@dataclass
class ServiceSettings:
    home: Path = field(default_factory=lambda: Path.home()/'hollie-assistant')
    agy: Path = field(default_factory=lambda: Path.home()/'.local/bin/agy')
    model: str = 'gemini-4-hydrogen-low'  # 3.8-flash-low was retired from agy by 2026-12-11
    reserve_model: str = 'claude-sonnet-5-5-low'  # same allowance, its own pool: used while Gemini is at its reserve
    print_timeout_s: int = 30
    timezone: str = 'America/Los_Angeles'
    calendar_id: str = ''
    calendar_name: str = 'Family'
    microphone: str = 'Logitech Webcam C925e'
    camera: str = 'Logitech Webcam C925e'
    ffmpeg: str = '/opt/homebrew/bin/ffmpeg'
    wake_names: list = field(default_factory=lambda: ['hey_hollie'])
    reserve_percent: float = 20.0
    usage_max_age_s: int = 600
    follow_up_s: int = 30
    follow_up_listen_s: int = 15  # after an answer, listen this long without the wake word (0 = off)
    debug_hearing: bool = False
    tts_engine: str = 'kokoro'
    voice: str = 'af_heart'
    voice_speed: float = 1.0
    fast_brain_url: str = ''
    ha_url: str = ''  # Home Assistant, e.g. http://192.168.86.180:8123 (empty = no house control)
    fast_brain_token: str = ''  # shared secret for the Studio's gatekeeper
    home_location: str = ''
    big_brain_name: str = 'Gemini'  # spoken in the hand-off line: "Let me check that with Gemini."
    fast_brain_connect_s: float = 0.4
    fast_brain_total_s: float = 2.5
    debug_keep: int = 200

    @property
    def state_dir(self): return self.home/'state'
    @property
    def work_dir(self): return self.home/'brain'
    @property
    def status_file(self): return self.state_dir/'status.json'
    @property
    def stop_request(self): return self.state_dir/'stop.request'
    @property
    def listen_request(self): return self.state_dir/'listen.request'
    @property
    def hearing_dir(self): return self.state_dir/'heard'
    @property
    def calendar_service_account_file(self): return self.home/'secrets/calendar-service-account.json'
    @property
    def calendar_token_file(self): return self.home/'secrets/calendar-token.json'
    @property
    def ha_token_file(self): return self.home/'secrets/ha-token'

    def validate(self):
        if not self.model.startswith('gemini-'): raise ConfigError('Only Gemini models on the Pro allowance are allowed.')
        if self.reserve_model and not self.reserve_model.startswith('claude-'):
            raise ConfigError('reserve_model must be a Claude model on the same allowance, or empty.')
        if not 0 < self.print_timeout_s <= 60: raise ConfigError('print_timeout_s must be 1..60.')
        if not 0 <= self.reserve_percent <= 90: raise ConfigError('reserve_percent must be 0..90.')
        if not 0 <= self.follow_up_s <= 120: raise ConfigError('follow_up_s must be 0..120.')
        if not 0 <= self.follow_up_listen_s <= 60: raise ConfigError('follow_up_listen_s must be 0..60.')
        if not self.wake_names or not all(isinstance(n, str) and n for n in self.wake_names):
            raise ConfigError('wake_names must be a non-empty list of names.')
        if not isinstance(self.debug_keep, int) or self.debug_keep < 1: raise ConfigError('debug_keep must be >= 1.')
        if self.tts_engine not in ('kokoro', 'piper'): raise ConfigError("tts_engine must be 'kokoro' or 'piper'.")
        if not isinstance(self.voice, str) or not self.voice: raise ConfigError('voice must be a voice name.')
        if not 0.5 <= self.voice_speed <= 2.0: raise ConfigError('voice_speed must be 0.5..2.0.')
        if self.fast_brain_url and not self.fast_brain_url.startswith('http://'):
            raise ConfigError('fast_brain_url must be empty or http://host:port.')
        if not 0.1 <= self.fast_brain_connect_s <= 2: raise ConfigError('fast_brain_connect_s must be 0.1..2.')
        if not 0.5 <= self.fast_brain_total_s <= 10: raise ConfigError('fast_brain_total_s must be 0.5..10.')
        ZoneInfo(self.timezone)
        return self

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text())
        data.pop('pipecat', None)  # the Pipecat service's own section (hollie_pipecat.settings)
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data):
        known = {f.name for f in fields(cls)}
        if set(data)-known: raise ConfigError('Unknown configuration fields: '+', '.join(sorted(set(data)-known)))
        for k in ('home', 'agy'):
            if k in data: data[k] = Path(data[k]).expanduser()
        return cls(**data).validate()

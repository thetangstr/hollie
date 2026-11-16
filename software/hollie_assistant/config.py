"""Validated local configuration; credential values stay out of configuration."""
from dataclasses import dataclass, field, fields
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


class ConfigError(ValueError):
    pass


def private_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix='.'+path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def read_secret(path):
    path = Path(path)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ConfigError('Credential must be a private regular file (mode 0600).')
    value = path.read_text().strip()
    if not value or '\n' in value or '\r' in value:
        raise ConfigError('Missing or invalid local credential.')
    return value


@dataclass
class Settings:
    profile_home: Path = field(default_factory=lambda: Path.home()/'.hermes/profiles/hollie')
    state_dir: Path = field(default_factory=lambda: Path.home()/'.hermes/profiles/hollie/voice')
    agent_url: str = 'http://127.0.0.1:8790'
    model: str = 'gemini-3.8-flash'
    timezone: str = 'America/Los_Angeles'
    calendar_id: str = ''
    daily_turn_limit: int = 20
    turn_timeout: float = 30
    max_rounds: int = 3
    max_output_tokens: int = 512
    monthly_limit_micro: int = 5_000_000
    input_price: str = ''
    output_price: str = ''
    pricing_valid_until: str = ''
    microphone: str = 'Logitech Webcam C925e'
    audio_device_index: str = ''
    ffmpeg: str = '/opt/homebrew/bin/ffmpeg'
    wake_model: str = 'hi_hollie'
    live_enabled: bool = False

    @property
    def api_key_file(self): return self.profile_home/'secrets/api.key'
    @property
    def model_key_file(self): return self.profile_home/'secrets/gemini.key'
    @property
    def inventory_file(self): return self.profile_home/'verified-inventory.json'
    @property
    def session_file(self): return self.state_dir/'session.json'
    @property
    def calendar_token_file(self): return self.profile_home/'secrets/calendar-token.json'

    def validate(self):
        url = urlsplit(self.agent_url)
        if (url.scheme != 'http' or url.hostname != '127.0.0.1' or url.port != 8790
                or url.path not in ('', '/') or url.query or url.fragment or url.username):
            raise ConfigError('Only the dedicated Hollie loopback API on 8790 is permitted.')
        if self.profile_home.name != 'hollie': raise ConfigError('A dedicated hollie profile is required.')
        if self.model != 'gemini-3.8-flash': raise ConfigError('Model needs explicit integration/pricing validation.')
        ZoneInfo(self.timezone)
        if not 1 <= self.daily_turn_limit <= 20: raise ConfigError('Daily turn limit must be 1..20.')
        if not 0 < self.turn_timeout <= 30: raise ConfigError('Turn deadline must be 0..30 seconds.')
        if not 1 <= self.max_rounds <= 3 or not 1 <= self.max_output_tokens <= 512:
            raise ConfigError('Unsafe model loop/output limits.')
        if not 0 < self.monthly_limit_micro <= 5_000_000: raise ConfigError('Monthly limit exceeds pilot budget.')
        return self

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text())
        known = {f.name for f in fields(cls)}
        if set(data)-known: raise ConfigError('Unknown configuration fields: '+', '.join(sorted(set(data)-known)))
        for k in ('profile_home','state_dir'):
            if k in data: data[k] = Path(data[k]).expanduser()
        return cls(**data).validate()

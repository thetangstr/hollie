import json
import tempfile
import unittest
from pathlib import Path

from hollie_assistant.config import ConfigError
from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings


def write(data):
    d = tempfile.mkdtemp()
    p = Path(d)/'config.json'
    p.write_text(json.dumps(data))
    return p


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        s = PipecatSettings.load(write({}))
        self.assertEqual((s.vad_stop_s, s.turn_fallback_s, s.turn_cap_s), (0.25, 3.0, 30.0))
        self.assertTrue(s.stt_model and s.voice_en and s.voice_zh)

    def test_section_read(self):
        s = PipecatSettings.load(write({'pipecat': {'turn_fallback_s': 2.5, 'voice_zh': 'zf_xiaoni'}}))
        self.assertEqual((s.turn_fallback_s, s.voice_zh), (2.5, 'zf_xiaoni'))

    def test_cap_too_small(self):
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'turn_cap_s': 5}}))

    def test_separate_pipecat_file(self):  # the running old service rejects unknown keys in config.json
        base = write({'follow_up_listen_s': 12})
        extra = base.parent/'pipecat.json'
        extra.write_text(json.dumps({'aec_delay_ms': 200}))
        s = PipecatSettings.load(base, extra)
        self.assertEqual((s.aec_delay_ms, s.base.follow_up_listen_s), (200, 12))

    def test_aec_delay_range(self):
        self.assertEqual(PipecatSettings.load(write({})).aec_delay_ms, 0)
        self.assertEqual(PipecatSettings.load(write({})).studio_wait_s, 4.0)
        self.assertTrue(PipecatSettings.load(write({})).echo_cancel)
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'aec_delay_ms': 900}}))

    def test_unknown_pipecat_key(self):
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'nope': 1}}))

    def test_base_fields_pass_through(self):
        s = PipecatSettings.load(write({'follow_up_listen_s': 12, 'ha_url': 'http://h:8123', 'calendar_id': '*'}))
        self.assertEqual((s.base.follow_up_listen_s, s.base.ha_url, s.base.calendar_id), (12, 'http://h:8123', '*'))

    def test_old_service_ignores_pipecat_section(self):  # both services read the same config.json
        s = ServiceSettings.load(write({'pipecat': {'turn_cap_s': 40}, 'follow_up_listen_s': 12}))
        self.assertEqual(s.follow_up_listen_s, 12)

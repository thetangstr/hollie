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
        self.assertEqual((s.vad_stop_s, s.turn_fallback_s, s.turn_cap_s), (0.25, 6.0, 300.0))
        self.assertEqual((s.history_keep, s.history_idle_s, s.history_max_chars), (24, 900, 24000))
        self.assertEqual(s.follow_up_listen_s, 45)
        self.assertEqual(s.stt_wait_s, 30)
        self.assertEqual((s.stt_chunk_s,s.stt_overlap_s),(15,.5))
        self.assertEqual((s.turn_min_silence_s,s.turn_long_silence_s,s.turn_long_after_s),(.8,3,15))
        self.assertEqual((s.history_max_bytes,s.history_summary_chars),(40000,2400))
        self.assertTrue(s.stt_model and s.voice_en and s.voice_zh)

    def test_section_read(self):
        s = PipecatSettings.load(write({'pipecat': {'turn_fallback_s': 2.5, 'voice_zh': 'zf_xiaoni'}}))
        self.assertEqual((s.turn_fallback_s, s.voice_zh), (2.5, 'zf_xiaoni'))

    def test_guarded_vacuum_binding_and_owner_names(self):
        s = PipecatSettings.load(write({'pipecat': {'roborock_vacuum': 'vacuum.robo',
                                                   'roborock_areas': {"kids' bathroom": 'kids_bathroom'}}}))
        self.assertEqual(s.roborock_vacuum, 'vacuum.robo')
        self.assertEqual(s.roborock_areas, {"kids' bathroom": 'kids_bathroom'})

    def test_invalid_guarded_vacuum_config_is_rejected(self):
        for own in ({'roborock_vacuum': 'script.arbitrary'},
                    {'roborock_areas': {"kids' bathroom": 'kids_bathroom'}},
                    {'roborock_vacuum': 'vacuum.robo', 'roborock_areas': {'Room': '../unsafe'}},
                    {'roborock_vacuum': 'vacuum.robo', 'roborock_areas': []}):
            with self.subTest(own=own), self.assertRaises(ConfigError):
                PipecatSettings.load(write({'pipecat': own}))

    def test_cap_too_small(self):
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'turn_cap_s': 5}}))

    def test_conversation_settings_are_bounded(self):
        for fields in ({'stt_chunk_s': 0}, {'stt_overlap_s': 15}, {'turn_cap_s': 301}, {'turn_min_silence_s': -1},
                       {'turn_long_silence_s': .1}, {'turn_long_after_s': 0}, {'history_max_bytes': 0},
                       {'history_summary_chars': 0}, {'history_keep': 0}, {'history_keep': True}, {'history_idle_s': 0},
                       {'history_max_chars': 0}, {'stt_wait_s': 0}, {'stt_wait_s': 121}, {'follow_up_listen_s': -1}, {'stream_wait_s': 0}):
            with self.subTest(fields=fields), self.assertRaises(ConfigError):
                PipecatSettings.load(write({'pipecat': fields}))

    def test_separate_pipecat_file(self):  # the running old service rejects unknown keys in config.json
        base = write({'follow_up_listen_s': 12})
        extra = base.parent/'pipecat.json'
        extra.write_text(json.dumps({'aec_delay_ms': 200}))
        s = PipecatSettings.load(base, extra)
        self.assertEqual((s.aec_delay_ms, s.base.follow_up_listen_s), (200, 12))

    def test_aec_delay_range(self):
        s = PipecatSettings.load(write({}))
        self.assertEqual(s.aec_delay_ms, 0)
        self.assertEqual(s.studio_wait_s, 4.0)
        self.assertTrue(s.echo_cancel)
        self.assertEqual((s.dashboard_host, s.dashboard_port), ('127.0.0.1', 8765))
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'aec_delay_ms': 900}}))
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'dashboard_port': 70000}}))
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'dashboard_host': ''}}))

    def test_unknown_pipecat_key(self):
        with self.assertRaises(ConfigError):
            PipecatSettings.load(write({'pipecat': {'nope': 1}}))

    def test_base_fields_pass_through(self):
        s = PipecatSettings.load(write({'follow_up_listen_s': 12, 'ha_url': 'http://h:8123', 'calendar_id': '*'}))
        self.assertEqual((s.base.follow_up_listen_s, s.base.ha_url, s.base.calendar_id), (12, 'http://h:8123', '*'))

    def test_old_service_ignores_pipecat_section(self):  # both services read the same config.json
        s = ServiceSettings.load(write({'pipecat': {'turn_cap_s': 40}, 'follow_up_listen_s': 12}))
        self.assertEqual(s.follow_up_listen_s, 12)

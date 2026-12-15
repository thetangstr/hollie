import json
from pathlib import Path
import tempfile
import unittest

from hollie_assistant.config import ConfigError
from hollie_assistant.service_config import ServiceSettings


class ServiceSettingsTests(unittest.TestCase):
    def test_defaults_validate(self):
        s = ServiceSettings().validate()
        self.assertEqual(s.model, 'gemini-4-hydrogen-low')
        self.assertEqual(s.wake_names, ['hey_hollie'])
        self.assertEqual(s.reserve_percent, 20.0)
        self.assertEqual(s.calendar_token_file, s.home/'secrets/calendar-token.json')

    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'config.json'
            p.write_text(json.dumps(data))
            return ServiceSettings.load(p)

    def test_load_rejects_unknown_key(self):
        with self.assertRaises(ConfigError):
            self.load({'agent_url': 'x'})

    def test_load_expands_home(self):
        s = self.load({'home': '~/hollie-assistant', 'calendar_id': 'fam@group.calendar.google.com'})
        self.assertEqual(s.home, Path.home()/'hollie-assistant')
        self.assertEqual(s.calendar_id, 'fam@group.calendar.google.com')

    def test_rejects_non_gemini_model(self):
        with self.assertRaises(ConfigError):
            ServiceSettings(model='claude-opus-5-5-low').validate()

    def test_reserve_model_is_claude_on_the_allowance(self):
        self.assertEqual(ServiceSettings().reserve_model, 'claude-sonnet-5-5-low')
        ServiceSettings(reserve_model='').validate()  # off
        with self.assertRaises(ConfigError):
            ServiceSettings(reserve_model='some-paid-model').validate()

    def test_rejects_timeout_over_60(self):
        with self.assertRaises(ConfigError):
            ServiceSettings(print_timeout_s=61).validate()

    def test_rejects_reserve_over_90(self):
        with self.assertRaises(ConfigError):
            ServiceSettings(reserve_percent=91).validate()

    def test_rejects_bad_timezone(self):
        with self.assertRaises(Exception):
            ServiceSettings(timezone='Mars/Base').validate()

    def test_rejects_empty_wake_names(self):
        with self.assertRaises(ConfigError):
            ServiceSettings(wake_names=[]).validate()

    def test_debug_hearing_defaults_off(self):
        s = ServiceSettings().validate()
        self.assertFalse(s.debug_hearing)
        self.assertEqual(s.debug_keep, 200)
        self.assertEqual(s.hearing_dir, s.state_dir/'heard')

    def test_debug_keep_must_be_positive(self):
        with self.assertRaises(ConfigError):
            ServiceSettings(debug_keep=0).validate()

    def test_fast_brain_defaults(self):
        s = ServiceSettings().validate()
        self.assertEqual((s.fast_brain_url, s.fast_brain_connect_s, s.fast_brain_total_s), ('', 0.4, 2.5))

    def test_fast_brain_validation(self):
        for bad in ({'fast_brain_url': 'ftp://x'}, {'fast_brain_connect_s': 5}, {'fast_brain_total_s': 0.1}):
            with self.assertRaises(ConfigError):
                ServiceSettings(**bad).validate()

    def test_paths_derive_from_home(self):
        s = ServiceSettings(home=Path('/tmp/h'))
        self.assertEqual(s.work_dir, Path('/tmp/h/brain'))
        self.assertEqual(s.state_dir, Path('/tmp/h/state'))
        self.assertEqual(s.status_file, Path('/tmp/h/state/status.json'))
        self.assertEqual(s.stop_request, Path('/tmp/h/state/stop.request'))

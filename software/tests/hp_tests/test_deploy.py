import os
from pathlib import Path
import plistlib
import stat
import subprocess
import tempfile
import unittest

DEPLOY_DIR = Path(__file__).resolve().parents[2] / 'deploy'
PLIST = DEPLOY_DIR / 'com.hollie.pipecat.plist'
SCRIPT = DEPLOY_DIR / 'deploy_pipecat.sh'


class DeployTests(unittest.TestCase):
    def _run_with_fakes(self, *args):
        tmp = Path(tempfile.mkdtemp())
        log = tmp / 'calls.log'
        for tool in ('ssh', 'scp', 'rsync'):
            shim = tmp / tool
            shim.write_text(f'#!/bin/bash\nprintf "%s %s\\n" "{tool}" "$*" >> "{log}"\n')
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
        env = {**os.environ, 'PATH': f'{tmp}:{os.environ["PATH"]}', 'HOLLIE_HOST': 'shisan@test-m1'}
        res = subprocess.run(['/bin/bash', str(SCRIPT), *args], capture_output=True, text=True, env=env)
        calls = log.read_text() if log.exists() else ''
        return res, calls

    def test_plist_valid_and_matches_contract(self):
        self.assertTrue(PLIST.exists(), 'missing com.hollie.pipecat.plist')
        subprocess.run(['/usr/bin/plutil', '-lint', '-s', str(PLIST)], check=True)
        data = plistlib.loads(PLIST.read_bytes())
        self.assertEqual(data['Label'], 'com.hollie.pipecat')
        self.assertEqual(data['ProgramArguments'], [
            '/Users/shisan/hollie-pipecat/venv/bin/python', '-m', 'hollie_pipecat.bot',
            '/Users/shisan/hollie-assistant/config.json'])
        self.assertEqual(data['WorkingDirectory'], '/Users/shisan/hollie-pipecat')
        self.assertTrue(data['KeepAlive'])
        self.assertTrue(data['RunAtLoad'])
        self.assertEqual(data['ProcessType'], 'Interactive')

    def test_script_syntax(self):
        self.assertTrue(SCRIPT.exists(), 'missing deploy_pipecat.sh')
        subprocess.run(['/bin/bash', '-n', str(SCRIPT)], check=True)

    def test_default_syncs_and_installs_plist_unloaded(self):
        res, calls = self._run_with_fakes()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('rsync ', calls)
        self.assertIn('hollie_pipecat', calls)
        self.assertIn('com.hollie.pipecat.plist', calls)
        self.assertNotIn('launchctl bootstrap', calls)
        self.assertNotIn('launchctl bootout', calls)
        # review: an installed-but-idle plist would start at the next login beside the old service
        self.assertIn('|| launchctl disable gui/$U/com.hollie.pipecat', calls)

    def test_a_failed_start_puts_the_other_service_back(self):
        for flag, back in (('--switch', 'com.hollie.voice.plist'), ('--rollback', 'com.hollie.pipecat.plist')):
            res, calls = self._run_with_fakes(flag)
            start = calls.find('if launchctl bootstrap')
            self.assertGreaterEqual(start, 0, calls)
            self.assertIn(f'bootstrap gui/$U ~/Library/LaunchAgents/{back}', calls[calls.find('else', start):])

    def test_switch_stops_voice_then_starts_pipecat(self):
        res, calls = self._run_with_fakes('--switch')
        self.assertEqual(res.returncode, 0, res.stderr)
        i_out = calls.find('bootout gui/$U/com.hollie.voice')
        i_in = calls.find('bootstrap gui/$U ~/Library/LaunchAgents/com.hollie.pipecat.plist')
        self.assertGreaterEqual(i_out, 0, calls)
        self.assertGreater(i_in, i_out, calls)

    def test_rollback_stops_pipecat_then_starts_voice(self):
        res, calls = self._run_with_fakes('--rollback')
        self.assertEqual(res.returncode, 0, res.stderr)
        i_out = calls.find('bootout gui/$U/com.hollie.pipecat')
        i_in = calls.find('bootstrap gui/$U ~/Library/LaunchAgents/com.hollie.voice.plist')
        self.assertGreaterEqual(i_out, 0, calls)
        self.assertGreater(i_in, i_out, calls)

    def test_unknown_flag_rejected(self):
        res, _ = self._run_with_fakes('--bogus')
        self.assertNotEqual(res.returncode, 0)

import json
from pathlib import Path
import tempfile
import unittest

from hollie_assistant.bootstrap import initialize,verify_names,BootstrapError
from hollie_assistant.config import Settings
from hollie_assistant.calendar_server import handle


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.settings=Settings(profile_home=self.root/'hollie',state_dir=self.root/'hollie/voice')
        self.config=self.root/'settings.json'

    def tearDown(self):self.tmp.cleanup()

    def test_initialize_is_private_idempotent_and_does_not_attest_or_start(self):
        initialize(self.settings,self.config,Path('/existing/hermes'),Path('/bridge/software'))
        first=self.settings.api_key_file.read_text()
        initialize(self.settings,self.config,Path('/existing/hermes'),Path('/bridge/software'))
        self.assertEqual(self.settings.api_key_file.read_text(),first)
        self.assertEqual(self.settings.api_key_file.stat().st_mode & 0o777,0o600)
        self.assertFalse(self.settings.inventory_file.exists())
        cfg=json.loads((self.settings.profile_home/'config.yaml').read_text())
        self.assertEqual(cfg['custom_providers'][0]['base_url'],'http://127.0.0.1:8791/v1')
        self.assertEqual(cfg['agent']['max_turns'],3)
        self.assertFalse(cfg['memory']['memory_enabled'])
        self.assertEqual(set(cfg['mcp_servers']),{'hollie_calendar'})

    def test_existing_unowned_profile_not_overwritten(self):
        self.settings.profile_home.mkdir();sentinel=self.settings.profile_home/'config.yaml';sentinel.write_text('existing')
        with self.assertRaises(BootstrapError):initialize(self.settings,self.config,Path('/hermes'),Path('/code'))
        self.assertEqual(sentinel.read_text(),'existing')

    def test_inventory_requires_exact_read_tool(self):
        verify_names(['mcp_hollie_calendar_family_calendar_today'])
        for names in [[],['terminal'],['mcp_hollie_calendar_family_calendar_today','memory']]:
            with self.assertRaises(BootstrapError):verify_names(names)

    def test_mcp_lists_one_tool_and_rejects_unknown(self):
        reply=handle({'jsonrpc':'2.0','id':1,'method':'tools/list'},None,'UTC')
        self.assertEqual(len(reply['result']['tools']),1)
        denied=handle({'id':2,'method':'tools/call','params':{'name':'delete'}},None,'UTC')
        self.assertIn('error',denied)
        self.assertIsNone(handle({'method':'notifications/initialized'},None,'UTC'))


if __name__=='__main__':unittest.main()

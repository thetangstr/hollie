import json
from pathlib import Path
import tempfile
import unittest

from hollie_assistant.config import Settings, ConfigError, private_write
from hollie_assistant.agent import AgentClient, AgentError
from hollie_assistant.budget import Budget, BudgetError


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = Settings(profile_home=self.root/'hollie', state_dir=self.root/'state')
        private_write(self.settings.api_key_file, 'test-local-key')
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def transport(self, method, path, body, headers):
        self.calls.append((method, path, body, headers))
        if path == '/api/sessions':
            return {'session': {'id': 'voice-1'}}
        return {'session_id': 'voice-1', 'message': {'content': 'Nothing scheduled today.'},
                'usage': {'prompt_tokens': 10, 'completion_tokens': 8}}

    def test_rejects_other_profile_api_and_remote_host(self):
        for url in ['http://127.0.0.1:8642', 'http://example.com:8790', 'http://127.0.0.1:8790/other']:
            with self.assertRaises(ConfigError):
                Settings(agent_url=url).validate()

    def test_requires_secret_and_inventory(self):
        client = AgentClient(self.settings, transport=self.transport)
        with self.assertRaises(AgentError): client.create_session('Hollie')
        self.assertEqual(self.calls, [])

    def test_inventory_rejects_shell_and_wrong_profile(self):
        for changes in [{'tools': ['terminal']}, {'profile_home': '/other'}]:
            data = self.manifest() | changes
            private_write(self.settings.inventory_file, json.dumps(data))
            with self.assertRaises(AgentError): AgentClient(self.settings, transport=self.transport).create_session('Hollie')

    def manifest(self):
        return {'profile_home': str(self.settings.profile_home.resolve()), 'agent_url': self.settings.agent_url,
                'model': self.settings.model, 'tools': ['family_calendar_today'], 'attested': True}

    def test_persistent_session_and_authenticated_request(self):
        private_write(self.settings.inventory_file, json.dumps(self.manifest()))
        a = AgentClient(self.settings, transport=self.transport)
        session = a.create_session('Hollie')
        b = AgentClient(self.settings, transport=self.transport)
        self.assertEqual(b.create_session('Hollie'), session)
        reply = b.reply(session, 'What is on today?', '')
        self.assertEqual(reply.text, 'Nothing scheduled today.')
        self.assertEqual(sum(c[1] == '/api/sessions' for c in self.calls), 1)
        self.assertEqual(self.calls[-1][3]['Authorization'], 'Bearer test-local-key')
        self.assertNotIn('model', self.calls[-1][2])
        self.assertEqual(self.settings.session_file.stat().st_mode & 0o777, 0o600)

    def test_daily_limit_and_repeat_do_not_call_model(self):
        private_write(self.settings.inventory_file, json.dumps(self.manifest()))
        self.settings.daily_turn_limit = 1
        a = AgentClient(self.settings, transport=self.transport)
        sid = a.create_session('Hollie')
        a.reply(sid, 'Calendar today', '')
        calls = len(self.calls)
        self.assertEqual(a.reply(sid, 'Say that again', '').text, 'Nothing scheduled today.')
        self.assertEqual(len(self.calls), calls)
        with self.assertRaises(AgentError): a.reply(sid, 'tomorrow?', '')

    def test_rejects_unexpected_session_and_empty_reply(self):
        private_write(self.settings.inventory_file, json.dumps(self.manifest()))
        client = AgentClient(self.settings, transport=lambda *a: {'session_id':'wrong','message':{'content':'hello'}})
        with self.assertRaises(AgentError):client.reply('voice-1','hello','')


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/'budget.sqlite'

    def tearDown(self): self.tmp.cleanup()

    def test_reservation_is_durable_and_caps_before_dispatch(self):
        b = Budget(self.path, monthly_limit_micro=100, input_per_million='1', output_per_million='2')
        token = b.reserve(60, 10)
        with self.assertRaises(BudgetError): Budget(self.path,100,'1','2').reserve(30,10)
        b.reconcile(token, {'prompt_tokens':5,'completion_tokens':5,'total_tokens':10})
        self.assertEqual(b.spent(),15)
        b.reserve(60,10)

    def test_missing_usage_blocks_future_dispatch(self):
        b = Budget(self.path,1000,'1','2');token=b.reserve(10,10)
        with self.assertRaises(BudgetError): b.reconcile(token,{})
        with self.assertRaises(BudgetError): Budget(self.path,1000,'1','2').reserve(1,1)

    def test_unknown_price_and_invalid_counts_rejected(self):
        for value in [None, '-1', 'NaN']:
            with self.assertRaises(BudgetError): Budget(self.path,1000,value,'2')
        b=Budget(self.path,1000,'1','2')
        with self.assertRaises(BudgetError):b.reserve(-1,10)

    def test_provider_overrun_blocks_following_requests(self):
        b=Budget(self.path,1000,'1','2');token=b.reserve(2,2)
        with self.assertRaises(BudgetError):b.reconcile(token,{'prompt_tokens':10,'completion_tokens':20,'total_tokens':30})
        self.assertEqual(b.spent(),50)
        with self.assertRaises(BudgetError):b.reserve(1,1)


if __name__ == '__main__': unittest.main()

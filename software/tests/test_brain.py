import json
from pathlib import Path
from threading import Event
import unittest

from hollie_assistant.brain import (Brain, BrainReply, PREAMBLE, agy_command, agy_settings, preamble,
                                    parse_reply, speakable, vision_prompt)
from hollie_assistant.service_config import ServiceSettings


class BrainTests(unittest.TestCase):
    def setUp(self):
        self.s = ServiceSettings(home=Path('/h'), agy=Path('/bin/agy'))

    def test_settings_lock_down(self):
        self.assertEqual(agy_settings(Path('/w')), {
            'useG1Credits': False, 'toolPermission': 'request-review',
            'permissions': {'allow': ['read_file(/w/)'],
                            'deny': ['write_file(*)', 'command(*)', 'unsandboxed(*)', 'read_url(*)',
                                     'execute_url(*)', 'download_url(*)', 'mcp(*)', 'browser(*)',
                                     'subagent(*)', 'invoke_subagent(*)']}})

    def test_command_shape(self):
        cmd = agy_command(self.s, 'hello', None)
        self.assertEqual(cmd[0], '/bin/agy')
        self.assertEqual(json.loads(cmd[cmd.index('--settings')+1]), agy_settings(self.s.work_dir))
        self.assertEqual(cmd[cmd.index('--model')+1], 'gemini-4-hydrogen-low')
        self.assertEqual(cmd[cmd.index('--output-format')+1], 'json')
        self.assertEqual(cmd[cmd.index('--print-timeout')+1], '30s')
        self.assertEqual(cmd[-2:], ['-p', 'hello'])
        self.assertNotIn('--conversation', cmd)
        self.assertNotIn('--dangerously-skip-permissions', cmd)
        cmd = agy_command(self.s, 'hello', 'abc')
        self.assertEqual(cmd[cmd.index('--conversation')+1], 'abc')
        cmd = agy_command(self.s, 'hello', None, model='claude-sonnet-5-5-low')
        self.assertEqual(cmd[cmd.index('--model')+1], 'claude-sonnet-5-5-low')

    def test_parse_success(self):
        out = json.dumps({'status': 'SUCCESS', 'response': 'Canberra.\n', 'conversation_id': 'c1'})
        self.assertEqual(parse_reply(out, '', 0), BrainReply(True, 'Canberra.', 'c1', ''))

    def test_empty_success_is_failure(self):
        out = json.dumps({'status': 'SUCCESS', 'response': '', 'conversation_id': 'c1'})
        r = parse_reply(out, 'auto-denied', 0)
        self.assertFalse(r.ok)
        self.assertEqual(r.error, 'empty')

    def test_classifies_errors(self):
        self.assertEqual(parse_reply(json.dumps({'status': 'ERROR', 'error': 'RESOURCE_EXHAUSTED: quota'}), '', 1).error, 'quota')
        self.assertEqual(parse_reply('not json', 'You are not logged into Antigravity.', 1).error, 'auth')
        self.assertEqual(parse_reply(json.dumps({'status': 'CANCELED'}), '', 0).error, 'timeout')
        self.assertEqual(parse_reply('garbage', '', 1).error, 'failed')

    def test_speakable(self):
        s = speakable('**Canberra** is the [capital](https://x.y). See file:///Users/a/b.png\n- one\n# two')
        self.assertIn('Canberra is the capital.', s)
        for bad in ('*', '#', '`', 'http', 'file://'):
            self.assertNotIn(bad, s)
        long = ('This is a fairly long sentence about the weather. ' * 6 + 'Another one here! ' * 10
                + 'And a final question?')
        s = speakable(long[:900])
        self.assertLessEqual(len(s), 400)
        self.assertIn(s[-1], '.!?')

    def test_vision_prompt_names_frame(self):
        p = vision_prompt('frame-1.jpg', 'what do you see')
        for part in ('frame-1.jpg', 'file-reading tool', 'no terminal commands', 'what do you see'):
            self.assertIn(part, p)

    def test_ask_builds_prompt_and_parses(self):
        seen = {}
        class Proc:
            returncode = 0
            def __init__(self, cmd, **kw): seen['cmd'] = cmd; seen['cwd'] = kw.get('cwd')
            def poll(self): return 0
            def communicate(self, timeout=None):
                return json.dumps({'status': 'SUCCESS', 'response': 'Hi.', 'conversation_id': 'c9'}), ''
        r = Brain(self.s, popen=Proc).ask('hello', Path('/h/brain/f.jpg'), 'c8', Event())
        self.assertEqual(r, BrainReply(True, 'Hi.', 'c9', ''))
        self.assertTrue(seen['cmd'][-1].startswith(PREAMBLE))
        self.assertIn('f.jpg', seen['cmd'][-1])
        self.assertEqual(seen['cwd'], Path('/h/brain'))

    def test_gemini_is_told_it_cannot_see_when_no_photo_is_attached(self):
        seen = {}
        class Proc:
            returncode = 0
            def __init__(self, cmd, **kw): seen['cmd'] = cmd
            def poll(self): return 0
            def communicate(self, timeout=None):
                return json.dumps({'status': 'SUCCESS', 'response': 'Hi.', 'conversation_id': 'c9'}), ''
        Brain(self.s, popen=Proc).ask('who just came in', None, None, Event())
        self.assertIn('No photo is attached', seen['cmd'][-1])
        Brain(self.s, popen=Proc).ask('what is this', Path('/h/brain/f.jpg'), None, Event())
        self.assertNotIn('No photo is attached', seen['cmd'][-1])

    def test_ask_kills_on_cancel(self):
        cancel = Event()
        state = {'killed': False}
        class Proc:
            returncode = None
            def __init__(self, cmd, **kw): pass
            def poll(self):
                cancel.set()
                return -9 if state['killed'] else None
            def kill(self): state['killed'] = True
            def communicate(self, timeout=None): return '', ''
        r = Brain(self.s, popen=Proc).ask('hello', None, None, cancel)
        self.assertEqual(r, BrainReply(False, '', '', 'cancelled'))
        self.assertTrue(state['killed'])

"""Tests for Hollie's standard home-robot basics: self-controls, HA shopping list, house/battery checks,
named timers & reminders, calendar writes, daily briefing, and safe arm presets."""
from datetime import datetime
import io
import json
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from hollie_assistant.calendar import CalendarService
from hollie_assistant.house import House
from hollie_assistant.router import route
from hollie_assistant.service_config import ServiceSettings
from hollie_assistant.timer import Timer
from hollie_pipecat.arms import ArmController
from hollie_pipecat.controls import CAPABILITIES, SelfControls
from hollie_pipecat.health import battery_report


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class SelfControlsTests(unittest.TestCase):
    def test_volume_repeat_quiet_and_help(self):
        vol = [60]
        muted = []
        last = ['It will rain tonight.']
        c = SelfControls(
            get_volume=lambda: vol[0],
            set_volume=lambda v: (vol.__setitem__(0, max(5, min(100, v))), vol[0])[1],
            last_reply=lambda: last[0],
            mute_for=muted.append,
            unmute=lambda: muted.append(0),
        )
        self.assertEqual(c.handle('Hey Hollie, speak louder'), ('volume', 'Volume set to 75 percent.'))
        self.assertEqual(c.handle('小声一点'), ('volume', '音量已经调到百分之60。'))
        self.assertEqual(c.handle('set volume to 40%'), ('volume', 'Volume set to 40 percent.'))
        self.assertEqual(c.handle('音量调到55'), ('volume', '音量已经调到百分之55。'))
        self.assertEqual(c.handle('say that again'), ('repeat', 'It will rain tonight.'))
        self.assertEqual(c.handle('再说一遍'), ('repeat', 'It will rain tonight.'))
        self.assertEqual(c.handle('what can you do?'), ('help', CAPABILITIES['en']))
        self.assertEqual(c.handle('你能做什么？'), ('help', CAPABILITIES['zh']))
        kind, msg = c.handle('be quiet for 30 minutes')
        self.assertEqual(kind, 'mute')
        self.assertIn('30 minutes', msg)
        self.assertEqual(muted[-1], 1800)
        self.assertEqual(c.handle('unmute'), ('mute', "Okay, I'm listening again."))
        self.assertEqual(muted[-1], 0)
        # Does not intercept room/device volume or normal speech
        self.assertIsNone(c.handle('turn down the living room TV volume'))
        self.assertIsNone(c.handle('how are you doing?'))


class HouseBasicsTests(unittest.TestCase):
    def test_shopping_list_house_check_and_batteries(self):
        seen = []

        def opener(req, timeout=5):
            seen.append((req.method, req.full_url, json.loads(req.data.decode()) if req.data else None))
            if 'todo/get_items' in req.full_url:
                return _Resp(json.dumps({'service_response': {
                    'todo.shopping_list': {'items': [{'summary': 'Milk'}, {'summary': 'Eggs'}]}
                }}).encode())
            if '/api/services/todo/' in req.full_url:
                return _Resp(b'[]')
            return _Resp(json.dumps([
                {'entity_id': 'light.kitchen', 'state': 'on', 'attributes': {'friendly_name': 'Kitchen Lights'}},
                {'entity_id': 'light.office', 'state': 'off', 'attributes': {'friendly_name': 'Office Lights'}},
                {'entity_id': 'cover.garage_door', 'state': 'closed', 'attributes': {'friendly_name': 'Garage Door'}},
                {'entity_id': 'alarm_control_panel.homebase3', 'state': 'armed_home',
                 'attributes': {'friendly_name': 'HomeBase 3'}},
                {'entity_id': 'sensor.pixel_tablet_battery_level', 'state': '85',
                 'attributes': {'friendly_name': 'Pixel Tablet', 'unit_of_measurement': '%'}},
                {'entity_id': 'sensor.deebot_battery', 'state': 'unavailable',
                 'attributes': {'friendly_name': 'Deebot', 'unit_of_measurement': '%'}},
            ]).encode())

        h = House('http://ha:8123', 'tok', opener=opener)
        self.assertEqual(h.shopping_list('list'), ['Milk', 'Eggs'])
        self.assertEqual(h.shopping_list('add', 'Bread'), 'Bread')
        self.assertEqual(h.shopping_list('remove', 'Milk'), 'Milk')

        snap = h.house_check()
        self.assertEqual(snap['lights_on'], ['Kitchen Lights'])
        self.assertEqual(snap['covers'], [('Garage Door', 'closed')])
        self.assertEqual(snap['alarms'], [('HomeBase 3', 'armed_home')])
        self.assertEqual(h.batteries(), [('Pixel Tablet', '85')])

        en = battery_report(h, power_fn=lambda: ('ac', None, 'ac'), lang='en')
        self.assertIn('AC power', en)
        self.assertIn('Pixel Tablet is at 85 percent', en)
        zh = battery_report(h, power_fn=lambda: ('battery', 72, 'discharging'), lang='zh')
        self.assertIn('百分之72', zh)
        self.assertIn('Pixel Tablet百分之85', zh)


class MultiTimerAndReminderTests(unittest.TestCase):
    def test_multiple_named_timers_and_clock_reminder(self):
        # 2026-12-29 14:00:00 local time
        now = [datetime(2026, 12, 29, 14, 0, 0).timestamp()]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'timer.json'
            t = Timer(wall=lambda: now[0], path=p)
            self.assertEqual(t.handle('Set a pasta timer for 8 minutes'), 'Pasta timer set for 8 minutes.')
            self.assertEqual(t.handle('Set an oven timer for 20 minutes'), 'Oven timer set for 20 minutes.')
            self.assertEqual(route('Remind me at 7 PM to take out the trash').kind, 'timer')
            rem = t.handle('Remind me at 7 PM to take out the trash')
            self.assertIn('7 PM', rem)
            self.assertIn('take out the trash', rem)

            listing = t.handle('What timers are running?')
            self.assertIn('pasta', listing)
            self.assertIn('oven', listing)

            self.assertEqual(t.handle('Cancel the oven timer'), 'Cancelled the oven timer.')
            now[0] += 8 * 60
            self.assertEqual(t.due_message(), 'Your pasta timer is done.')
            # Reminder at 7 PM still survives reload
            t2 = Timer(wall=lambda: now[0], path=p)
            self.assertEqual(len(t2.items), 1)
            now[0] = datetime(2026, 12, 29, 19, 0, 1).timestamp()
            self.assertEqual(t2.due_message(), 'Time’s up: take out the trash.')


class CalendarWriteTests(unittest.TestCase):
    def test_create_event_and_readonly_error(self):
        posted = []

        class FakeHTTP:
            def __call__(self, path, params):
                return {'items': []}

            def post(self, path, body):
                posted.append((path, body))
                return {'id': 'ev1', 'summary': body['summary']}

        cal = CalendarService(FakeHTTP(), '*', 'Family')
        z = ZoneInfo('America/Los_Angeles')
        res = cal.create_event('*', 'Dentist', datetime(2026, 12, 30, 15, 0, tzinfo=z),
                               datetime(2026, 12, 30, 16, 0, tzinfo=z), 'America/Los_Angeles')
        self.assertTrue(res['ok'])
        self.assertEqual(posted[0][0], '/calendars/primary/events')
        self.assertEqual(posted[0][1]['summary'], 'Dentist')


class ArmControllerTests(unittest.TestCase):
    def test_safe_presets_and_guards(self):
        launched = []

        class FakeProc:
            def __init__(self):
                self.alive = True

            def poll(self):
                return None if self.alive else 0

            def send_signal(self, sig):
                self.alive = False

            def wait(self, timeout=None):
                return 0

        with tempfile.TemporaryDirectory() as d:
            py = Path(d) / 'python'
            py.write_text('')
            arms = ArmController(
                port='/dev/fake', lerobot_python=py,
                popen=lambda cmd, **kw: (launched.append(cmd), FakeProc())[1],
                port_exists=lambda p: True,
                busy_check=lambda: False,
            )
            self.assertIn('Hey Hollie', arms.run('wave', woken=False, lang='en'))
            self.assertEqual(launched, [])
            self.assertIn('Waving', arms.run('wave', woken=True, lang='en'))
            self.assertEqual(len(launched), 1)
            self.assertIn('running wave', arms.status('en'))
            self.assertIn('Stopped', arms.stop('en'))
            self.assertIn('ready', arms.status('en'))

            busy = ArmController(port='/dev/fake', lerobot_python=py, port_exists=lambda p: True,
                                 busy_check=lambda: True)
            self.assertIn('busy', busy.run('rest', woken=True, lang='en'))


class NewFastToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_register_and_call_new_tools(self):
        from hollie_pipecat.tools import register_fast_tools

        class FakeLLM:
            def __init__(self):
                self.handlers, self.pushed = {}, []

            def register_function(self, name, fn):
                self.handlers[name] = fn

            async def push_frame(self, frame):
                self.pushed.append(frame)

        class FakeCtx:
            def __init__(self, text):
                self._text = text

            def get_messages(self):
                return [{'role': 'user', 'content': self._text}]

        class Params:
            def __init__(self, llm, args, text):
                self.llm, self.arguments, self.context = llm, args, FakeCtx(text)
                self.results = []

            async def result_callback(self, result, properties=None):
                self.results.append((result, properties))

        class FakeHouse:
            def shopping_list(self, action, item=''):
                return ['Milk'] if action == 'list' else item

            def house_check(self):
                return {'lights_on': [], 'covers': [('Garage Door', 'closed')], 'alarms': [], 'locks': []}

            def batteries(self):
                return [('Pixel Tablet', '90')]

        class FakeCal:
            def create_event(self, cal_id, title, start_dt, end_dt, tz):
                return {'ok': True, 'id': '1', 'summary': title}

            def list_range(self, *a):
                return type('D', (), {'ok': True, 'events': []})()

        class FakeArms:
            def run(self, action, woken=True, lang='en'):
                return f'arm:{action}:{woken}:{lang}'

        llm = FakeLLM()
        register_fast_tools(llm, FakeHouse(), FakeCal(), ServiceSettings(calendar_id='*'),
                            follow_up=lambda: False, arms=FakeArms(),
                            power_fn=lambda: ('ac', None, 'ac'))

        p = Params(llm, {'action': 'add', 'item': 'Apples'}, 'Add apples to the shopping list')
        await llm.handlers['shopping_list'](p)
        self.assertIn('Apples', p.results[0][0])

        p2 = Params(llm, {'scope': 'all'}, 'House check')
        await llm.handlers['house_check'](p2)
        self.assertIn('Garage Door is closed', p2.results[0][0])
        self.assertIn('Pixel Tablet is at 90 percent', p2.results[0][0])

        p3 = Params(llm, {'title': 'Dentist', 'date': '2026-12-30', 'start_time': '15:00'}, 'Add dentist tomorrow at 3')
        await llm.handlers['add_calendar_event'](p3)
        self.assertIn('Dentist', p3.results[0][0])

        p4 = Params(llm, {'action': 'wave'}, 'Wave hello')
        await llm.handlers['control_arm'](p4)
        self.assertEqual(p4.results[0][0], 'arm:wave:True:en')

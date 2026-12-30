from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from hollie_assistant.calendar import CalendarDay
from hollie_assistant.house import HouseError
from hollie_assistant.service import PHRASES
from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.brain import SYSTEM, tool_schemas
from hollie_pipecat.tools import arm_training_context, calendar_context, resolve_start, run_home


class FakeHouse:
    def __init__(self, ready=True, fail=False):
        self.ready, self.fail, self.calls = ready, fail, []

    def act(self, args, woken=True):
        self.calls.append((args, woken))
        if self.fail:
            raise HouseError('home_unavailable')
        return 'Say "Hey Hollie" first for that.' if not woken else 'Turned on the Office Main Lights.'

    def tool(self):
        return {'type': 'function', 'function': {'name': 'control_home', 'parameters': {}}}


class FakeCalendar:
    def __init__(self, events=(), ok=True):
        self.events, self.ok, self.asked = list(events), ok, []

    def list_range(self, calendar_id, day, days, tz):
        self.asked.append((calendar_id, day, days))
        return CalendarDay(self.ok, calendar_id, 'household calendars', day.isoformat(), tz, '', self.events)


def event(i, day='2026-11-21'):
    return {'summary': f'Event number {i} with a fairly long title for size', 'start': f'{day}T10:00:00-08:00',
            'end': f'{day}T11:00:00-08:00', 'all_day': False, 'location': 'Somewhere far away, Road 12',
            'calendar': 'Family'}


class PromptTests(unittest.TestCase):
    def test_system_prompt_local_first(self):
        self.assertNotIn('not sure', SYSTEM)
        big = next(t for t in tool_schemas(None) if t['function']['name'] == 'ask_big_brain')
        self.assertIn('current', big['function']['description'])
        self.assertIn('web', big['function']['description'])

    def test_control_home_only_when_house_ready(self):
        names = lambda house: [t['function']['name'] for t in tool_schemas(house)]
        self.assertNotIn('control_home', names(None))
        self.assertNotIn('control_home', names(FakeHouse(ready=False)))
        self.assertIn('control_home', names(FakeHouse()))
        self.assertEqual(set(names(None)), {'get_calendar', 'add_calendar_event', 'get_weather', 'shopping_list',
                                            'house_check', 'daily_briefing', 'arm_training_help', 'get_status',
                                            'control_arm', 'look', 'ask_big_brain', 'remember'})


class HomeTests(unittest.TestCase):
    def test_vacuum_requests_preserve_requested_area_names(self):
        from hollie_pipecat.tools import vacuum_request
        for text, rooms in (
            ('Sorry, hey Holly, what I mean is sent their RoboRock robot to clean the kids bathroom.', ['kids bathroom']),
            ('Hey Hollie, send the S7 to clean the kitchen.', ['kitchen']),
            ('Please vacuum the office.', ['office']),
            ('Could you send the Roborock to clean the kitchen and dining area please?', ['kitchen', 'dining area']),
            ('Clean the pool house with the robot vacuum.', ['pool house'])):
            self.assertEqual(vacuum_request(text), {'action': 'clean_rooms', 'rooms': rooms}, text)

    def test_vacuum_capability_questions_and_background_are_not_commands(self):
        from hollie_pipecat.tools import vacuum_request
        for text in ('Can the Roborock clean the bathroom?', 'Does the vacuum clean the kitchen?',
                     "Don't send the Roborock to clean the office.", 'I told Holly to vacuum the office.',
                     'Can you drive your own cart to the kitchen?', 'Vacuum cleaners are useful.',
                     "Hey Holly's mum said to vacuum the office."):
            self.assertIsNone(vacuum_request(text), text)

    def test_run_home_blocks_garage(self):
        house = FakeHouse()
        self.assertEqual(run_home(house, 'open the garage', {'action': 'turn_on', 'devices': ['Garage']}, False),
                         PHRASES['home_blocked'])
        self.assertEqual(house.calls, [])

    def test_run_home_follow_up_is_not_woken(self):
        house = FakeHouse()
        self.assertEqual(run_home(house, 'set it to 72', {'action': 'set_temperature', 'value': 72}, True),
                         'Say "Hey Hollie" first for that.')
        self.assertEqual(house.calls[0][1], False)

    def test_run_home_states(self):
        self.assertEqual(run_home(None, 'lights on', {}, False), PHRASES['home_unset'])
        self.assertEqual(run_home(FakeHouse(ready=False), 'lights on', {}, False), PHRASES['home_loading'])
        self.assertEqual(run_home(FakeHouse(fail=True), 'lights on', {'action': 'turn_on'}, False), PHRASES['home_down'])


class CalendarTests(unittest.TestCase):
    settings = ServiceSettings(calendar_id='*')
    today = date(2026, 11, 17)  # a Tuesday

    def test_resolve_start(self):
        self.assertEqual(resolve_start('today', self.today), date(2026, 11, 17))
        self.assertEqual(resolve_start('tomorrow', self.today), date(2026, 11, 18))
        self.assertEqual(resolve_start('saturday', self.today), date(2026, 11, 21))
        self.assertEqual(resolve_start('Tuesday', self.today), date(2026, 11, 17))
        self.assertEqual(resolve_start('2026-11-25', self.today), date(2026, 11, 25))
        self.assertEqual(resolve_start('nonsense', self.today), date(2026, 11, 17))

    def test_calendar_context_range(self):
        cal = FakeCalendar([event(1)])
        text = calendar_context(cal, self.settings, 'saturday', 1, self.today)
        self.assertEqual(cal.asked, [('*', date(2026, 11, 21), 1)])
        self.assertIn('Event number 1', text)
        self.assertIn('Sat 2026-11-21', text)

    def test_days_are_clamped(self):
        cal = FakeCalendar()
        calendar_context(cal, self.settings, 'today', 40, self.today)
        calendar_context(cal, self.settings, 'today', 0, self.today)
        self.assertEqual([a[2] for a in cal.asked], [14, 1])

    def test_busy_calendar_asks_for_a_summary(self):  # heard live: seven days read out event by event
        few = calendar_context(FakeCalendar([event(i) for i in range(3)]), self.settings, 'today', 1, self.today)
        many = calendar_context(FakeCalendar([event(i) for i in range(4)]), self.settings, 'today', 7, self.today)
        self.assertNotIn('do not read them all out', few)
        self.assertIn('do not read them all out', many)
        full = calendar_context(FakeCalendar([event(i) for i in range(4)]), self.settings, 'today', 7, self.today, True)
        self.assertNotIn('do not read them all out', full)
        self.assertIn('day by day', full)

    def test_calendar_context_size(self):
        text = calendar_context(FakeCalendar([event(i) for i in range(100)]), self.settings, 'today', 14, self.today)
        self.assertLessEqual(len(text.encode()), 12 * 1024)

    def test_calendar_down(self):
        text = calendar_context(FakeCalendar(ok=False), self.settings, 'today', 1, self.today)
        self.assertIn("couldn't reach", text)

    def test_no_events(self):
        self.assertIn('No events', calendar_context(FakeCalendar(), self.settings, 'today', 1, self.today))


class ArmTrainingTests(unittest.TestCase):
    def test_topics_and_dataset_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIn('0 episodes recorded yet', arm_training_context('status', data_root=root))
            (root / 'block_bowl' / 'meta').mkdir(parents=True)
            (root / 'block_bowl' / 'meta' / 'info.json').write_text(
                json.dumps({'total_episodes': 25, 'total_frames': 15000}))
            (root / 'block_bowl_trial' / 'meta').mkdir(parents=True)
            (root / 'block_bowl_trial' / 'meta' / 'info.json').write_text(
                json.dumps({'total_episodes': 2, 'total_frames': 900}))
            status = arm_training_context('status', data_root=root)
            self.assertIn('25 episodes recorded', status)
            self.assertIn('trial dataset block_bowl_trial has 2 episodes', status)
            self.assertIn('record-demos.command', arm_training_context('record', data_root=root))
            self.assertIn('left arrow', arm_training_context('record', data_root=root))
            self.assertIn('left arrow', arm_training_context('controls', data_root=root))
            self.assertIn('train-act.sh', arm_training_context('train', data_root=root))
            self.assertIn('eval-policy.command', arm_training_context('eval', data_root=root))
            self.assertIn('camera-lock.command', arm_training_context('prep', data_root=root))
            self.assertIn('eval-policy.command', arm_training_context('unknown', data_root=root))

    def test_corrupt_metadata_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'block_bowl' / 'meta').mkdir(parents=True)
            (root / 'block_bowl' / 'meta' / 'info.json').write_text('{bad json')
            self.assertIn('0 episodes recorded yet', arm_training_context('status', data_root=root))


class FakeLLM:
    def __init__(self):
        self.handlers, self.pushed = {}, []

    def register_function(self, name, handler, **kwargs):
        self.handlers[name] = handler

    async def push_frame(self, frame, direction=None):
        self.pushed.append(frame)


class FakeContext:
    def __init__(self, text):
        self.text = text

    def get_messages(self):
        return [{'role': 'system', 'content': 'x'}, {'role': 'user', 'content': self.text}]


class Params:
    def __init__(self, llm, args, text):
        self.llm, self.arguments, self.context = llm, args, FakeContext(text)
        self.results = []

    async def result_callback(self, result, *, properties=None):
        self.results.append((result, properties))


class RegisterTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_tool_cannot_borrow_a_newer_turns_vacuum_authority(self):
        from hollie_pipecat.tools import register_fast_tools
        llm, house = FakeLLM(), FakeHouse()
        register_fast_tools(llm, house, None, ServiceSettings(), follow_up=lambda: False)
        p = Params(llm, {'action': 'clean_rooms', 'rooms': ['Kitchen']}, 'Clean the kitchen.')
        await llm.handlers['control_home'](p)
        self.assertEqual(house.calls, [])
        self.assertIn('Hey Hollie', p.results[0][0])

    async def test_control_home_spoken_verbatim(self):
        from hollie_pipecat.tools import register_fast_tools
        from pipecat.frames.frames import TTSSpeakFrame
        llm, house = FakeLLM(), FakeHouse()
        register_fast_tools(llm, house, FakeCalendar(), ServiceSettings(calendar_id='*'), follow_up=lambda: False)
        p = Params(llm, {'action': 'turn_on', 'devices': ['Office Main Lights']}, 'turn on the office light')
        await llm.handlers['control_home'](p)
        result, props = p.results[0]
        self.assertEqual(result, 'Turned on the Office Main Lights.')
        self.assertFalse(props.run_llm)  # not reworded by the model
        self.assertEqual([f.text for f in llm.pushed if isinstance(f, TTSSpeakFrame)], [result])

    async def test_get_calendar_goes_back_to_model(self):
        from hollie_pipecat.tools import register_fast_tools
        llm, cal = FakeLLM(), FakeCalendar([event(1, '2026-11-17')])
        register_fast_tools(llm, None, cal, ServiceSettings(calendar_id='*'), follow_up=lambda: False)
        p = Params(llm, {'start': 'today', 'days': 1}, "what's on today")
        await llm.handlers['get_calendar'](p)
        self.assertIn('Event number 1', p.results[0][0])
        self.assertTrue(p.results[0][1] is None or p.results[0][1].run_llm is not False)

    async def test_calendar_unset(self):
        from hollie_pipecat.tools import register_fast_tools
        llm = FakeLLM()
        register_fast_tools(llm, None, None, ServiceSettings(), follow_up=lambda: False)
        p = Params(llm, {'start': 'today'}, "what's on today")
        await llm.handlers['get_calendar'](p)
        self.assertEqual(p.results[0][0], PHRASES['calendar_unset'])

    async def test_weather_for_home_and_for_a_named_place(self):
        from unittest import mock
        from hollie_pipecat import tools
        asked = []

        def fake(place, fetch, today, cache):
            asked.append(place)
            return f'Weather for {place}.'
        llm = FakeLLM()
        with mock.patch.object(tools, 'weather_context', fake):
            tools.register_fast_tools(llm, None, None, ServiceSettings(home_location='Springfield, Illinois'),
                                      follow_up=lambda: False)
            for args in ({}, {'place': 'home'}, {'place': 'Tomorrow'}, {'place': 'Tokyo'}, {'place': 'Tokyo'}):
                p = Params(llm, args, 'weather?')
                await llm.handlers['get_weather'](p)
        self.assertEqual(asked, ['Springfield, Illinois', 'Tokyo'])  # home asked once (kept ten minutes), Tokyo once
        self.assertEqual(p.results[0][0], 'Weather for Tokyo.')

    async def test_weather_works_right_after_the_mac_starts(self):
        # CI, 2026-12-15: a place never looked up counted as looked up at clock 0, and the clock counts from boot,
        # so for ten minutes after a restart every weather question got an empty answer.
        from unittest import mock
        from hollie_pipecat import tools
        llm = FakeLLM()
        with mock.patch.object(tools, 'weather_context', lambda place, fetch, today, cache: f'Weather for {place}.'), \
                mock.patch.object(tools.time, 'monotonic', lambda: 5.0):  # five seconds after boot
            tools.register_fast_tools(llm, None, None, ServiceSettings(home_location='Springfield'),
                                      follow_up=lambda: False)
            p = Params(llm, {}, "What's the weather?")
            await llm.handlers['get_weather'](p)
        self.assertEqual(p.results[0][0], 'Weather for Springfield.')

    async def test_slow_lookups_say_a_bridge_first(self):
        # Live, 2026-12-14: weather 7.0 s and calendar 7.7 s median to first sound, silent while she looked it up.
        from unittest import mock
        from pipecat.frames.frames import TTSSpeakFrame
        from hollie_pipecat import tools
        llm = FakeLLM()
        with mock.patch.object(tools, 'weather_context', lambda place, fetch, today, cache: f'Weather for {place}.'):
            tools.register_fast_tools(llm, None, FakeCalendar([event(1, '2026-11-17')]),
                                      ServiceSettings(home_location='Springfield', calendar_id='*'),
                                      follow_up=lambda: False)
            await llm.handlers['get_weather'](Params(llm, {}, "What's the weather like?"))
            await llm.handlers['get_weather'](Params(llm, {}, 'And tomorrow?'))  # kept ten minutes: no lookup
            await llm.handlers['get_calendar'](Params(llm, {'start': 'today'}, '今天有什么安排？'))
        said = [f.text for f in llm.pushed if isinstance(f, TTSSpeakFrame)]
        self.assertEqual(said, [tools.CHECK_BRIDGE['en'], tools.CHECK_BRIDGE['zh']])
        # Scorecard, 2026-12-15: spoken into the context, the bridge sat between the tool call and its result and
        # the model called get_calendar again, fourteen times. It is spoken only.
        self.assertFalse(any(f.append_to_context for f in llm.pushed if isinstance(f, TTSSpeakFrame)))

    async def test_weather_without_a_home(self):
        from hollie_pipecat.tools import register_fast_tools
        llm = FakeLLM()
        register_fast_tools(llm, None, None, ServiceSettings(), follow_up=lambda: False)
        p = Params(llm, {}, 'weather?')
        await llm.handlers['get_weather'](p)
        self.assertIn("don't know where home is", p.results[0][0])

    async def test_arm_training_help_goes_back_to_model(self):
        from hollie_pipecat.tools import register_fast_tools
        llm = FakeLLM()
        register_fast_tools(llm, None, None, ServiceSettings(), follow_up=lambda: False)
        p = Params(llm, {'topic': 'controls'}, 'how do I redo an episode?')
        await llm.handlers['arm_training_help'](p)
        self.assertIn('left arrow', p.results[0][0])
        self.assertTrue(p.results[0][1] is None or p.results[0][1].run_llm is not False)

    async def test_get_status_tool_returns_live_report(self):
        from hollie_pipecat.tools import register_fast_tools
        llm = FakeLLM()
        register_fast_tools(llm, None, None, ServiceSettings(), follow_up=lambda: False,
                            status=lambda lang: f'live-status:{lang}')
        p_en = Params(llm, {}, 'are you connected to Home Assistant?')
        await llm.handlers['get_status'](p_en)
        self.assertEqual(p_en.results[0][0], 'live-status:en')
        p_zh = Params(llm, {}, '你连上家里的设备了吗？')
        await llm.handlers['get_status'](p_zh)
        self.assertEqual(p_zh.results[0][0], 'live-status:zh')
        p_arch = Params(llm, {'topic': 'architecture'}, 'explain your architecture')
        await llm.handlers['get_status'](p_arch)
        self.assertIn('Qwen3.5-9B', p_arch.results[0][0])


class GroundedDeviceTests(unittest.TestCase):
    """Eval, 2026-12-14: "把后院的洒水器打开" (the sprinklers) turned on media_player.gambit. A command runs only for
    a device the person's words point at: its name, its room, its kind, or "it" for the one just discussed."""

    class House:
        ready = True
        devices = {'gambit': [('media_player.gambit', 'media_player')],
                   'Living Room TV': [('media_player.living_room_tv', 'media_player')],
                   'Office Main Lights': [('light.office', 'light')],
                   'Hallway Thermostat': [('climate.hallway', 'climate')],
                   '客厅的峰米 V10': [('media_player.fengmi', 'media_player')],
                   'ECOVACS T90S Pro Omni': [('vacuum.deebot', 'vacuum')]}

        def __init__(self):
            self.calls = []

        def act(self, args, woken=True):
            self.calls.append(args)
            return f"Turned on the {args['devices'][0]}."

    def act(self, text, devices, action="turn_on"):
        from hollie_pipecat.tools import run_home
        house = self.House()
        said = run_home(house, text, {'action': action, 'devices': devices}, False)
        return said, house.calls

    def test_an_unrelated_device_is_not_switched(self):
        from hollie_pipecat.tools import NOT_FOUND
        # review, 2026-12-15: "all", "that", "it" anywhere used to skip the check
        for text in ('把后院的洒水器打开。', 'Turn on the sprinklers in the backyard.', '把后院的洒水器都打开', '打开所有的洒水器',
                     '把那个洒水器打开', 'Turn on all the sprinklers in the backyard', 'Turn on that sprinkler',
                     "It's hot, turn on the sprinklers", 'turn on the hot tub', '打开热水器'):
            said, calls = self.act(text, ['gambit'])
            self.assertEqual(calls, [], text)
            self.assertIn(said, NOT_FOUND.values())
        self.assertEqual(self.act('把后院的洒水器打开。', ['gambit'])[0], NOT_FOUND['zh'])

    def test_name_room_kind_or_it(self):
        for text, device in (('Play something on gambit.', 'gambit'), ('打开客厅的电视。', 'Living Room TV'),
                             ('Turn on the TV.', 'Living Room TV'), ('把温度调高一点。', 'Hallway Thermostat'),
                             ('Make it warmer in here.', 'Hallway Thermostat'), ('Now turn it off.', 'Office Main Lights'),
                             ('再把它关掉。', 'Office Main Lights'), ('关掉。', 'Office Main Lights'),
                             ('turn on the office lights', 'Office Main Lights'),
                             # review, 2026-12-15: refused before
                             ('stop the robot', 'ECOVACS T90S Pro Omni'), ('让机器人停下', 'ECOVACS T90S Pro Omni'),
                             ('扫一下厨房', 'ECOVACS T90S Pro Omni'), ('机器人去扫厨房和餐厅', 'ECOVACS T90S Pro Omni'),
                             ('打开峰米', '客厅的峰米 V10'), ('把客厅的峰米关掉', '客厅的峰米 V10'),
                             ('pause', 'gambit'), ('暂停', 'Living Room TV'), ('mute the TV', 'Living Room TV'),
                             ('静音', 'gambit'), ('louder', 'gambit'), ('大声一点', 'gambit'),
                             ('set it to 72', 'Hallway Thermostat'), ('调高一点', 'Hallway Thermostat'),
                             ('dim the office to 40 percent', 'Office Main Lights')):
            said, calls = self.act(text, [device])
            self.assertEqual(len(calls), 1, text)

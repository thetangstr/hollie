from datetime import date
import json
import unittest

from hollie_assistant.calendar import CalendarDay
from hollie_assistant.house import HouseError
from hollie_assistant.service import PHRASES
from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.brain import SYSTEM, tool_schemas
from hollie_pipecat.tools import calendar_context, resolve_start, run_home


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
        self.assertEqual(set(names(None)), {'get_calendar', 'get_weather', 'look', 'ask_big_brain'})


class HomeTests(unittest.TestCase):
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

    async def test_weather_without_a_home(self):
        from hollie_pipecat.tools import register_fast_tools
        llm = FakeLLM()
        register_fast_tools(llm, None, None, ServiceSettings(), follow_up=lambda: False)
        p = Params(llm, {}, 'weather?')
        await llm.handlers['get_weather'](p)
        self.assertIn("don't know where home is", p.results[0][0])

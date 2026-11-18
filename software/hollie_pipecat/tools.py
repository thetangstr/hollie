"""The fast brain's quick tools: house control (Hollie's own checked action) and the calendar (answered locally from
the events, which stay inside the house)."""
import asyncio
from datetime import date, timedelta
import time

from pipecat.frames.frames import FunctionCallResultProperties, TTSSpeakFrame

from hollie_assistant.calendar_speech import calendar_lines, local_day
from hollie_assistant.house import HouseError, blocked
from hollie_assistant.service import PHRASES

from .weather import fetch_json, weather_context

MAX_CALENDAR_BYTES = 12 * 1024  # the Studio proxy takes 64 KB per request
MORE = '(more events not shown)\n'
NOT_PLACES = {'home', 'here', 'house', 'local', 'outside', 'now', 'today', 'tonight', 'tomorrow', 'weekend',
              'this weekend', '家', '这里', '今天', '明天'}  # the model sometimes fills 'place' with these
DETAIL = ('The person asked to hear everything: go through the events day by day in plain spoken sentences. No lists, '
          'no markdown.')
SUMMARIZE = ('There are many events: do not read them all out. If the person asked about something specific, answer '
             'just that. Otherwise say how many events there are and name only the two or three that matter most '
             '(appointments and one-off events before daily routines), in at most two plain sentences, then ask if '
             'they want to hear the rest. No lists, no markdown.')
WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')


def run_home(house, text, args, follow_up):
    """What Hollie says for a house command. Never anything that touches the garage, alarms, locks, cameras or oven;
    no thermostat changes or vacuum runs from follow-up speech (house.act enforces that with woken=False)."""
    if blocked(text) or any(blocked(str(d)) for d in (args or {}).get('devices', []) or []):
        return PHRASES['home_blocked']
    if house is None:
        return PHRASES['home_unset']
    if not house.ready:
        return PHRASES['home_loading']
    try:
        return house.act(args or {}, woken=not follow_up)
    except HouseError:
        return PHRASES['home_down']


def resolve_start(start, today):
    s = str(start or '').strip().lower()
    if s == 'tomorrow':
        return today + timedelta(days=1)
    if s in WEEKDAYS:
        return today + timedelta(days=(WEEKDAYS.index(s) - today.weekday()) % 7)
    try:
        return date.fromisoformat(s)
    except ValueError:
        return today


def calendar_context(service, settings, start, days, today, detail=False):
    """The events in the range, as plain lines for the fast brain to answer from."""
    first = resolve_start(start, today)
    try:
        days = min(max(int(days), 1), 14)
    except (TypeError, ValueError):
        days = 1
    events = service.list_range(settings.calendar_id, first, days, settings.timezone)
    if not events.ok:
        return "I couldn't reach the family calendar just now."
    head = (f'Calendar events from {first:%a %Y-%m-%d} for {days} day{"s" if days > 1 else ""} '
            f'(today is {today:%A %Y-%m-%d}; times are local). Answer only from these; if the answer is not here, '
            'say it is not on the calendar. ' + (DETAIL if detail else SUMMARIZE if len(events.events) > 3 else '') + '\n')
    text = head
    for line in calendar_lines(events.events, settings.timezone) or ['No events.']:
        if len((text + line + '\n' + MORE).encode()) > MAX_CALENDAR_BYTES:
            return text + MORE
        text += line + '\n'
    return text


def _last_user_text(context):
    for m in reversed(context.get_messages()):
        if m.get('role') == 'user' and isinstance(m.get('content'), str):
            return m['content']
    return ''


def register_fast_tools(llm, house, calendar, settings, follow_up):
    async def control_home(params):
        said = await asyncio.to_thread(run_home, house, _last_user_text(params.context), params.arguments,
                                       follow_up())
        await params.llm.push_frame(TTSSpeakFrame(said))  # Hollie's own words: the model doesn't reword them
        await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))

    async def get_calendar(params):
        if not settings.calendar_id or calendar is None:
            await params.result_callback(PHRASES['calendar_unset'])
            return
        today = local_day(0, settings.timezone)
        text = await asyncio.to_thread(calendar_context, calendar, settings, params.arguments.get('start', 'today'),
                                       params.arguments.get('days', 1), today,
                                       params.arguments.get('detail') is True)
        await params.result_callback(text)

    places, recent = {}, {}  # place -> coordinates; place -> (when, forecast) for ten minutes

    async def get_weather(params):
        place = str(params.arguments.get('place') or '').strip()
        if not place or place.lower() in NOT_PLACES or place.lower() in WEEKDAYS:
            place = settings.home_location
        if not place:
            await params.result_callback("I don't know where home is yet.")
            return
        when, text = recent.get(place, (0.0, ''))
        if time.monotonic() - when > 600:
            text = await asyncio.to_thread(weather_context, place, fetch_json, local_day(0, settings.timezone), places)
            if text.startswith('Weather for'):
                recent[place] = (time.monotonic(), text)
        await params.result_callback(text)

    llm.register_function('control_home', control_home)
    llm.register_function('get_weather', get_weather)
    llm.register_function('get_calendar', get_calendar)

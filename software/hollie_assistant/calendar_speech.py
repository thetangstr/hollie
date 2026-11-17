"""Fixed-template spoken summaries of a Family calendar day. No model involved."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MAX_LISTED = 6


def local_day(offset, timezone_name, now=None):
    zone = ZoneInfo(timezone_name)
    now = (now or datetime.now(zone)).astimezone(zone)
    return now.date() + timedelta(days=offset)


def spoken_time(iso, timezone_name):
    t = datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(ZoneInfo(timezone_name))
    if (t.hour, t.minute) == (12, 0):
        return 'noon'
    if (t.hour, t.minute) == (0, 0):
        return 'midnight'
    hour = t.hour % 12 or 12
    suffix = 'AM' if t.hour < 12 else 'PM'
    return f'{hour} {suffix}' if t.minute == 0 else f'{hour}:{t.minute:02d} {suffix}'


def _item(event, day, timezone_name):
    summary = event['summary']
    if event['all_day']:
        return f'{summary}, all day'
    start = datetime.fromisoformat(event['start'].replace('Z', '+00:00')).astimezone(ZoneInfo(timezone_name))
    if start.date() < day:
        return f'{summary}, continuing from earlier'
    return f"{summary} at {spoken_time(event['start'], timezone_name)}"


def _sort_key(event):
    if event['all_day']:
        return (0, '')
    return (1, datetime.fromisoformat(event['start'].replace('Z', '+00:00')).timestamp())


def say_day(day, when):
    if not day.ok:
        return "I couldn't reach the family calendar just now."
    if not day.events:
        return f"There's nothing on the family calendar {when}."
    d = date.fromisoformat(day.day)
    events = sorted(day.events, key=_sort_key)
    items = [_item(e, d, day.timezone) for e in events[:MAX_LISTED]]
    n = len(events)
    text = f"{when.capitalize()} the family calendar has {n} event{'s' if n != 1 else ''}: " + '; '.join(items)
    if n > MAX_LISTED:
        return text + f'; and {n - MAX_LISTED} more.'
    return text + '.'


def calendar_lines(events, timezone_name):
    """One plain line per event, local time, for the brain to answer calendar questions from."""
    lines = []
    for e in sorted(events, key=lambda e: e['start']):
        if e.get('all_day'):
            first, last = date.fromisoformat(e['start'][:10]), date.fromisoformat(e['end'][:10]) - timedelta(days=1)
            when = f"{first:%a %Y-%m-%d}" + (f" through {last:%a %Y-%m-%d}" if last > first else '') + ' all day'
        else:
            tz = ZoneInfo(timezone_name)
            start = datetime.fromisoformat(e['start'].replace('Z', '+00:00')).astimezone(tz)
            end = datetime.fromisoformat(e['end'].replace('Z', '+00:00')).astimezone(tz)
            end_day = f"{end:%a %Y-%m-%d} " if end.date() != start.date() else ''
            when = (f"{start:%a %Y-%m-%d} {spoken_time(e['start'], timezone_name)} to "
                    f"{end_day}{spoken_time(e['end'], timezone_name)}")
        flat = lambda s: ' '.join(str(s).split())  # event text can't start new instruction lines
        where = f" (at {flat(e['location'])})" if e.get('location') else ''
        source = f" [{flat(e['calendar'])} calendar]" if e.get('calendar') else ''
        lines.append(f"{when}: {flat(e['summary'])}{where}{source}")
    return lines

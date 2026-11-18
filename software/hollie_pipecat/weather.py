"""Weather for the fast brain, straight from Open-Meteo (free, no account): now, the week ahead, sunrise and sunset.
What leaves the house: the home town's name and coordinates, or the name of a town the person asked about."""
from datetime import date, datetime
import json
from urllib.parse import urlencode
from urllib.request import urlopen

GEOCODE = 'https://geocoding-api.open-meteo.com/v1/search?'
FORECAST = 'https://api.open-meteo.com/v1/forecast?'
WORDS = {0: 'clear', 1: 'mostly clear', 2: 'partly cloudy', 3: 'cloudy', 45: 'fog', 48: 'freezing fog',
         51: 'light drizzle', 53: 'drizzle', 55: 'heavy drizzle', 56: 'freezing drizzle', 57: 'freezing drizzle',
         61: 'light rain', 63: 'rain', 65: 'heavy rain', 66: 'freezing rain', 67: 'freezing rain',
         71: 'light snow', 73: 'snow', 75: 'heavy snow', 77: 'snow grains', 80: 'light showers', 81: 'showers',
         82: 'heavy showers', 85: 'snow showers', 86: 'heavy snow showers', 95: 'thunderstorms',
         96: 'thunderstorms with hail', 99: 'thunderstorms with hail'}  # WMO weather codes


def fetch_json(url, timeout_s=4.0):
    with urlopen(url, timeout=timeout_s) as f:
        return json.load(f)


def describe(code):
    return WORDS.get(code, 'mixed weather')


def locate(place, fetch, cache):
    """(latitude, longitude, name) for 'Town' or 'Town, Region', or None. Looked up once per place."""
    if place not in cache:
        town, _, region = (p.strip() for p in place.partition(','))
        found = fetch(GEOCODE + urlencode({'name': town, 'count': 5})).get('results') or []
        if not found:
            return None
        best = next((r for r in found if region and region.lower() in (str(r.get('admin1', '')).lower(),
                                                                       str(r.get('country', '')).lower())), found[0])
        cache[place] = (best['latitude'], best['longitude'], best['name'])
    return cache[place]


def _clock(stamp):
    return datetime.fromisoformat(stamp).strftime('%I:%M %p').lstrip('0')


def weather_context(place, fetch, today, cache):
    """The weather as plain lines for the fast brain to answer from."""
    try:
        where = locate(place, fetch, cache)
        if where is None:
            return f"I couldn't find a place called {place}."
        lat, lon, name = where
        data = fetch(FORECAST + urlencode({
            'latitude': lat, 'longitude': lon, 'current': 'temperature_2m,weather_code,wind_speed_10m',
            'daily': 'weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset',
            'temperature_unit': 'fahrenheit', 'wind_speed_unit': 'mph', 'timezone': 'auto', 'forecast_days': 7}))
        now, daily = data['current'], data['daily']
        lines = [f'Weather for {name}. Answer only from this.',
                 f"Now: {now['temperature_2m']:.0f}°F, {describe(now['weather_code'])}, "
                 f"wind {now['wind_speed_10m']:.0f} mph."]
        for i, day in enumerate(daily['time']):
            weekday = date.fromisoformat(day).strftime('%A')
            label = {0: f'Today ({weekday})', 1: f'Tomorrow ({weekday})'}.get((date.fromisoformat(day) - today).days,
                                                                               weekday)
            facts = [describe(daily['weather_code'][i])]
            for name, value, unit in (('high', daily['temperature_2m_max'][i], '°F'),
                                      ('low', daily['temperature_2m_min'][i], '°F')):
                if value is not None:  # the service leaves gaps now and then
                    facts.append(f'{name} {value:.0f}{unit}')
            if daily['precipitation_probability_max'][i] is not None:
                facts.append(f"{daily['precipitation_probability_max'][i]}% chance of rain")
            lines.append(f"{label}: {', '.join(facts)}.")
        lines.append(f"Sunrise {_clock(daily['sunrise'][0])}, sunset {_clock(daily['sunset'][0])} today.")
        return '\n'.join(lines)
    except Exception:  # offline, or an answer in a shape we don't know
        return "I couldn't reach the weather service just now."

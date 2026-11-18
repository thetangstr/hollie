from datetime import date
import unittest

from hollie_pipecat.weather import describe, locate, weather_context

PLACES = {'results': [
    {'name': 'Springfield', 'latitude': 10.2, 'longitude': -66.2, 'country': 'Venezuela', 'admin1': 'Miranda'},
    {'name': 'Springfield', 'latitude': 39.78, 'longitude': -89.65, 'country': 'United States', 'admin1': 'Illinois'}]}
FORECAST = {
    'current': {'temperature_2m': 55.1, 'weather_code': 65, 'wind_speed_10m': 18.9},
    'daily': {'time': ['2026-11-18', '2026-11-19', '2026-11-20'], 'weather_code': [65, 63, 2],
              'temperature_2m_max': [58.8, 54.4, 56.4], 'temperature_2m_min': [49.1, 46.3, 45.7],
              'precipitation_probability_max': [100, 92, 10], 'sunrise': ['2026-11-18T06:50', 'x', 'x'],
              'sunset': ['2026-11-18T16:55', 'x', 'x']}}


class Web:
    def __init__(self, fail=False):
        self.urls, self.fail = [], fail

    def __call__(self, url):
        self.urls.append(url)
        if self.fail:
            raise OSError('offline')
        return PLACES if 'geocoding' in url else FORECAST


class WeatherTests(unittest.TestCase):
    def test_home_is_matched_by_region(self):
        self.assertEqual(locate('Springfield, Illinois', Web(), {}), (39.78, -89.65, 'Springfield'))

    def test_place_is_looked_up_once(self):
        web, cache = Web(), {}
        locate('Springfield, Illinois', web, cache)
        locate('Springfield, Illinois', web, cache)
        self.assertEqual(len(web.urls), 1)

    def test_unknown_place(self):
        self.assertIsNone(locate('Nowhereville', lambda url: {}, {}))

    def test_context_has_now_today_and_tomorrow(self):
        web = Web()
        text = weather_context('Springfield, Illinois', web, date(2026, 11, 18), {})
        self.assertIn('Springfield', text)
        self.assertIn('Now: 55°F, heavy rain, wind 19 mph', text)
        self.assertIn('Today (Wednesday): heavy rain, high 59°F, low 49°F, 100% chance of rain', text)
        self.assertIn('Tomorrow (Thursday): rain, high 54°F, low 46°F, 92% chance of rain', text)
        self.assertIn('Friday: partly cloudy', text)
        self.assertIn('Sunrise 6:50 AM, sunset 4:55 PM', text)
        self.assertIn('latitude=39.78', web.urls[-1])
        self.assertIn('fahrenheit', web.urls[-1])

    def test_service_down_says_so(self):
        self.assertIn("couldn't reach the weather", weather_context('Springfield, Illinois', Web(fail=True),
                                                                    date(2026, 11, 18), {}))

    def test_unknown_place_says_so(self):
        self.assertIn("couldn't find", weather_context('Nowhereville', lambda url: {}, date(2026, 11, 18), {}))

    def test_a_missing_number_does_not_lose_the_whole_forecast(self):
        import copy
        forecast = copy.deepcopy(FORECAST)
        forecast['daily']['temperature_2m_max'][2] = None
        forecast['daily']['precipitation_probability_max'][1] = None
        text = weather_context('Springfield, Illinois', lambda url: PLACES if 'geocoding' in url else forecast,
                               date(2026, 11, 18), {})
        self.assertIn('Today (Wednesday): heavy rain, high 59°F', text)
        self.assertIn('Friday: partly cloudy, low 46°F', text)

    def test_every_code_has_words(self):
        for code in (0, 1, 2, 3, 45, 48, 51, 53, 55, 61, 63, 65, 71, 73, 75, 80, 81, 82, 95, 96, 99, 1234):
            self.assertTrue(describe(code))

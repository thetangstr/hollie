import io
import json
import unittest
from urllib.error import URLError

from hollie_assistant.house import House, HouseError

STATES = [
    {'entity_id': 'light.office', 'state': 'off', 'attributes': {'friendly_name': 'Office Main Lights'}},
    {'entity_id': 'light.kitchen', 'state': 'on', 'attributes': {'friendly_name': 'Kitchen Main Lights'}},
    {'entity_id': 'light.oven', 'state': 'off', 'attributes': {'friendly_name': 'Oven / microwave Light'}},
    {'entity_id': 'climate.hall', 'state': 'heat',
     'attributes': {'friendly_name': 'Hallway Thermostat', 'temperature': 70, 'current_temperature': 68}},
    {'entity_id': 'media_player.hall_a', 'state': 'playing', 'attributes': {'friendly_name': 'Hallway speaker'}},
    {'entity_id': 'media_player.hall_b', 'state': 'idle', 'attributes': {'friendly_name': 'Hallway speaker'}},
    {'entity_id': 'vacuum.robo', 'state': 'docked', 'attributes': {'friendly_name': 'Robo Vac'}},
    {'entity_id': 'cover.garage', 'state': 'closed', 'attributes': {'friendly_name': 'Garage Door'}},
    {'entity_id': 'switch.side_cam', 'state': 'on', 'attributes': {'friendly_name': 'Side Door Camera enabled'}},
    {'entity_id': 'alarm_control_panel.front', 'state': 'armed', 'attributes': {'friendly_name': 'Front Alarm'}},
]
MAPS = {'service_response': {'vacuum.robo': {'maps': [{'flag': 0, 'name': '',
                                                       'rooms': {'16': 'Kitchen', '19': 'Living room'}}]}}}


class FakeHA:
    def __init__(self, fail=False):
        self.posts, self.fail = [], fail
    def __call__(self, request, timeout):
        if self.fail:
            raise URLError('down')
        path = request.full_url.split(':8123')[1]
        if path == '/api/states':
            return io.BytesIO(json.dumps(STATES).encode())
        if path.startswith('/api/services/roborock/get_maps'):
            return io.BytesIO(json.dumps(MAPS).encode())
        self.posts.append((path, json.loads(request.data)))
        return io.BytesIO(b'[]')


def house(fail=False):
    ha = FakeHA()
    h = House('http://ha:8123', 'tok', opener=ha)
    h.refresh()
    ha.fail = fail
    return h, ha


class CatalogTests(unittest.TestCase):
    def test_only_allowed_kinds_and_never_blocked_names(self):
        h, _ = house()
        self.assertEqual(sorted(h.devices), ['Hallway Thermostat', 'Hallway speaker', 'Kitchen Main Lights',
                                             'Office Main Lights', 'Robo Vac'])
        self.assertEqual(h.rooms, {'Kitchen': ('vacuum.robo', 16), 'Living room': ('vacuum.robo', 19)})
        self.assertTrue(h.ready)

    def test_the_tool_lists_devices_rooms_and_actions(self):
        h, _ = house()
        fn = h.tool()['function']
        self.assertEqual(fn['name'], 'control_home')
        props = fn['parameters']['properties']
        self.assertEqual(sorted(props['devices']['items']['enum']), sorted(h.devices))
        self.assertEqual(props['rooms']['items']['enum'], ['Kitchen', 'Living room'])
        self.assertIn('clean_rooms', props['action']['enum'])
        self.assertEqual(fn['parameters']['required'], ['action'])

    def test_the_tool_says_which_device_is_the_vacuum_and_the_thermostat(self):
        h, _ = house()
        text = h.tool()['function']['description']
        self.assertIn('The robot vacuum is called Robo Vac.', text)
        self.assertIn('The thermostat is called Hallway Thermostat.', text)

    def test_failed_refresh_keeps_the_last_catalog(self):
        h, ha = house()
        ha.fail = True
        self.assertFalse(h.refresh())
        self.assertIn('Office Main Lights', h.devices)

    def test_not_ready_before_a_catalog(self):
        self.assertFalse(House('http://ha:8123', 't', opener=FakeHA(fail=True)).ready)


class ActTests(unittest.TestCase):
    def act(self, args):
        h, ha = house()
        return h.act(args), ha.posts

    def test_light_off(self):
        said, posts = self.act({'action': 'turn_off', 'devices': ['Office Main Lights']})
        self.assertEqual(posts, [('/api/services/light/turn_off', {'entity_id': ['light.office']})])
        self.assertEqual(said, 'Turned off the Office Main Lights.')

    def test_dim(self):
        said, posts = self.act({'action': 'dim', 'devices': ['Kitchen Main Lights'], 'value': 30})
        self.assertEqual(posts, [('/api/services/light/turn_on', {'entity_id': ['light.kitchen'], 'brightness_pct': 30})])
        self.assertEqual(said, 'Set the Kitchen Main Lights to 30 percent.')

    def test_thermostat(self):
        said, posts = self.act({'action': 'set_temperature', 'devices': ['Hallway Thermostat'], 'value': 71})
        self.assertEqual(posts, [('/api/services/climate/set_temperature',
                                  {'entity_id': ['climate.hall'], 'temperature': 71})])
        self.assertEqual(said, 'Set the Hallway Thermostat to 71 degrees.')

    def test_same_name_acts_on_every_matching_device(self):
        said, posts = self.act({'action': 'volume', 'devices': ['Hallway speaker'], 'value': 30})
        self.assertEqual(posts, [('/api/services/media_player/volume_set',
                                  {'entity_id': ['media_player.hall_a', 'media_player.hall_b'], 'volume_level': 0.3})])

    def test_clean_rooms(self):
        said, posts = self.act({'action': 'clean_rooms', 'rooms': ['Kitchen', 'Living room']})
        self.assertEqual(posts, [('/api/services/vacuum/send_command',
                                  {'entity_id': ['vacuum.robo'], 'command': 'app_segment_clean', 'params': [16, 19]})])
        self.assertEqual(said, 'Cleaning the Kitchen and the Living room.')

    def test_vacuum_start_stop_dock_need_no_device_name(self):
        for action, service, said in (('start', 'start', 'Started the Robo Vac.'), ('stop', 'stop', 'Stopped the Robo Vac.'),
                                      ('dock', 'return_to_base', 'Sent the Robo Vac back to its dock.')):
            with self.subTest(action=action):
                got, posts = self.act({'action': action})
                self.assertEqual(posts, [(f'/api/services/vacuum/{service}', {'entity_id': ['vacuum.robo']})])
                self.assertEqual(got, said)

    def test_the_only_thermostat_is_assumed(self):
        said, posts = self.act({'action': 'set_temperature', 'value': 72})
        self.assertEqual(posts, [('/api/services/climate/set_temperature',
                                  {'entity_id': ['climate.hall'], 'temperature': 72})])

    def test_lights_are_never_assumed(self):
        self.assertEqual(self.act({'action': 'turn_off'}), ('Which one?', []))

    def test_status_of_a_device(self):
        said, posts = self.act({'action': 'status', 'devices': ['Office Main Lights', 'Hallway Thermostat']})
        self.assertEqual(posts, [])
        self.assertEqual(said, "The Office Main Lights are off. The Hallway Thermostat is set to 70 degrees; it's 68 now.")

    def test_which_lights_are_on(self):
        said, _ = self.act({'action': 'status'})
        self.assertEqual(said, 'These lights are on: Kitchen Main Lights.')

    def test_nothing_is_sent_for_a_bad_request(self):
        for args, said in (({'action': 'turn_on', 'devices': ['Garage Door']}, "I couldn't find that device."),
                           ({'action': 'turn_on', 'devices': ['Front Alarm']}, "I couldn't find that device."),
                           ({'action': 'set_temperature', 'devices': ['Office Main Lights'], 'value': 70},
                            "I can't do that with the Office Main Lights."),
                           ({'action': 'set_temperature', 'devices': ['Hallway Thermostat'], 'value': 95},
                            'The thermostat can be set between 50 and 85 degrees.'),
                           ({'action': 'clean_rooms', 'rooms': ['Garage']}, "I don't know that room."),
                           ({'action': 'explode'}, "I couldn't work out what to do."),
                           ({'action': 'turn_on'}, 'Which one?')):
            with self.subTest(args=args):
                got, posts = self.act(args)
                self.assertEqual((got, posts), (said, []))

    def test_unreachable_home_assistant_raises(self):
        h, _ = house(fail=True)
        with self.assertRaises(HouseError):
            h.act({'action': 'turn_on', 'devices': ['Office Main Lights']})

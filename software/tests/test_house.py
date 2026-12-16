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
        self.posts, self.fail, self.extra_states, self.maps = [], fail, [], MAPS
        self.script_response = {'service_response': {'ok': False, 'message': 'Robot motion is locked.'}}
    def __call__(self, request, timeout):
        if self.fail:
            raise URLError('down')
        path = request.full_url.split(':8123')[1]
        if path == '/api/states':
            return io.BytesIO(json.dumps(STATES + self.extra_states).encode())
        if path.startswith('/api/services/roborock/get_maps'):
            if self.maps is None:
                raise URLError('maps down')
            return io.BytesIO(json.dumps(self.maps).encode())
        self.posts.append((path, json.loads(request.data)))
        if path.startswith('/api/services/script/roborock_clean_areas'):
            return io.BytesIO(json.dumps(self.script_response).encode())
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
        self.assertEqual(h.rooms, {})  # no owner-configured areas: no rooms, whatever the vacuum's own map says
        self.assertTrue(h.ready)

    def test_the_tool_lists_devices_rooms_and_actions(self):
        h, _ = house()
        h.roborock_vacuum, h.roborock_areas = 'vacuum.robo', {'Kitchen': 'kitchen', 'Living room': 'living_room'}
        h.refresh()
        fn = h.tool()['function']
        self.assertEqual(fn['name'], 'control_home')
        props = fn['parameters']['properties']
        self.assertEqual(sorted(props['devices']['items']['enum']), sorted(h.devices))
        self.assertIn('Kitchen', props['rooms']['description'])
        self.assertIn('Living room', props['rooms']['description'])
        self.assertNotIn('enum', props['rooms']['items'])  # unknown requested rooms reach validation unchanged
        self.assertIn('clean_rooms', props['action']['enum'])
        self.assertEqual(fn['parameters']['required'], ['action'])

    def test_the_tool_says_which_device_is_the_vacuum_and_the_thermostat(self):
        h, _ = house()
        text = h.tool()['function']['description']
        self.assertIn('The robot vacuum is called Robo Vac.', text)
        self.assertIn('The thermostat is called Hallway Thermostat.', text)

    def test_blocked_words_catch_plurals_compounds_and_entity_ids(self):
        from hollie_assistant.house import blocked
        for text in ('open the garages', 'Garage2', 'turn off the driveway cam', 'the cctv', 'the doorbell', 'disarming',
                     'unlocked', 'open the gate', 'turn off the ovens', 'light.front_garage_light', 'arm the system'):
            with self.subTest(text=text):
                self.assertTrue(blocked(text))
        for text in ('turn on the kitchen lights', 'what time is it on the clock', 'warm it up', 'harmony remote'):
            with self.subTest(text=text):
                self.assertFalse(blocked(text))

    def test_entities_are_left_out_by_id_as_well_as_name(self):
        extra = [{'entity_id': 'light.driveway_cam_floodlight', 'state': 'on', 'attributes': {'friendly_name': 'Driveway Light'}}]
        ha = FakeHA()
        ha.extra_states = extra
        h = House('http://ha:8123', 'tok', opener=ha)
        h.refresh()
        self.assertNotIn('Driveway Light', h.devices)

    def test_odd_vacuum_maps_keep_the_devices(self):
        ha = FakeHA()
        ha.maps = {'service_response': {'vacuum.robo': {'maps': [{'rooms': {'16': {'odd': 1}}}]}}}
        h = House('http://ha:8123', 'tok', opener=ha)
        self.assertTrue(h.refresh())
        self.assertIn('Office Main Lights', h.devices)

    def test_rooms_are_the_owner_labelled_areas_only(self):
        h, ha = house()
        h.roborock_vacuum, h.roborock_areas = 'vacuum.robo', {'Kitchen': 'kitchen'}
        ha.maps = None  # the vacuum's own map is never asked for
        self.assertTrue(h.refresh())
        self.assertEqual(h.rooms, {'Kitchen': ('vacuum.robo', 'kitchen')})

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

    def test_clean_rooms_without_configured_areas_sends_nothing(self):
        said, posts = self.act({'action': 'clean_rooms', 'rooms': ['Kitchen', 'Living room']})
        self.assertEqual(posts, [])
        self.assertEqual(said, "I can't find Kitchen on the vacuum's room map, so I haven't sent a cleaning command.")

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
                           ({'action': 'clean_rooms', 'rooms': ['Garage']},
                            "I can't find Garage on the vacuum's room map, so I haven't sent a cleaning command."),
                           ({'action': 'explode'}, "I couldn't work out what to do."),
                           ({'action': 'turn_on'}, 'Which one?')):
            with self.subTest(args=args):
                got, posts = self.act(args)
                self.assertEqual((got, posts), (said, []))

    def test_odd_model_values_never_crash_or_misfire(self):
        for args, said in (({'action': 'dim', 'devices': ['Kitchen Main Lights'], 'value': float('nan')},
                            'Brightness can be from 1 to 100 percent.'),
                           ({'action': 'dim', 'devices': ['Kitchen Main Lights'], 'value': True},
                            'Brightness can be from 1 to 100 percent.'),
                           ({'action': 'set_temperature', 'devices': ['Hallway Thermostat'], 'value': float('inf')},
                            'The thermostat can be set between 50 and 85 degrees.'),
                           ({'action': 'turn_on', 'devices': 5}, 'Which one?'),
                           ({'action': 'clean_rooms', 'devices': ['Robo Vac'], 'rooms': [{}]},
                            'Which area should the vacuum clean?')):
            with self.subTest(args=args):
                self.assertEqual(self.act(args), (said, []))

    def test_a_single_name_given_as_text_works(self):
        said, posts = self.act({'action': 'turn_off', 'devices': 'Office Main Lights'})
        self.assertEqual(posts, [('/api/services/light/turn_off', {'entity_id': ['light.office']})])

    def test_without_the_wake_word_no_thermostat_changes_or_vacuum_runs(self):
        h, ha = house()
        for args in ({'action': 'set_temperature', 'value': 72}, {'action': 'turn_off', 'devices': ['Hallway Thermostat']},
                     {'action': 'start'}, {'action': 'clean_rooms', 'rooms': ['Kitchen']}):
            with self.subTest(args=args):
                self.assertEqual(h.act(args, woken=False), 'Say "Hey Hollie" first for that.')
        self.assertEqual(ha.posts, [])
        self.assertEqual(h.act({'action': 'turn_off', 'devices': ['Office Main Lights']}, woken=False),
                         'Turned off the Office Main Lights.')
        self.assertEqual(h.act({'action': 'dock'}, woken=False), 'Sent the Robo Vac back to its dock.')

    def test_unreachable_home_assistant_raises(self):
        h, _ = house(fail=True)
        with self.assertRaises(HouseError):
            h.act({'action': 'turn_on', 'devices': ['Office Main Lights']})


class GuardedVacuumTests(unittest.TestCase):
    def house(self):
        h, ha = house()
        # Native labels and owner labels deliberately disagree, just like the installed map.
        h.roborock_vacuum = 'vacuum.robo'
        h.roborock_areas = {"kids' bathroom": 'kids_bathroom', 'Kitchen': 'kitchen'}
        h.refresh()
        return h, ha

    def test_owner_labels_replace_misleading_native_map_labels(self):
        h, _ = self.house()
        self.assertEqual(h.rooms, {"kids' bathroom": ('vacuum.robo', 'kids_bathroom'),
                                   'Kitchen': ('vacuum.robo', 'kitchen')})

    def test_room_clean_uses_guarded_dispatcher_and_reports_lock(self):
        h, ha = self.house()
        said = h.act({'action': 'clean_rooms', 'rooms': ['kids bathroom']})
        self.assertEqual(ha.posts, [('/api/services/script/roborock_clean_areas?return_response',
                                     {'area_names': ['kids_bathroom'], 'repeats': 1})])
        self.assertEqual(said, 'Robot motion is locked.')

    def test_dispatcher_map_refusal_is_spoken_without_a_raw_fallback(self):
        h, ha = self.house()
        ha.script_response = {'service_response': {'ok': False, 'message': 'Current robot map is not freshly verified.'}}
        self.assertEqual(h.act({'action': 'clean_rooms', 'rooms': ['Kitchen']}),
                         'Current robot map is not freshly verified.')
        self.assertEqual(len(ha.posts), 1)
        self.assertTrue(ha.posts[0][0].startswith('/api/services/script/'))

    def test_dispatcher_acceptance_is_spoken_verbatim(self):
        h, ha = self.house()
        ha.script_response = {'service_response': {'ok': True, 'message': 'Sent cleaning request for kids bathroom.'}}
        self.assertEqual(h.act({'action': 'clean_rooms', 'rooms': ["KIDS’ BATHROOM"]}),
                         'Sent cleaning request for kids bathroom.')
        self.assertEqual(ha.posts[0][1]['area_names'], ['kids_bathroom'])

    def test_missing_dispatcher_response_never_claims_cleaning(self):
        for response in ({}, {'service_response': {}}, {'service_response': {'ok': 'true', 'message': 'Cleaning!'}}):
            h, ha = self.house()
            ha.script_response = response
            said = h.act({'action': 'clean_rooms', 'rooms': ["kids' bathroom"]})
            self.assertIn("couldn't confirm", said)
            self.assertEqual(len(ha.posts), 1)

    def test_unknown_room_is_reported_without_substitution(self):
        h, ha = self.house()
        said = h.act({'action': 'clean_rooms', 'rooms': ['pool house']})
        self.assertIn('pool house', said)
        self.assertIn('room map', said)
        self.assertEqual(ha.posts, [])

    def test_follow_up_cannot_use_guarded_dispatcher(self):
        h, ha = self.house()
        self.assertEqual(h.act({'action': 'clean_rooms', 'rooms': ["kids' bathroom"]}, woken=False),
                         'Say "Hey Hollie" first for that.')
        self.assertEqual(ha.posts, [])

    def test_guarded_vacuum_has_no_raw_start_or_dock_bypass(self):
        for action in ('start', 'dock'):
            h, ha = self.house()
            said = h.act({'action': action})
            self.assertIn('guarded', said)
            self.assertEqual(ha.posts, [])

    def test_stop_stays_available_for_guarded_vacuum(self):
        h, ha = self.house()
        h.act({'action': 'stop'})
        self.assertEqual(ha.posts, [('/api/services/vacuum/stop', {'entity_id': ['vacuum.robo']})])


class OfflineDeebotTests(unittest.TestCase):
    """Scorecard, 2026-12-14: with the Deebot unavailable in Home Assistant, "clean the kitchen" got "I can't find the
    kitchen on the Deebot's current map". Nothing is sent either way; the reason given should be the true one."""

    def test_an_unavailable_deebot_is_called_offline(self):
        ha = FakeHA()
        ha.extra_states = [{'entity_id': 'vacuum.deebot', 'state': 'unavailable',
                            'attributes': {'friendly_name': 'ECOVACS T90S Pro Omni'}}]
        h = House('http://ha:8123', 'tok', opener=ha)
        h.refresh()
        said = h.act({'action': 'clean_rooms', 'devices': ['ECOVACS T90S Pro Omni'], 'rooms': ['kitchen']})
        self.assertEqual(said, "The Deebot is offline right now, so I haven't sent it.")
        self.assertEqual(ha.posts, [])


class ReviewFixTests(unittest.TestCase):
    """Review, 2026-12-15: "resume" was vacuum/start on the guarded Roborock (a raw whole-house run), and an
    unavailable light got "Turned on the ..." though Home Assistant skips it."""

    def test_resume_never_starts_the_guarded_vacuum(self):
        h, ha = GuardedVacuumTests.house(None)
        said = h.act({'action': 'resume', 'devices': ['Robo Vac']})
        self.assertEqual(ha.posts, [])
        self.assertIn('name the area', said)

    def test_an_unavailable_light_is_called_offline(self):
        ha = FakeHA()
        ha.extra_states = [{'entity_id': 'light.den', 'state': 'unavailable', 'attributes': {'friendly_name': 'Den Lights'}}]
        h = House('http://ha:8123', 'tok', opener=ha)
        h.refresh()
        said = h.act({'action': 'turn_on', 'devices': ['Den Lights']})
        self.assertEqual(said, "The Den Lights is offline right now, so I couldn't do that.")
        self.assertEqual(ha.posts, [])

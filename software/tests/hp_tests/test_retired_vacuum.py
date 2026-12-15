import io
import json
from pathlib import Path
import tempfile
import unittest

from hollie_assistant.house import House
from hollie_assistant.config import ConfigError
from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.tools import vacuum_request, run_home


class HA:
    def __init__(self):
        self.calls = []

    def __call__(self, request, timeout):
        self.calls.append((request.get_method(), request.full_url.removeprefix('http://ha'),
                           json.loads(request.data) if request.data else None))
        if request.data is None:
            return io.BytesIO(json.dumps([
                {'entity_id': 'vacuum.s7_max_ultra', 'state': 'docked',
                 'attributes': {'friendly_name': 'S7 Max Ultra'}},
                {'entity_id': 'vacuum.deebot', 'state': 'docked',
                 'attributes': {'friendly_name': 'ECOVACS T90S Pro Omni'}},
            ]).encode())
        return io.BytesIO(b'[]')


class RetiredVacuumTests(unittest.TestCase):
    def make_house(self):
        ha = HA()
        h = House('http://ha', 'test-only', opener=ha, retired_vacuums=['vacuum.s7_max_ultra'])
        return h, ha

    def test_discovered_retired_robot_is_filtered_without_vendor_probe(self):
        h, ha = self.make_house()
        self.assertTrue(h.refresh())
        self.assertEqual(h.devices, {'ECOVACS T90S Pro Omni': [('vacuum.deebot', 'vacuum')]})
        self.assertEqual(h.rooms, {})
        self.assertEqual(ha.calls, [('GET', '/api/states', None)])
        self.assertIsNone(vacuum_request('start S7', h.devices))
        self.assertIsNone(vacuum_request('send Roborock to clean kitchen', h.devices))

    def test_stale_retired_catalog_cannot_dispatch_basic_commands(self):
        for action in ('start', 'stop', 'dock'):
            for names in (None, ['Old cleaner']):
                h, ha = self.make_house()
                h.devices = {'Old cleaner': [('vacuum.s7_max_ultra', 'vacuum')]}
                args = {'action': action}
                if names is not None:
                    args['devices'] = names
                h.act(args)
                self.assertEqual(ha.calls, [])

    def test_ecovacs_named_commands_still_use_only_ecovacs(self):
        h, ha = self.make_house()
        h.refresh()
        ha.calls.clear()
        for text, action in [('start T90S', 'start'), ('pause Deebot', 'pause'),
                             ('resume Deebot', 'resume'), ('stop ECOVACS', 'stop'),
                             ('dock Deebot', 'dock')]:
            args = vacuum_request(text, h.devices)
            self.assertEqual(args, {'action': action, 'devices': ['ECOVACS T90S Pro Omni']})
            run_home(h, text, args, False)
            self.assertEqual(ha.calls[-1], ('POST', '/api/services/script/deebot_clean_kitchen_and_dining?return_response',
                                          {'operation': action}))

    def test_empty_dispatcher_never_probes_maps_or_cleans_stale_rooms(self):
        h, ha = self.make_house()
        h.devices = {'ECOVACS': [('vacuum.deebot', 'vacuum')]}
        h.rooms = {'kitchen': ('vacuum.deebot', 16)}
        self.assertEqual(h._rooms('vacuum.deebot'), {})
        h.act({'action': 'clean_rooms', 'devices': ['ECOVACS'], 'rooms': ['kitchen']})
        self.assertEqual(ha.calls, [])

    def test_retired_settings_validate_entity_ids(self):
        s = PipecatSettings(base=ServiceSettings(), retired_vacuums=['vacuum.s7_max_ultra']).validate()
        self.assertEqual(s.retired_vacuums, ['vacuum.s7_max_ultra'])
        for value in ('vacuum.s7_max_ultra', ['script.old'], ['vacuum.BAD'], [None]):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                PipecatSettings(base=ServiceSettings(), retired_vacuums=value).validate()

    def test_retiring_vacuum_does_not_block_other_home_controls(self):
        h, ha = self.make_house()
        h.devices = {'Office light': [('light.office', 'light')]}
        self.assertIn('Turned on', h.act({'action': 'turn_on', 'devices': ['Office light']}))
        self.assertEqual(ha.calls, [('POST', '/api/services/light/turn_on', {'entity_id': ['light.office']})])

    def test_empty_overlay_binding_overrides_a_legacy_base_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, extra = Path(tmp)/'base.json', Path(tmp)/'extra.json'
            base.write_text(json.dumps({'pipecat': {'roborock_vacuum': 'vacuum.s7_max_ultra',
                                                   'roborock_areas': {'kitchen': 'kitchen'}}}))
            extra.write_text(json.dumps({'roborock_vacuum': '', 'roborock_areas': {},
                                         'retired_vacuums': ['vacuum.s7_max_ultra']}))
            settings = PipecatSettings.load(base, extra)
            self.assertEqual(settings.roborock_vacuum, '')
            self.assertEqual(settings.roborock_areas, {})
            self.assertEqual(settings.retired_vacuums, ['vacuum.s7_max_ultra'])


if __name__ == '__main__':
    unittest.main()

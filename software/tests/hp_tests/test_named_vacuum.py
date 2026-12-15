"""Named vacuum routing: only HTTP is faked; parser, guards and House are real."""
import io
import json
import unittest

from hollie_assistant.house import House
from hollie_pipecat.tools import vacuum_request, run_home

STATES = [
    {'entity_id': 'vacuum.s7_max_ultra', 'state': 'docked',
     'attributes': {'friendly_name': 'Roborock S7 Max Ultra'}},
    {'entity_id': 'vacuum.discovered_deebot', 'state': 'docked',
     'attributes': {'friendly_name': 'DEEBOT TR90S'}},
]


class HA:
    def __init__(self):
        self.posts = []

    def __call__(self, request, timeout):
        if request.data is None:
            return io.BytesIO(json.dumps(STATES).encode())
        self.posts.append((request.full_url.removeprefix('http://ha'), json.loads(request.data)))
        return io.BytesIO(b'[]')


def setup_house():
    ha = HA()
    house = House('http://ha', 'test-only', opener=ha,
                  roborock_vacuum='vacuum.s7_max_ultra', roborock_areas={'kitchen': 'kitchen'})
    # Supply discovery output without invoking refresh's vendor-map requests.
    house.devices = {'Roborock S7 Max Ultra': [('vacuum.s7_max_ultra', 'vacuum')],
                     'DEEBOT TR90S': [('vacuum.discovered_deebot', 'vacuum')]}
    house.rooms = {'kitchen': ('vacuum.s7_max_ultra', 'kitchen')}
    return house, ha


class NamedVacuumTests(unittest.TestCase):
    def test_named_commands_target_only_the_discovered_ecovacs(self):
        for text, action, service in [
            ('Hey Hollie, start TR90S', 'start', 'start'),
            ('Please stop the ECOVACS', 'stop', 'stop'),
            ('Dock DEEBOT', 'dock', 'return_to_base'),
        ]:
            with self.subTest(text=text):
                h, ha = setup_house()
                args = vacuum_request(text, h.devices)
                self.assertEqual(args, {'action': action, 'devices': ['DEEBOT TR90S']})
                run_home(h, text, args, False)
                self.assertEqual(ha.posts, [(f'/api/services/vacuum/{service}',
                                            {'entity_id': ['vacuum.discovered_deebot']})])

    def test_status_is_read_only(self):
        h, ha = setup_house()
        args = vacuum_request('What is the status of DEEBOT TR90S?', h.devices)
        self.assertEqual(args, {'action': 'status', 'devices': ['DEEBOT TR90S']})
        self.assertIn('docked', run_home(h, 'status', args, False))
        self.assertEqual(ha.posts, [])

    def test_aliases_need_a_unique_ecovacs_catalog_match(self):
        h, _ = setup_house()
        for alias in ('ECOVACS', 'DEEBOT', 'TR90S', 'deebot tr90s'):
            self.assertEqual(vacuum_request('start ' + alias, h.devices),
                             {'action': 'start', 'devices': ['DEEBOT TR90S']})
        for alias in ('ECOVACS', 'DEEBOT', 'TR90S'):
            self.assertIsNone(vacuum_request('start ' + alias, {'Other vacuum': [('vacuum.other', 'vacuum')]}))
        h.devices['ECOVACS DEEBOT second'] = [('vacuum.second', 'vacuum')]
        self.assertIsNone(vacuum_request('start ECOVACS', h.devices))
        self.assertIsNone(vacuum_request('start DEEBOT', h.devices))
        self.assertEqual(vacuum_request('start TR90S', h.devices),
                         {'action': 'start', 'devices': ['DEEBOT TR90S']})

    def test_duplicate_names_never_broadcast(self):
        devices = {'DEEBOT TR90S': [('vacuum.one', 'vacuum'), ('vacuum.two', 'vacuum')]}
        self.assertIsNone(vacuum_request('start DEEBOT TR90S', devices))
        devices['ECOVACS second'] = [('vacuum.second', 'vacuum')]
        self.assertIsNone(vacuum_request('start ECOVACS', devices))

    def test_negative_reported_questions_unknown_and_room_requests_do_not_start(self):
        h, ha = setup_house()
        for text in ["Don't start TR90S", 'Do not start ECOVACS', 'He said start TR90S',
                     'The TV said start ECOVACS', 'Should I start TR90S?', 'Can you start TR90S?',
                     'Did you start TR90S?', 'start TR90S?', 'start an unknown vacuum', 'start the vacuum',
                     'start TR90S in the kitchen', 'start ECOVACS and Roborock',
                     'clean the kitchen with ECOVACS', 'send ECOVACS to clean kitchen']:
            with self.subTest(text=text):
                self.assertIsNone(vacuum_request(text, h.devices))
        self.assertEqual(ha.posts, [])

    def test_unwoken_start_cannot_move(self):
        h, ha = setup_house()
        args = vacuum_request('start TR90S', h.devices)
        self.assertIn('Hey Hollie', run_home(h, 'start TR90S', args, True))
        self.assertEqual(ha.posts, [])

    def test_model_start_and_room_cleaning_stay_blocked(self):
        h, ha = setup_house()
        for action in ('start', 'clean_rooms'):
            run_home(h, 'start TR90S', {'action': action, 'devices': ['DEEBOT TR90S'],
                                      'rooms': ['kitchen']}, False, allow_vacuum=False)
        self.assertEqual(ha.posts, [])

    def test_roborock_room_parser_and_guarded_basic_actions_are_preserved(self):
        h, ha = setup_house()
        self.assertEqual(vacuum_request('Hey Hollie, send the Roborock to clean kitchen', h.devices),
                         {'action': 'clean_rooms', 'rooms': ['kitchen'], 'devices': ['Roborock S7 Max Ultra']})
        for action in ('start', 'dock'):
            args = vacuum_request(action + ' Roborock S7 Max Ultra', h.devices)
            self.assertEqual(args, {'action': action, 'devices': ['Roborock S7 Max Ultra']})
            run_home(h, action + ' Roborock S7 Max Ultra', args, False)
        self.assertEqual(ha.posts, [])

    def test_explicit_roborock_room_command_reaches_only_guarded_script(self):
        for text in ('send the Roborock to clean kitchen', 'clean kitchen with the Roborock',
                     'S7, clean kitchen'):
            house, ha = setup_house()
            args = vacuum_request(text, house.devices)
            run_home(house, text, args, False)
            self.assertEqual(ha.posts, [('/api/services/script/roborock_clean_areas?return_response',
                                         {'area_names': ['kitchen'], 'repeats': 1})])

    def test_explicit_roborock_rooms_never_choose_unknown_ambiguous_or_unwoken_robot(self):
        house, ha = setup_house()
        text = 'send the Roborock to clean kitchen'
        run_home(house, text, vacuum_request(text, house.devices), True)
        self.assertEqual(ha.posts, [])
        house.devices['Roborock second'] = [('vacuum.roborock_second', 'vacuum')]
        self.assertIsNone(vacuum_request(text, house.devices))
        self.assertIsNone(vacuum_request(text, {'DEEBOT TR90S': [('vacuum.deebot', 'vacuum')]}))
        self.assertNotIn('devices', vacuum_request('vacuum the Roborock room', house.devices))

    def test_actual_t90s_names_and_aliases_use_discovered_catalog(self):
        devices = {'ECOVACS T90S Pro Omni': [('vacuum.custom_name', 'vacuum')],
                   'Roborock S7 Max Ultra': [('vacuum.s7_max_ultra', 'vacuum')]}
        for name in ('ECOVACS T90S Pro Omni', 'ECOVACS', 'DEEBOT', 'T90S'):
            self.assertEqual(vacuum_request('start ' + name, devices),
                             {'action': 'start', 'devices': ['ECOVACS T90S Pro Omni']})
        self.assertIsNone(vacuum_request('start TR90S', devices))


class ModelCallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_named_stop_while_speaking_stops_robot_and_interrupts_speech(self):
        from pipecat.frames.frames import BotStartedSpeakingFrame, TranscriptionFrame, InterruptionFrame
        from pipecat.tests.utils import run_test
        from hollie_pipecat.guards import FastPaths

        for speaking in (False, True):
            house, ha = setup_house()

            async def vacuum(text, follow_up, *, stop_only=False):
                args = vacuum_request(text, house.devices)
                if args is None or (stop_only and args['action'] != 'stop'):
                    return None
                return run_home(house, text, args, follow_up)

            frame = TranscriptionFrame('Hey Hollie, stop ECOVACS', '', '')
            frame.hollie_follow_up = False
            frames = ([BotStartedSpeakingFrame()] if speaking else []) + [frame]
            down, _ = await run_test(FastPaths(None, vacuum=vacuum), frames_to_send=frames)
            self.assertEqual(ha.posts, [('/api/services/vacuum/stop',
                                         {'entity_id': ['vacuum.discovered_deebot']})])
            self.assertEqual(any(isinstance(f, InterruptionFrame) for f in down), speaking)

    async def test_generic_stop_while_speaking_never_calls_home(self):
        from pipecat.frames.frames import BotStartedSpeakingFrame, TranscriptionFrame, InterruptionFrame
        from pipecat.tests.utils import run_test
        from hollie_pipecat.guards import FastPaths

        house, ha = setup_house()

        async def vacuum(text, follow_up, *, stop_only=False):
            args = vacuum_request(text, house.devices)
            if args is None or (stop_only and args['action'] != 'stop'):
                return None
            return run_home(house, text, args, follow_up)

        down, _ = await run_test(FastPaths(None, vacuum=vacuum), frames_to_send=[
            BotStartedSpeakingFrame(), TranscriptionFrame('Hey Hollie, stop', '', '')])
        self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down))
        self.assertEqual(ha.posts, [])

    async def test_interrupt_path_cannot_start_a_robot_with_stop_in_its_name(self):
        from pipecat.frames.frames import BotStartedSpeakingFrame, TranscriptionFrame
        from pipecat.tests.utils import run_test
        from hollie_pipecat.guards import FastPaths

        house, ha = setup_house()
        house.devices = {'DEEBOT Stop': [('vacuum.named_stop', 'vacuum')]}

        async def vacuum(text, follow_up, *, stop_only=False):
            args = vacuum_request(text, house.devices)
            if args is None or (stop_only and args['action'] != 'stop'):
                return None
            return run_home(house, text, args, follow_up)

        frame = TranscriptionFrame('start DEEBOT Stop', '', '')
        frame.hollie_follow_up = False
        await run_test(FastPaths(None, vacuum=vacuum), frames_to_send=[BotStartedSpeakingFrame(), frame])
        self.assertEqual(ha.posts, [])

    async def test_registered_model_callback_cannot_start_or_clean(self):
        from types import SimpleNamespace
        from hollie_assistant.service_config import ServiceSettings
        from hollie_pipecat.tools import register_fast_tools

        class LLM:
            def __init__(self):
                self.handlers = {}

            def register_function(self, name, handler, **kwargs):
                self.handlers[name] = handler

            async def push_frame(self, frame, **kwargs):
                pass

        async def result_callback(*args, **kwargs):
            pass

        house, ha = setup_house()
        llm = LLM()
        register_fast_tools(llm, house, None, ServiceSettings(), follow_up=lambda: False)
        for action in ('start', 'clean_rooms'):
            params = SimpleNamespace(llm=llm, arguments={'action': action, 'devices': ['DEEBOT TR90S'],
                                                        'rooms': ['kitchen']},
                                     context=SimpleNamespace(get_messages=lambda: [
                                         {'role': 'user', 'content': 'start TR90S'}]),
                                     result_callback=result_callback)
            await llm.handlers['control_home'](params)
        self.assertEqual(ha.posts, [])


if __name__ == '__main__':
    unittest.main()

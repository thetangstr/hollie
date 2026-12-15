"""Mandarin requests got the house's English confirmation ("Turned on the Living Room Main Lights.") because those
lines are spoken verbatim. A Mandarin question now gets the same facts in Mandarin."""
import unittest

from hollie_pipecat.tools import localize, run_home


class FakeHouse:
    ready = True

    def __init__(self, said):
        self.said = said

    def act(self, args, woken=True):
        return self.said


class LocalizeTests(unittest.TestCase):
    def test_actions(self):
        cases = {
            'Turned on the Living Room Main Lights.': '好的，客厅的灯打开了。',
            'Turned off the Kitchen Main Lights and the Office Main Lights.': '好的，厨房的灯和办公室的灯关掉了。',
            'Set the Hallway Main Lights to 30 percent.': '好的，走廊的灯调到百分之30了。',
            'Set the Hallway Thermostat to 70 degrees.': '好的，走廊的温控器设到70度了。',
            "The Office Main Lights is on.": '办公室的灯开着。',
            "The Master Bedroom Main Lights are off.": '主卧的灯关着。',
            "The Hallway Thermostat is set to 68 degrees; it's 67 now.": '走廊的温控器设在68度，现在是67度。',
            'These lights are on: Kitchen Main Lights and the Front Foyer Main Lights.': '这些灯开着：厨房的灯和前厅的灯。',
            'All the lights are off.': '所有的灯都关着。',
            'Which one?': '哪一个？',
            "I couldn't find that device.": '我没找到这个设备。',
            'Say "Hey Hollie" first for that.': '这个要先叫一声“Hey Hollie”。',
            "I'm not allowed to control the garage, alarms, locks, cameras or the oven.":
                '车库、警报、门锁、摄像头和烤箱我不能控制。',
            "I can't reach the house controls right now.": '我现在连不上家里的设备。',
            'Which area should the vacuum clean?': '要扫哪个区域？',
            "Sam's Bedroom Main Lights": None,
        }
        for english, mandarin in cases.items():
            if mandarin is None:
                continue
            self.assertEqual(localize(english, '把灯打开'), mandarin, english)

    def test_english_question_keeps_english(self):
        self.assertEqual(localize('Turned on the Living Room Main Lights.', 'Turn on the living room lights'),
                         'Turned on the Living Room Main Lights.')

    def test_unknown_names_and_lines_stay_readable(self):
        self.assertEqual(localize("Turned on the Sam's Bedroom Main Lights.", '开灯'), "好的，Sam的卧室的灯打开了。")
        self.assertEqual(localize('Okay, the Deebot is on its way.', '扫一下厨房'), 'Okay, the Deebot is on its way.')

    def test_run_home_localizes(self):
        self.assertEqual(run_home(FakeHouse('Turned off the Kitchen Main Lights.'), '关掉厨房的灯',
                                  {'action': 'turn_off', 'devices': ['Kitchen Main Lights']}, False),
                         '好的，厨房的灯关掉了。')
        self.assertEqual(run_home(FakeHouse('x'), '把车库门打开', {'action': 'turn_on', 'devices': ['garage']}, False),
                         '车库、警报、门锁、摄像头和烤箱我不能控制。')


if __name__ == '__main__':
    unittest.main()


DEVICES = {n: [(f'x.{i}', k)] for i, (n, k) in enumerate([
    ('Living Room Main Lights', 'light'), ('Kitchen Main Lights', 'light'), ('Office Main Lights', 'light'),
    ('Hallway Main Lights', 'light'), ('Hallway 2 Main Lights', 'light'), ('Master Bedroom Main Lights', 'light'),
    ('Master Bedroom Accent Lights', 'light'), ('Front Foyer Main Lights', 'light'), ('Hallway Thermostat', 'climate'),
    ('客厅的峰米 V10', 'media_player'), ('Small Living Room Wifi', 'media_player')])}


class ZhRequestTests(unittest.TestCase):
    """Eval 2026-12-08: Mandarin light commands went wrong 5 of 5 times (false "已经关了" with no tool call, a made-up
    device "主握的灯", the projector for "客厅的灯"). Plain Mandarin light and thermostat requests now go straight to
    the house, as heard (Traditional characters and the STT's usual homophones included)."""

    def test_requests(self):
        from hollie_pipecat.tools import zh_home_request
        on, off = 'turn_on', 'turn_off'
        cases = {
            '把客厅的灯打开。': {'action': on, 'devices': ['Living Room Main Lights']},
            '關掉廚房的燈': {'action': off, 'devices': ['Kitchen Main Lights']},
            '把办公室的灯关了。': {'action': off, 'devices': ['Office Main Lights']},
            '打开主握的灯': {'action': on, 'devices': ['Master Bedroom Main Lights']},
            '请把前厅的灯关掉吧': {'action': off, 'devices': ['Front Foyer Main Lights']},
            '客厅的灯打开': {'action': on, 'devices': ['Living Room Main Lights']},
            '把走廊的燈掉按一點。掉到30%': {'action': 'dim', 'devices': ['Hallway Main Lights'], 'value': 30},
            '把走廊的灯调暗一点，调到百分之三十。': {'action': 'dim', 'devices': ['Hallway Main Lights'], 'value': 30},
            '客厅的灯开着吗?': {'action': 'status', 'devices': ['Living Room Main Lights']},
            '現在哪些燈是開著的?': {'action': 'status'},
            '走廊現在多少度?': {'action': 'status', 'devices': ['Hallway Thermostat']},
            '把温度调到70度。': {'action': 'set_temperature', 'devices': ['Hallway Thermostat'], 'value': 70},
            '把温度调到七十度。': {'action': 'set_temperature', 'devices': ['Hallway Thermostat'], 'value': 70},
            '巴走廊的空調射程68度': {'action': 'set_temperature', 'devices': ['Hallway Thermostat'], 'value': 68},
        }
        for text, args in cases.items():
            self.assertEqual(zh_home_request(text, DEVICES), args, text)

    def test_left_to_the_model(self):
        from hollie_pipecat.tools import zh_home_request
        for text in ('客厅的灯是什么牌子的？', '我想把客厅的灯换掉。', '把灯打开。', '昨天我把厨房的灯关了。', '把走廊的灯调暗一点。',
                     '你记得哪些东西？', 'Turn on the kitchen lights.', '把车库的灯打开', '今天几号？'):
            self.assertIsNone(zh_home_request(text, DEVICES), text)


class ZhVacuumTests(unittest.TestCase):
    def test_room_clean(self):
        from hollie_pipecat.tools import DEEBOT, zh_home_request
        devices = dict(DEVICES, **{'ECOVACS T90S Pro Omni': [(DEEBOT, 'vacuum')]})
        for text, rooms in (('讓掃地機器人去掃衣下廚房。', ['kitchen']), ('让扫地机器人去扫一下厨房', ['kitchen']),
                            ('打扫一下厨房和餐厅', ['kitchen', 'dining area']), ('扫地机去扫餐厅吧', ['dining area'])):
            self.assertEqual(zh_home_request(text, devices),
                             {'action': 'clean_rooms', 'devices': ['ECOVACS T90S Pro Omni'], 'rooms': rooms}, text)
        for text in ('扫一下客厅', '厨房要打扫吗？', '昨天扫地机器人扫了厨房'):
            self.assertIsNone(zh_home_request(text, devices), text)


class ZhStateTests(unittest.TestCase):
    def test_device_states(self):  # eval 2026-12-08: "走廊现在多少度?" -> "The Hallway Thermostat is unavailable."
        for english, mandarin in {'The Hallway Thermostat is unavailable.': '走廊的温控器现在连不上。',
                                  'The Den TV is idle.': '书房的电视现在闲着。',
                                  'The Kitchen display is playing.': '厨房的屏幕正在播放。',
                                  'The Den TV is sparkling.': None}.items():
            self.assertEqual(localize(english, '走廊现在多少度？'), mandarin or english)


class ZhRoundTwoTests(unittest.TestCase):
    """Eval round 2 (2026-12-08): "让扫地机器人去扫衣厦厨房", "扫地机在干吗?" and "把走廊的灯调暗一点，要到30%" went to
    the slow model."""

    def test_heard_variants(self):
        from hollie_pipecat.tools import DEEBOT, zh_home_request
        devices = dict(DEVICES, **{'ECOVACS T90S Pro Omni': [(DEEBOT, 'vacuum')]})
        deebot = ['ECOVACS T90S Pro Omni']
        self.assertEqual(zh_home_request('让扫地机器人去扫衣厦厨房。', devices),
                         {'action': 'clean_rooms', 'devices': deebot, 'rooms': ['kitchen']})
        self.assertIsNone(zh_home_request('扫客厅厨房', devices))
        for text in ('扫地机在干吗?', '扫地机器人在干什么？', '扫地机器人现在在做什么'):
            self.assertEqual(zh_home_request(text, devices), {'action': 'status', 'devices': deebot}, text)
        self.assertEqual(zh_home_request('把走廊的灯调暗一点， 要到30%', devices),
                         {'action': 'dim', 'devices': ['Hallway Main Lights'], 'value': 30})


class ZhQuestionTests(unittest.TestCase):
    def test_questions_never_act(self):  # review 2026-12-08: question marks were stripped before matching
        from hollie_pipecat.tools import zh_home_request
        for text in ('你把客厅的灯关了？', '把温度调到70度了吗', '客厅的灯打开了吗？'):
            self.assertIsNone(zh_home_request(text, DEVICES), text)
        self.assertEqual(zh_home_request('客厅的灯开着吗？', DEVICES),
                         {'action': 'status', 'devices': ['Living Room Main Lights']})


class LightMeansLightTests(unittest.TestCase):
    """Eval round 3: "把T圈的灯打开" (garbled) made the model turn on "客厅的峰米 V10", a projector. A request about a
    light only ever switches lights."""

    def house(self):
        acted = []

        class House:
            ready = True
            devices = {n: ds for n, ds in DEVICES.items()}

            def act(self, args, woken=True):
                acted.append(args)
                return 'Turned on the 客厅的峰米 V10.'
        return House(), acted

    def test_light_request_never_switches_another_device(self):
        for text in ('把T圈的灯打开。', 'Turn on the T-Tune light.'):
            house, acted = self.house()
            said = run_home(house, text, {'action': 'turn_on', 'devices': ['客厅的峰米 V10']}, False)
            self.assertEqual(acted, [], text)
            self.assertIn(said, ('Which one?', '哪一个？'), text)

    def test_light_request_on_a_light_runs(self):
        house, acted = self.house()
        run_home(house, '把客厅的灯打开。', {'action': 'turn_on', 'devices': ['Living Room Main Lights']}, False)
        self.assertEqual(len(acted), 1)


class TranslateTests(unittest.TestCase):
    """The Deebot script's own lines ("Okay, the Deebot is on its way.") have no Mandarin template: for a Mandarin
    question the Studio translates them, and the English stays if it can't."""

    def test_unknown_line_is_translated_for_mandarin(self):
        asked = []

        def translate(text):
            asked.append(text)
            return '好的，扫地机器人出发了。'
        self.assertEqual(localize('Okay, the Deebot is on its way.', '让扫地机器人去扫厨房', translate), '好的，扫地机器人出发了。')
        self.assertEqual(localize('Okay, the Deebot is on its way.', 'Clean the kitchen.', translate),
                         'Okay, the Deebot is on its way.')
        self.assertEqual(localize('Turned on the Living Room Main Lights.', '把客厅的灯打开', translate), '好的，客厅的灯打开了。')
        self.assertEqual(asked, ['Okay, the Deebot is on its way.'])

    def test_failed_or_odd_translation_keeps_english(self):
        def boom(text):
            raise TimeoutError
        line = 'Okay, the Deebot is on its way.'
        for translate in (boom, lambda t: None, lambda t: 'Sure thing!', lambda t: '好' * 200):
            self.assertEqual(localize(line, '扫地机器人去扫厨房', translate), line)


class ZhItTests(unittest.TestCase):
    """Eval rounds 3-4: "再把它关掉。" right after "打开前厅的灯" got a false claim from the model. It now means the
    lights Hollie just switched, for two minutes."""

    def setUp(self):
        import hollie_pipecat.tools as tools
        self.tools = tools
        tools.LAST_LIGHTS = None

    def test_it_means_the_lights_just_switched(self):
        from hollie_pipecat.tools import zh_home_request
        self.tools.LAST_LIGHTS = (['Front Foyer Main Lights'], __import__('time').monotonic())
        for text, action in (('再把它关掉。', 'turn_off'), ('把它打开吧', 'turn_on'), ('再关掉吧', 'turn_off'), ('那个灯也关了', 'turn_off')):
            self.assertEqual(zh_home_request(text, DEVICES), {'action': action, 'devices': ['Front Foyer Main Lights']}, text)

    def test_a_bare_verb_is_not_enough(self):
        from hollie_pipecat.tools import zh_home_request
        self.tools.LAST_LIGHTS = (['Front Foyer Main Lights'], __import__('time').monotonic())
        for text in ('开', '关', '打开', '关了'):
            self.assertIsNone(zh_home_request(text, DEVICES), text)

    def test_nothing_recent_leaves_it_to_the_model(self):
        from hollie_pipecat.tools import zh_home_request
        self.assertIsNone(zh_home_request('再把它关掉。', DEVICES))
        self.tools.LAST_LIGHTS = (['Front Foyer Main Lights'], __import__('time').monotonic() - 300)
        self.assertIsNone(zh_home_request('再把它关掉。', DEVICES))

    def test_switching_a_light_remembers_it(self):
        class House:
            ready = True
            devices = DEVICES

            def act(self, args, woken=True):
                return 'Turned on the Front Foyer Main Lights.'
        run_home(House(), '打开前厅的灯', {'action': 'turn_on', 'devices': ['Front Foyer Main Lights']}, False)
        self.assertEqual(self.tools.LAST_LIGHTS[0], ['Front Foyer Main Lights'])


class CelsiusTests(unittest.TestCase):
    """2026-12-11: "把温度调到二十二度" (and the model's own call for "我有点冷") asked the °F thermostat for 22 or 24, which
    it refuses (50-85). A thermostat value of 10-32 is Celsius: nobody sets a house to 22 °F."""

    def act(self, value, text='把温度调到二十二度。'):
        sent = []

        class House:
            ready = True
            devices = DEVICES

            def act(self, args, woken=True):
                sent.append(args)
                return f"Set the Hallway Thermostat to {args['value']} degrees."
        said = run_home(House(), text, {'action': 'set_temperature', 'devices': ['Hallway Thermostat'],
                                        'value': value}, False)
        return sent[0]['value'], said

    def test_celsius_becomes_fahrenheit(self):
        self.assertEqual(self.act(22)[0], 72)
        self.assertEqual(self.act(24, '我有点冷。')[0], 75)
        self.assertEqual(self.act(20, 'Set the thermostat to 20.')[0], 68)

    def test_fahrenheit_unchanged(self):
        self.assertEqual(self.act(70, 'Set the thermostat to 70.')[0], 70)
        self.assertEqual(self.act(68)[0], 68)

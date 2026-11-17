"""Hollie's own house control: a catalog of allowed Home Assistant devices, a tool listing them for the fast model,
and a checked action. Only lights, thermostats, TVs/speakers and vacuums are ever loaded; anything whose name
mentions the garage, alarms, locks, doors, cameras, security or the oven is left out, so it cannot be targeted.
"""
import json
import math
import re
from urllib.request import Request, urlopen

# Words for what Hollie must never touch. Substrings where compounds are likely ("Garage2", "doorbell", "unlocked");
# whole words where a substring would catch innocent ones ("clock", "warm", "proven").
BLOCKED = re.compile(r'garage|alarm|camera|security|doorbell|cctv|opener|siren|shutter|\b(un)?lock|\b(dis)?arm(s|ed|ing)?\b'
                     r'|\bdoors?\b|\bcams?\b|\bgates?\b|\bovens?\b', re.I)


def blocked(text):
    """True if text (an utterance, a device name or an entity id) mentions something Hollie must never touch."""
    return bool(BLOCKED.search(text.replace('_', ' ').replace('.', ' ')))
KINDS = ('light', 'climate', 'media_player', 'vacuum')
# action -> {kind: (service, value field)}
SERVICES = {
    'turn_on': {'light': ('turn_on', None), 'climate': ('turn_on', None), 'media_player': ('turn_on', None)},
    'turn_off': {'light': ('turn_off', None), 'climate': ('turn_off', None), 'media_player': ('turn_off', None)},
    'dim': {'light': ('turn_on', 'brightness_pct')},
    'set_temperature': {'climate': ('set_temperature', 'temperature')},
    'play': {'media_player': ('media_play', None)},
    'pause': {'media_player': ('media_pause', None)},
    'volume': {'media_player': ('volume_set', 'volume_level')},
    'start': {'vacuum': ('start', None)},
    'stop': {'vacuum': ('stop', None)},
    'dock': {'vacuum': ('return_to_base', None)},
}
ACTIONS = (*SERVICES, 'clean_rooms', 'status')
NEEDS_WAKE = ('start', 'clean_rooms')  # plus any thermostat change: not from overheard follow-up speech (a TV)
RANGES = {'dim': (1, 100, 'Brightness can be from 1 to 100 percent.'),
          'volume': (0, 100, 'Volume can be from 0 to 100 percent.'),
          'set_temperature': (50, 85, 'The thermostat can be set between 50 and 85 degrees.')}
SAID = {'turn_on': 'Turned on the {}.', 'turn_off': 'Turned off the {}.', 'dim': 'Set the {} to {v} percent.',
        'set_temperature': 'Set the {} to {v} degrees.', 'play': 'Resumed the {}.', 'pause': 'Paused the {}.',
        'volume': 'Set the {} volume to {v} percent.', 'start': 'Started the {}.', 'stop': 'Stopped the {}.',
        'dock': 'Sent the {} back to its dock.', 'clean_rooms': 'Cleaning the {}.'}


class HouseError(RuntimeError):
    pass


def _the(names):
    """'A', 'A and the B', 'A, the B and the C' (the template supplies the first 'the')."""
    names = list(names)
    return names[0] if len(names) == 1 else ', the '.join(names[:-1]) + ' and the ' + names[-1]


def _number(value):
    """A finite number from the model, or None (true/false, NaN, infinity and text don't count)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        v = float(value)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    return int(v) if v == int(v) else v


def _names(value):
    """The model's devices or rooms as a list of strings: one name may come as plain text."""
    if isinstance(value, str):
        return [value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


class House:
    def __init__(self, url, token, opener=urlopen, timeout_s=5, refresh_s=600):
        self.url, self.token, self.opener, self.timeout_s = url.rstrip('/'), token, opener, timeout_s
        self.refresh_s = refresh_s
        self.devices = {}  # spoken name -> [(entity_id, kind)]
        self.rooms = {}    # vacuum room name -> (vacuum entity_id, room id)

    # --- Home Assistant -----------------------------------------------------------
    def _call(self, path, body=None):
        request = Request(self.url + path, method='POST' if body is not None else 'GET',
                          data=None if body is None else json.dumps(body).encode(),
                          headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {self.token}'})
        try:
            with self.opener(request, timeout=self.timeout_s) as f:
                return json.load(f)
        except Exception:  # no details: they could carry the address or token
            raise HouseError('home_unavailable') from None

    def _allowed(self, states):
        return [e for e in states if e['entity_id'].split('.')[0] in KINDS and not blocked(e['entity_id'])
                and not blocked(str(e.get('attributes', {}).get('friendly_name', '')))]

    def refresh(self):
        """Reload the allowed devices and vacuum rooms. A failure keeps the last catalog."""
        try:
            states = self._allowed(self._call('/api/states'))
            devices, rooms = {}, {}
            for e in states:
                name = e.get('attributes', {}).get('friendly_name', e['entity_id'])
                devices.setdefault(name, []).append((e['entity_id'], e['entity_id'].split('.')[0]))
        except (HouseError, KeyError, TypeError, AttributeError, ValueError):
            return False
        for entity, kind in [d for ds in devices.values() for d in ds if d[1] == 'vacuum']:
            rooms.update(self._rooms(entity))
        self.devices, self.rooms = devices, rooms
        return True

    def _rooms(self, vacuum):
        """This vacuum's rooms. If its maps can't be read, keep the rooms it had: start/stop/dock work regardless."""
        try:
            maps = self._call('/api/services/roborock/get_maps?return_response', {'entity_id': vacuum})
            found = {}
            for m in maps['service_response'][vacuum]['maps'][:1]:
                for room_id, room in m['rooms'].items():
                    if isinstance(room, str):
                        found[room] = (vacuum, int(room_id))
            return found
        except (HouseError, KeyError, TypeError, AttributeError, ValueError, IndexError):
            return {r: v for r, v in self.rooms.items() if v[0] == vacuum}

    @property
    def ready(self):
        return bool(self.devices)

    # --- the fast model's tool -----------------------------------------------------
    def tool(self):
        props = {'action': {'type': 'string', 'enum': list(ACTIONS)},
                 'devices': {'type': 'array', 'items': {'type': 'string', 'enum': sorted(self.devices)}},
                 'value': {'type': 'number', 'description': 'percent for dim and volume, degrees F for the thermostat'}}
        if self.rooms:
            props['rooms'] = {'type': 'array', 'items': {'type': 'string', 'enum': list(self.rooms)},
                              'description': 'rooms for the vacuum to clean'}
        named = ''.join(f'The {label} is called {_the(sorted(n for n, ds in self.devices.items() if ds[0][1] == kind))}. '
                        for kind, label in (('vacuum', 'robot vacuum'), ('climate', 'thermostat'))
                        if any(ds[0][1] == kind for ds in self.devices.values()))
        return {'type': 'function', 'function': {
            'name': 'control_home',
            'description': ('Check or change devices in any room of the house: lights (on, off, dim), the thermostat, '
                            'TVs and speakers (play, pause, volume), and the robot vacuum. To vacuum or clean particular '
                            'rooms use clean_rooms with rooms; start cleans the whole house. Use status to answer how '
                            'a device is (name it in devices, e.g. the vacuum or the thermostat); status with no '
                            'devices lists the lights that are on. ') + named,
            'parameters': {'type': 'object', 'properties': props, 'required': ['action']}}}

    # --- doing it ------------------------------------------------------------------
    def act(self, args, woken=True):
        """Check the request, then call Home Assistant. Returns what Hollie says; HouseError if HA is unreachable.
        woken=False (a follow-up without the wake word): no thermostat changes and no vacuum runs."""
        action = args.get('action')
        if not isinstance(action, str) or action not in ACTIONS:
            return "I couldn't work out what to do."
        names = _names(args.get('devices'))
        if action == 'status':
            return self._status(names)
        if not names:  # "set the thermostat to 70": assume the device only when exactly one could do it
            kinds = ('vacuum',) if action == 'clean_rooms' else SERVICES[action]
            able = [n for n, ds in self.devices.items() if all(k in kinds for _, k in ds)]
            names = able if len(able) == 1 else []
        if not names:
            return 'Which one?'
        if any(n not in self.devices for n in names):
            return "I couldn't find that device."
        if not woken and (action in NEEDS_WAKE or any(k == 'climate' for n in names for _, k in self.devices[n])):
            return 'Say "Hey Hollie" first for that.'
        if action == 'clean_rooms':
            return self._clean(names, _names(args.get('rooms')))
        for n in names:
            if any(k not in SERVICES[action] for _, k in self.devices[n]):
                return f"I can't do that with the {n}."
        value = _number(args.get('value'))
        if action in RANGES:
            low, high, message = RANGES[action]
            if value is None or not low <= value <= high:
                return message
        by_kind = {}
        for n in names:
            for entity, kind in self.devices[n]:
                by_kind.setdefault(kind, []).append(entity)
        for kind, entities in by_kind.items():
            service, field = SERVICES[action][kind]
            body = {'entity_id': entities}
            if field:
                body[field] = round(value / 100, 2) if field == 'volume_level' else value
            self._call(f'/api/services/{kind}/{service}', body)
        return SAID[action].format(_the(names), v=value)

    def _clean(self, names, rooms):
        if not rooms or any(r not in self.rooms for r in rooms):
            return "I don't know that room."
        vacuum = self.rooms[rooms[0]][0]
        if any(self.rooms[r][0] != vacuum for r in rooms) or vacuum not in [e for n in names for e, _ in self.devices[n]]:
            return "I don't know that room."
        self._call('/api/services/vacuum/send_command', {'entity_id': [vacuum], 'command': 'app_segment_clean',
                                                         'params': [self.rooms[r][1] for r in rooms]})
        return SAID['clean_rooms'].format(_the(rooms))

    def _status(self, names):
        if any(n not in self.devices for n in names):
            return "I couldn't find that device."
        states = {e['entity_id']: e for e in self._allowed(self._call('/api/states'))}
        if not names:
            on = [n for n, ds in self.devices.items() if any(k == 'light' and states.get(e, {}).get('state') == 'on'
                                                              for e, k in ds)]
            return 'These lights are on: ' + _the(sorted(on)) + '.' if on else 'All the lights are off.'
        said = []
        for n in names:
            entity, kind = self.devices[n][0]
            e = states.get(entity, {})
            attrs = e.get('attributes', {})
            if kind == 'climate' and attrs.get('temperature') is not None:
                said.append(f"The {n} is set to {_number(attrs['temperature'])} degrees; it's "
                            f"{_number(attrs.get('current_temperature'))} now.")
            else:
                said.append(f"The {n} {'are' if n.endswith('s') else 'is'} {e.get('state', 'unknown')}.")
        return ' '.join(said)

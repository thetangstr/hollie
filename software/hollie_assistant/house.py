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
DEEBOT = 'vacuum.deebot'
DEEBOT_ROOM_KEYS = {'kitchen': 'kitchen', 'dining area': 'dining_area', 'dining room': 'dining_area'}
DEEBOT_QUEUE = '/api/services/script/deebot_clean_kitchen_and_dining?return_response'
# action -> {kind: (service, value field)}
SERVICES = {
    'turn_on': {'light': ('turn_on', None), 'climate': ('turn_on', None), 'media_player': ('turn_on', None)},
    'turn_off': {'light': ('turn_off', None), 'climate': ('turn_off', None), 'media_player': ('turn_off', None)},
    'dim': {'light': ('turn_on', 'brightness_pct')},
    'set_temperature': {'climate': ('set_temperature', 'temperature')},
    'play': {'media_player': ('media_play', None)},
    'pause': {'media_player': ('media_pause', None), 'vacuum': ('pause', None)},
    'resume': {'vacuum': ('start', None)},
    'volume': {'media_player': ('volume_set', 'volume_level')},
    'start': {'vacuum': ('start', None)},
    'stop': {'vacuum': ('stop', None)},
    'dock': {'vacuum': ('return_to_base', None)},
}
ACTIONS = (*SERVICES, 'clean_rooms', 'status')
NEEDS_WAKE = ('start', 'resume', 'clean_rooms')  # plus any thermostat change: require a directed request
RANGES = {'dim': (1, 100, 'Brightness can be from 1 to 100 percent.'),
          'volume': (0, 100, 'Volume can be from 0 to 100 percent.'),
          'set_temperature': (50, 85, 'The thermostat can be set between 50 and 85 degrees.')}
SAID = {'turn_on': 'Turned on the {}.', 'turn_off': 'Turned off the {}.', 'dim': 'Set the {} to {v} percent.',
        'set_temperature': 'Set the {} to {v} degrees.', 'play': 'Resumed the {}.', 'pause': 'Paused the {}.',
        'volume': 'Set the {} volume to {v} percent.', 'start': 'Started the {}.', 'stop': 'Stopped the {}.',
        'dock': 'Sent the {} back to its dock.', 'resume': 'Resumed the {}.', 'clean_rooms': 'Cleaning the {}.'}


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


def _room_key(name):
    text = name.casefold().replace("'", '').replace('’', '')
    return re.sub(r'^the\s+', '', ' '.join(re.sub(r'[\W_]+', ' ', text).split()))


class House:
    def __init__(self, url, token, opener=urlopen, timeout_s=5, refresh_s=600,
                 roborock_vacuum='', roborock_areas=None, retired_vacuums=None):
        self.url, self.token, self.opener, self.timeout_s = url.rstrip('/'), token, opener, timeout_s
        self.refresh_s = refresh_s
        self.devices = {}  # spoken name -> [(entity_id, kind)]
        self.rooms = {}    # vacuum room name -> (vacuum entity_id, room id)
        self.offline = set()  # entity ids Home Assistant reports as unavailable
        # Explicit binding to the installed guarded dispatcher. These are owner labels
        # and canonical area keys, never native segment IDs or zone coordinates.
        self.roborock_vacuum = roborock_vacuum
        self.roborock_areas = dict(roborock_areas or {})
        self.retired_vacuums = set(retired_vacuums or ())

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
                and e['entity_id'] not in self.retired_vacuums
                and not blocked(str(e.get('attributes', {}).get('friendly_name', '')))]

    def refresh(self):
        """Reload the allowed devices and vacuum rooms. A failure keeps the last catalog."""
        try:
            states = self._allowed(self._call('/api/states'))
            devices, rooms = {}, {}
            offline = {e['entity_id'] for e in states if e.get('state') == 'unavailable'}
            for e in states:
                name = e.get('attributes', {}).get('friendly_name', e['entity_id'])
                devices.setdefault(name, []).append((e['entity_id'], e['entity_id'].split('.')[0]))
                if e['entity_id'] == DEEBOT:
                    mapped = e.get('attributes', {}).get('rooms')
                    if isinstance(mapped, dict):
                        for label in ('kitchen', 'dining area'):
                            key = DEEBOT_ROOM_KEYS[label]
                            room_id = mapped.get(key)
                            if type(room_id) is int and room_id >= 0:
                                rooms[label] = (DEEBOT, key)
        except (HouseError, KeyError, TypeError, AttributeError, ValueError):
            return False
        for entity, kind in [d for ds in devices.values() for d in ds if d[1] == 'vacuum']:
            rooms.update(self._rooms(entity))
        self.devices, self.rooms, self.offline = devices, rooms, offline
        return True

    def _rooms(self, vacuum):
        """Only explicitly configured guarded areas; other vacuums have no room backend."""
        if vacuum == self.roborock_vacuum:
            return {name: (vacuum, key) for name, key in self.roborock_areas.items()}
        return {}

    @property
    def ready(self):
        return bool(self.devices)

    # --- the fast model's tool -----------------------------------------------------
    def tool(self):
        props = {'action': {'type': 'string', 'enum': list(ACTIONS)},
                 'devices': {'type': 'array', 'items': {'type': 'string', 'enum': sorted(self.devices)}},
                 'value': {'type': 'number', 'description': 'percent for dim and volume, degrees F for the thermostat'}}
        props['rooms'] = {'type': 'array', 'items': {'type': 'string'},
                         'description': ('Requested rooms for the vacuum to clean. Known owner-labelled areas: '
                                         + ', '.join(self.rooms) + '. Pass the requested room even if it is not '
                                         'listed; never substitute another room or start a whole-house clean.')}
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
        if any(entity in self.retired_vacuums for n in names for entity, _ in self.devices[n]):
            return 'That vacuum has been retired.'
        if not woken and (action in NEEDS_WAKE or any(k == 'climate' for n in names for _, k in self.devices[n])):
            return 'Say "Hey Hollie" first for that.'
        if action == 'clean_rooms':
            return self._clean(names, _names(args.get('rooms')))
        if (len(names) == 1 and self.devices[names[0]] == [(DEEBOT, 'vacuum')]
                and action in ('start', 'pause', 'resume', 'stop', 'dock')):
            return self._deebot_queue({'operation': action})
        if action in ('start', 'resume', 'dock') and any(e == self.roborock_vacuum
                                                        for n in names for e, _ in self.devices[n]):
            # "resume" is vacuum/start too: a raw whole-house run past the guarded dispatcher (review, 2026-12-15)
            return ('This vacuum uses guarded area cleaning; please name the area to clean.' if action != 'dock'
                    else "Docking isn't connected to Hollie's guarded vacuum controls yet.")
        offline = [n for n in names if self.devices[n]
                   and all(e in self.offline for e, _ in self.devices[n])]
        if offline:  # Home Assistant skips an unavailable device without an error: never say it was done
            return f"The {offline[0]} is offline right now, so I couldn't do that."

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
        if not rooms:
            return 'Which area should the vacuum clean?'
        if len(names) == 1 and self.devices[names[0]] == [(DEEBOT, 'vacuum')]:
            return self._clean_deebot(rooms)
        matched = []
        for room in rooms:
            matches = [name for name in self.rooms if _room_key(name) == _room_key(room)]
            if len(matches) != 1:
                return f"I can't find {room} on the vacuum's room map, so I haven't sent a cleaning command."
            matched.append(matches[0])
        rooms = list(dict.fromkeys(matched))
        vacuum = self.rooms[rooms[0]][0]
        if any(self.rooms[r][0] != vacuum for r in rooms) or vacuum not in [e for n in names for e, _ in self.devices[n]]:
            return "I don't know that room."
        if vacuum == self.roborock_vacuum:
            reply = self._call('/api/services/script/roborock_clean_areas?return_response',
                               {'area_names': [self.rooms[r][1] for r in rooms], 'repeats': 1})
            result = reply.get('service_response') if isinstance(reply, dict) else None
            if (isinstance(result, dict) and isinstance(result.get('ok'), bool)
                    and isinstance(result.get('message'), str) and result['message'].strip()):
                return result['message']  # includes motion-lock/map failures; never replace with success
            return "I couldn't confirm the vacuum command result. Please check Home Assistant before retrying."
        return "Room cleaning isn't configured for this vacuum."

    def _clean_deebot(self, rooms):
        if DEEBOT in self.offline:
            return "The Deebot is offline right now, so I haven't sent it."
        room_keys = []
        for room in rooms:
            key = DEEBOT_ROOM_KEYS.get(_room_key(room))
            if key is None:
                return 'I can send the Deebot to the kitchen and dining area.'
            label = key.replace('_', ' ')
            if self.rooms.get(label) != (DEEBOT, key):
                return f"I can't find the {label} on the Deebot's current map."
            if key not in room_keys:
                room_keys.append(key)
        return self._deebot_queue({'room_keys': room_keys})

    def _deebot_queue(self, request):
        reply = self._call(DEEBOT_QUEUE, request)
        result = reply.get('service_response') if isinstance(reply, dict) else None
        message = result.get('message') if isinstance(result, dict) else None
        if isinstance(message, str) and message.strip():
            return message
        return "I couldn't confirm the Deebot request. Check Home Assistant before retrying."

    def _status(self, names):
        if any(n not in self.devices for n in names):
            return "I couldn't find that device."
        if len(names) == 1 and self.devices[names[0]] == [(DEEBOT, 'vacuum')]:
            return self._deebot_queue({'operation': 'status'})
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

    # --- Shopping list & read-only house/battery checks ---------------------------
    def shopping_list(self, action, item='', entity_id='todo.shopping_list'):
        """Manage Home Assistant's shopping list (list / add / remove)."""
        act = str(action or 'list').strip().lower()
        item = str(item or '').strip()
        if act == 'list':
            reply = self._call('/api/services/todo/get_items?return_response',
                               {'entity_id': entity_id, 'status': 'needs_action'})
            sr = reply.get('service_response') if isinstance(reply, dict) else None
            bucket = sr.get(entity_id) if isinstance(sr, dict) else None
            items = [str(x.get('summary', '')).strip() for x in (bucket or {}).get('items', [])
                     if isinstance(x, dict) and str(x.get('summary', '')).strip()]
            return items
        if act == 'add':
            if not item:
                return None
            self._call('/api/services/todo/add_item', {'entity_id': entity_id, 'item': item})
            return item
        if act in ('remove', 'complete', 'delete'):
            if not item:
                return None
            self._call('/api/services/todo/remove_item', {'entity_id': entity_id, 'item': item})
            return item
        raise ValueError(f'unknown shopping_list action: {act}')

    def house_check(self):
        """Read-only snapshot of lights on, covers (garage), alarm panels, and locks. Never mutates state."""
        all_states = self._call('/api/states')
        lights_on, covers, alarms, locks = [], [], [], []
        for e in all_states:
            eid = str(e.get('entity_id', ''))
            dom = eid.split('.', 1)[0]
            state = str(e.get('state', 'unknown'))
            name = str(e.get('attributes', {}).get('friendly_name') or eid)
            if dom == 'light' and state == 'on' and not blocked(eid) and not blocked(name):
                lights_on.append(name)
            elif dom == 'cover':
                covers.append((name, state))
            elif dom == 'alarm_control_panel':
                alarms.append((name, state))
            elif dom == 'lock':
                locks.append((name, state))
        return {
            'lights_on': sorted(lights_on),
            'covers': sorted(covers),
            'alarms': sorted(alarms),
            'locks': sorted(locks),
        }

    def batteries(self):
        """Read-only list of (friendly_name, percent_str) for Home Assistant battery level sensors."""
        all_states = self._call('/api/states')
        out = []
        for e in all_states:
            eid = str(e.get('entity_id', ''))
            if not eid.startswith('sensor.') or 'battery' not in eid.lower():
                continue
            attrs = e.get('attributes') or {}
            unit = str(attrs.get('unit_of_measurement') or '')
            if attrs.get('device_class') != 'battery' and unit != '%':
                continue
            state = str(e.get('state', '')).strip()
            if state in ('', 'unknown', 'unavailable'):
                continue
            name = str(attrs.get('friendly_name') or eid)
            out.append((name, state))
        return sorted(out)

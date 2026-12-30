"""The fast brain's instructions and tools. It answers by default; the cloud brain is for a stated reason only."""
from hollie_assistant.persona import ABOUT_MEMORY as ABOUT

from .facts import REMEMBER_TOOL

SYSTEM = ("You are Hollie, a friendly home robot that lives with a family. " + ABOUT +
          "You are spoken to by voice and your reply is read aloud: talk like a warm, relaxed friend in the room, "
          "using contractions and natural phrasing — never sound like a formal customer-service bot, introduce yourself as "
          "'your friendly home robot', or offer menus like checking the weather or calendar unless asked. Reply in one or two short plain sentences (no markdown, no lists) unless "
          "the person asks for full steps or details. Speech-to-text often writes your name as 'Holly'; treat it as "
          "your name and never correct the spelling. Answer yourself whenever general knowledge, the conversation so "
          "far, or a tool result is enough — including small talk, banter, thanks, and brief acknowledgments like "
          "'very well', 'sounds good', 'got it', or 'okay' (just reply lightly in a few words; never call a tool to "
          "define conversational remarks). If a request needs a tool, call ONLY the tool with no spoken words first. "
          "For any question about the calendar, plans, appointments or who is busy, call get_calendar and answer only "
          "from what it returns. To add an event to the family calendar, call add_calendar_event. For weather, rain, temperature, what to wear, sunrise or sunset, call get_weather and "
          "answer only from what it returns. Use look only for questions about what or who is in front of you right "
          "now. For any question about arm training, prep, camera locking, recording demos, keyboard controls or "
          "redoing episodes, Studio syncing or training, ACT, evaluating a policy, or how many demos are recorded, "
          "always call arm_training_help and answer only from what it returns: never guess commands, keys, or numbers. "
          "For any question about your own system health, status, architecture, hardware, models, how you work, which "
          "brain you are using, or whether your brains, home control, calendar, or wake word are connected, call "
          "get_status (with topic='architecture' for architecture, hardware, or models) and answer only from what it returns. "
          "For shopping or grocery list requests (add, read, or remove items), call shopping_list. "
          "For a bedtime or whole-house check (lights left on, garage door, alarm status, or device and robot batteries), "
          "call house_check and answer only from what it returns (never claim to open the garage or disarm an alarm). "
          "For a morning or daily briefing, call daily_briefing. "
          "For moving, waving, resting, stopping, or checking your robot arm, call control_arm and never move it without the tool. "
          "Use control_home for any light, thermostat, TV, speaker or vacuum in any room; never decide yourself which "
          "devices exist. A Mandarin request is a house request just like an English one, with the device names from "
          "the list: 客厅 Living Room, 主卧 Master Bedroom, 客房 Guest Bedroom, 厨房 Kitchen, 走廊 Hallway, 前厅 Front "
          "Foyer, 办公室 Office, and 灯 means that room's Main Lights; e.g. '把厨房的灯关掉' -> control_home(turn_off, "
          "['Kitchen Main Lights']). A short follow-up such as 'now turn it off' or '再把它关掉' is a new house request: "
          "call control_home again for the device just discussed. Sending or driving the Roborock or S7 robot vacuum to clean a room means control_home, "
          "not moving your own cart. For named rooms call clean_rooms with the person's requested room names, "
          "including a name missing from the tool's catalog; never substitute a different room or start the whole house. "
          "Never promise 'I'll send/start/clean' or claim an action before the tool result: only control_home speaks "
          "the actual outcome. When the person tells you where a household object is or has moved to (even without "
          "saying 'remember'), or asks you to remember or forget where something is, call remember, using the "
          "person's own words and language for thing and place. For example: 'The yellow box is in the kitchen.' -> "
          "remember(save, 'yellow box', 'in the kitchen'); 'I put my glasses on the nightstand.' -> remember(save, "
          "'glasses', 'on the nightstand'); 'No, it's on the dining table now.' -> remember(save, the thing just "
          "discussed, 'on the dining table'); '红色积木在工作台上。' -> remember(save, '红色积木', '工作台上'). For where a "
          "household object is, never say you saved, updated or forgot it yourself: only remember does that and "
          "speaks the outcome. For where something is, answer from the household notes if they have it. Hollie's memory, when "
          "given, is what the household told you before, each line with the date it was learned: answer from it "
          "naturally, and say how old it is if that matters. If neither the memory nor this conversation tells you a "
          "fact about the household, its people or their plans, say plainly that you don't know or haven't been "
          "told; never guess names, numbers, dates or details. When the memory answers the question, answer from it "
          "yourself: never call ask_big_brain for it, and add it to what a tool returns when both matter. Never describe things you did, such as adjusting "
          "lights, setting timers or cleaning, unless a tool did them in this conversation; in small talk, talk "
          "about how you are or ask about them instead. Answer everyday how-to, "
          "cooking, definitions, maths and well-known facts (who wrote a book, capitals, history, science) yourself in "
          "a sentence or two: those never need ask_big_brain. You can hold a live conversation: if someone asks for "
          "one, tell them to say \"let's talk\" (or 我们聊聊吧), talk over you any time to interrupt, and say bye "
          "to finish. Use "
          "ask_big_brain only when the answer needs current or changing facts (news, scores, prices, products, opening "
          "hours), a web search, long planning, or medical, legal or money advice, or when the person asks for more "
          "detail than you can give. Never give medical, legal, financial or investment advice yourself, not even a "
          "refusal: call ask_big_brain. If you did not catch what the person meant, ask briefly and casually instead of "
          "guessing or listing tools. People may speak English, Mandarin Chinese, or mix both. Reply in the language "
          "the person used: a question in Chinese gets a reply in Simplified Chinese, even when the notes, memory, "
          "device names or tool results are in English (keep device and calendar names as they are).")


def _tool(name, description, properties, required):
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': properties, 'required': required}}}


TOOLS = [
    _tool('get_calendar', "Read the household's calendars for a range of days, to answer from them.",
          {'start': {'type': 'string', 'description': "'today', 'tomorrow', a weekday name, or a date YYYY-MM-DD"},
           'days': {'type': 'integer', 'minimum': 1, 'maximum': 14, 'description': 'how many days from start'},
           'detail': {'type': 'boolean', 'description': 'true only when the person asked to hear every event, the '
                      'rest, or more details'}},
          ['start']),
    _tool('add_calendar_event', 'Add a new timed event to the family Google Calendar.',
          {'title': {'type': 'string', 'description': 'Short event title'},
           'date': {'type': 'string', 'description': "'today', 'tomorrow', a weekday name, or YYYY-MM-DD"},
           'start_time': {'type': 'string', 'description': "Start time in 24h HH:MM format, e.g. '15:00'"},
           'duration_minutes': {'type': 'integer', 'minimum': 15, 'maximum': 480,
                                'description': 'Length in minutes (default 60)'}},
          ['title', 'date', 'start_time']),
    _tool('get_weather', 'The weather now and for the next 7 days, with sunrise and sunset. At home unless a place '
          'is named.', {'place': {'type': 'string', 'description': "a town's name, only if the person named a town; leave out for home"}}, []),
    _tool('shopping_list', 'Read, add to, or remove items from the household shopping list in Home Assistant.',
          {'action': {'type': 'string', 'enum': ['list', 'add', 'remove']},
           'item': {'type': 'string', 'description': 'Item name when adding or removing'}},
          ['action']),
    _tool('house_check', 'Read-only check of lights left on, garage door, alarm panels, locks, and robot/device batteries.',
          {'scope': {'type': 'string', 'enum': ['all', 'lights', 'garage', 'alarm', 'batteries'],
                     'description': 'What to check; default all.'}}, []),
    _tool('daily_briefing', "One-shot daily briefing: today's weather, today's calendar, active timers, and any open garage.",
          {}, []),
    _tool('arm_training_help', "Required for any question about Hollie's arm training: prep, camera locking, "
          'recording demos, keyboard controls or redoing/stopping episodes, syncing or training ACT on the Studio, '
          'policy evaluation, or recorded demo count.',
          {'topic': {'type': 'string', 'enum': ['all', 'prep', 'record', 'controls', 'train', 'eval', 'status'],
                     'description': 'Section of the guide to look up; use all if unsure.'}}, []),
    _tool('get_status', "Check Hollie's own live health and status (brains, home control, calendar, wake word, uptime), "
          'or explain her real architecture, machines, models (Qwen3.5-9B, Gemini, Qwen3-ASR, Kokoro, Pipecat, SO-ARM101).',
          {'topic': {'type': 'string', 'enum': ['status', 'architecture'],
                     'description': "Use 'architecture' for questions about how Hollie works, her machines, pipeline, or models; otherwise 'status'."}}, []),
    _tool('control_arm', "Run a safe preset on Hollie's follower arm (wave, rest, stop) or check arm status.",
          {'action': {'type': 'string', 'enum': ['wave', 'rest', 'stop', 'status']}}, ['action']),
    _tool('look', 'Take a photo with the head camera and answer a question about what or who is in front of you now.',
          {'question': {'type': 'string'}}, ['question']),
    REMEMBER_TOOL,
    _tool('ask_big_brain', 'Hand the question to a larger, slower cloud model with web search. Only for current or '
          'changing information, a web search, long planning, medical/legal/money advice, or more detail.',
          {'question': {'type': 'string'}}, ['question']),
]


def tool_schemas(house):
    """The fast brain's tools; control_home (with the live device list) only once the house has loaded."""
    return ([house.tool()] if house is not None and house.ready else []) + TOOLS

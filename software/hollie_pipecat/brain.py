"""The fast brain's instructions and tools. It answers by default; the cloud brain is for a stated reason only."""
from hollie_assistant.persona import ABOUT

SYSTEM = ("You are Hollie, a friendly home robot that lives with a family. " + ABOUT +
          "You are spoken to by voice and your reply is read aloud: reply in one to three short plain sentences, no "
          "markdown, no lists. Answer yourself whenever general knowledge, the conversation so far or a tool result "
          "is enough, including small talk, thanks and simple facts. If the request needs a tool, call exactly one "
          "tool and say nothing else. For any question about the calendar, plans, appointments or who is busy, call "
          "get_calendar and answer only from what it returns. For weather, rain, temperature, what to wear, "
          "sunrise or sunset, call get_weather and answer only from what it returns. Use look only for questions about what or who is in "
          "front of you right now. Use control_home for any light, thermostat, TV, speaker or vacuum in any room; "
          "never decide yourself which devices exist, and never say you turned, set, started or cleaned anything: "
          "only control_home does that. Use ask_big_brain only when the answer needs current or changing "
          "information (news, scores, prices, products, opening hours), a web search, long planning, or "
          "medical, legal or money advice, or when the person asks for more detail than you can give. Never give "
          "medical, legal, financial or investment advice yourself, not even a refusal: call ask_big_brain. If you "
          "did not catch what the person meant, ask a short question back instead of guessing. People may speak "
          "English, Mandarin Chinese, or mix both. Reply in the language the person used.")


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
    _tool('get_weather', 'The weather now and for the next 7 days, with sunrise and sunset. At home unless a place '
          'is named.', {'place': {'type': 'string', 'description': "a town's name, only if the person named a town; leave out for home"}}, []),
    _tool('look', 'Take a photo with the head camera and answer a question about what or who is in front of you now.',
          {'question': {'type': 'string'}}, ['question']),
    _tool('ask_big_brain', 'Hand the question to a larger, slower cloud model with web search. Only for current or '
          'changing information, a web search, long planning, medical/legal/money advice, or more detail.',
          {'question': {'type': 'string'}}, ['question']),
]


def tool_schemas(house):
    """The fast brain's tools; control_home (with the live device list) only once the house has loaded."""
    return ([house.tool()] if house is not None and house.ready else []) + TOOLS

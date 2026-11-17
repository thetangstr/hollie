"""House control through Home Assistant's built-in conversation agent (local and free; never the paid "Bluey" agent).

What Hollie may touch is set in Home Assistant itself (Settings → Voice assistants → Expose). The token is read from a
private file on the M1 and never logged.
"""
import json
from urllib.request import Request, urlopen

AGENT = 'conversation.home_assistant'


class HomeAssistant:
    def __init__(self, url, token, opener=urlopen, timeout_s=5):
        self.url, self.token, self.opener, self.timeout_s = url.rstrip('/'), token, opener, timeout_s

    def converse(self, text):
        """(done, what Home Assistant said). Unreachable or an odd reply: (False, '')."""
        request = Request(self.url+'/api/conversation/process', method='POST',
                          data=json.dumps({'text': text, 'language': 'en', 'agent_id': AGENT}).encode(),
                          headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {self.token}'})
        try:
            with self.opener(request, timeout=self.timeout_s) as f:
                response = json.load(f)['response']
            speech = response['speech']['plain']['speech']
        except Exception:  # no details: they could carry the address or token
            return False, ''
        return response.get('response_type') != 'error', speech

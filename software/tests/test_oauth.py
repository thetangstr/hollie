import base64
import hashlib
from urllib.parse import urlsplit,parse_qs
import unittest

from hollie_assistant.oauth import authorization_url,validate_callback,OAuthError
from hollie_assistant.calendar import SCOPES


class OAuthTests(unittest.TestCase):
    def test_only_read_scopes_pkce_and_exact_callback(self):
        url=authorization_url('public-client','http://127.0.0.1:4567/callback','state','verifier')
        q=parse_qs(urlsplit(url).query)
        self.assertEqual(set(q['scope'][0].split()),SCOPES)
        self.assertEqual(q['code_challenge_method'],['S256'])
        expected=base64.urlsafe_b64encode(hashlib.sha256(b'verifier').digest()).rstrip(b'=').decode()
        self.assertEqual(q['code_challenge'],[expected])
        self.assertEqual(validate_callback('/callback?state=state&code=abc','state'),'abc')

    def test_wrong_state_error_or_unexpected_path_rejected(self):
        for path in ['/callback?state=wrong&code=abc','/callback?state=state&error=access_denied',
                     '/other?state=state&code=abc','/callback?state=state']:
            with self.assertRaises(OAuthError):validate_callback(path,'state')


if __name__=='__main__':unittest.main()

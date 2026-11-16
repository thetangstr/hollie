import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs

from hollie_assistant.calendar import SCOPES, CalendarError, ServiceAccountTokenSource


def b64d(s):
    return json.loads(base64.urlsafe_b64decode(s + '=' * (-len(s) % 4)))


class ServiceAccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.key = Path(self.tmp.name)/'sa.json'
        fd = os.open(self.key, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, json.dumps({'type': 'service_account', 'client_email': 'hollie@p.iam.gserviceaccount.com',
                                 'private_key': 'PEM', 'token_uri': 'https://oauth2.googleapis.com/token'}).encode())
        os.close(fd)
        self.posts, self.now = [], 1_800_000_000

    def tearDown(self):
        self.tmp.cleanup()

    def source(self, reply=None):
        def post(url, body):
            self.posts.append((url, parse_qs(body.decode())))
            return reply or {'access_token': 'tok', 'expires_in': 3600}
        return ServiceAccountTokenSource(self.key, post=post, clock=lambda: self.now, signer=lambda pem, data: b'sig')

    def test_jwt_bearer_exchange_with_exact_read_scopes(self):
        self.assertEqual(self.source().access_token(), 'tok')
        url, form = self.posts[0]
        self.assertEqual(url, 'https://oauth2.googleapis.com/token')
        self.assertEqual(form['grant_type'], ['urn:ietf:params:oauth:grant-type:jwt-bearer'])
        header, claims, sig = form['assertion'][0].split('.')
        self.assertEqual(b64d(header), {'alg': 'RS256', 'typ': 'JWT'})
        c = b64d(claims)
        self.assertEqual((c['iss'], c['aud'], set(c['scope'].split())),
                         ('hollie@p.iam.gserviceaccount.com', 'https://oauth2.googleapis.com/token', set(SCOPES)))
        self.assertEqual((c['iat'], c['exp']), (self.now, self.now + 3600))

    def test_token_is_cached_until_near_expiry(self):
        s = self.source()
        s.access_token(); s.access_token()
        self.assertEqual(len(self.posts), 1)
        self.now += 3600 - 30
        s.access_token()
        self.assertEqual(len(self.posts), 2)

    def test_key_file_must_be_private(self):
        os.chmod(self.key, 0o644)
        with self.assertRaises(CalendarError):
            self.source().access_token()

    def test_failed_exchange_is_a_calendar_error(self):
        def post(url, body): raise OSError('down')
        s = ServiceAccountTokenSource(self.key, post=post, clock=lambda: self.now, signer=lambda pem, data: b'sig')
        with self.assertRaises(CalendarError):
            s.access_token()


@unittest.skipUnless(__import__('importlib').util.find_spec('cryptography'), 'cryptography not installed')
class RealSigningTests(unittest.TestCase):
    def test_rs256_signature_verifies(self):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        from hollie_assistant.calendar import rs256_sign
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        sig = rs256_sign(pem, b'header.claims')
        key.public_key().verify(sig, b'header.claims', padding.PKCS1v15(), hashes.SHA256())


if __name__ == '__main__':
    unittest.main()


class BuildUsesServiceAccountTests(unittest.TestCase):
    def test_build_prefers_the_service_account_key(self):
        from hollie_assistant import service
        from hollie_assistant.service_config import ServiceSettings
        with tempfile.TemporaryDirectory() as t:
            s = ServiceSettings(home=Path(t), tts_engine='piper', calendar_id='family@group.calendar.google.com')
            s.calendar_service_account_file.parent.mkdir(parents=True)
            s.calendar_service_account_file.write_text('{}')
            h = service.build(s)
            self.assertIsInstance(h.calendar.get.tokens, ServiceAccountTokenSource)

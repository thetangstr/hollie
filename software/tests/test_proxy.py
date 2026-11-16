from datetime import date,timedelta
from pathlib import Path
import tempfile
import unittest

from hollie_assistant.config import Settings
from hollie_assistant.model_proxy import ModelProxy,ProxyError


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();r=Path(self.tmp.name)
        self.settings=Settings(profile_home=r/'hollie',state_dir=r/'state',input_price='1',output_price='2',
            pricing_valid_until=(date.today()+timedelta(days=1)).isoformat())
        self.calls=[]

    def tearDown(self):self.tmp.cleanup()

    def upstream(self,payload):
        self.calls.append(payload)
        return {'choices':[{'message':{'content':'hello'}}],
            'usage':{'prompt_tokens':10,'completion_tokens':10,'total_tokens':20}}

    def test_forwards_only_valid_text_model_and_clamps_output(self):
        p=ModelProxy(self.settings,self.upstream)
        response=p.complete({'model':'gemini-3.8-flash','messages':[{'role':'user','content':'hello'}],'max_tokens':10000})
        self.assertEqual(self.calls[0]['max_tokens'],512)
        self.assertFalse(self.calls[0]['stream'])
        self.assertEqual(response['choices'][0]['message']['content'],'hello')

    def test_forbidden_model_tool_or_multimodal_never_calls_upstream(self):
        p=ModelProxy(self.settings,self.upstream)
        for extra in [{'model':'different'}, {'stream':True},
            {'tools':[{'type':'function','function':{'name':'terminal'}}]},
            {'messages':[{'role':'user','content':[{'type':'image_url','image_url':{'url':'https://private'}}]}]}]:
            with self.assertRaises(ProxyError):p.complete({'model':self.settings.model,'messages':[{'role':'user','content':'hello'}]}|extra)
        self.assertEqual(self.calls,[])

    def test_missing_usage_reserves_and_blocks_next_request(self):
        p=ModelProxy(self.settings,lambda payload:{'choices':[]})
        with self.assertRaises(ProxyError):p.complete({'model':self.settings.model,'messages':[]})
        with self.assertRaises(ProxyError):p.complete({'model':self.settings.model,'messages':[]})

    def test_expired_price_blocks_before_model_request(self):
        self.settings.pricing_valid_until='2000-01-01'
        p=ModelProxy(self.settings,self.upstream)
        with self.assertRaises(ProxyError):p.complete({'model':self.settings.model,'messages':[]})
        self.assertEqual(self.calls,[])


if __name__=='__main__':unittest.main()

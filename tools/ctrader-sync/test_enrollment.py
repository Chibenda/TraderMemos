import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import enrollment as e

ID='f413db09-4fd4-4e0c-bc02-9efb45d7d49b'
NEW='ba160268-802f-40f8-8fcc-6f8e5ffb0694'
def acct(i,login,live=True):
    return dict(ctidTraderAccountId=i,traderLogin=login,isLive=live)
def config():
    return dict(token='secret',mappings=[dict(source=1,suffix='9234',target=ID,start=1)])
def trader(i=4,reg=1200):
    return dict(ctidTraderAccountId=i,registrationTimestamp=reg,brokerName='IC Markets')
def fake_created(payload):
    return dict(payload,id=NEW)

class TestEnrollment(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'mapping.json'
        self.m=config()
        e.enable(self.m,[acct(1,9234),acct(2,1930),acct(3,7477)],1000)
        self.a=acct(4,1234)
    def tearDown(self):
        self.temp.cleanup()
    def test_exclusions(self):
        actual=e.candidates(self.m,[acct(1,9234),acct(2,1930),acct(3,7477),self.a,acct(5,2222,False),acct(6,1930)])
        self.assertEqual(actual,[self.a])
    def test_exact_identity_not_suffix(self):
        self.assertEqual(e.live_account([acct(4,9234),acct(1,9234)],self.m['mappings'][0])['ctidTraderAccountId'],1)
    @patch('enrollment.journal')
    def test_preview_no_writes(self,j):
        self.assertIsNone(e.enroll(self.m,self.a,trader(),'USD',2000,False,self.path))
        j.assert_not_called()
        self.assertFalse(self.path.exists())
    @patch('enrollment.journal')
    def test_old_or_non_usd_skips(self,j):
        for t,cur in [(trader(reg=999),'USD'),(trader(reg=0),'USD'),(trader(),'EUR')]:
            self.assertIsNone(e.enroll(self.m,self.a,t,cur,2000,True,self.path))
        j.assert_not_called()
    @patch('enrollment.journal')
    def test_creation_and_replay(self,j):
        j.side_effect=lambda token,method='GET',payload=None: [] if method=='GET' else fake_created(payload)
        result=e.enroll(self.m,self.a,trader(),'USD',2000,True,self.path)
        self.assertEqual(result,dict(suffix='1234',source=4,target=NEW,start=1200))
        self.assertEqual(json.loads(self.path.read_text())['mappings'][0]['target'],ID)
        self.assertEqual(e.candidates(self.m,[self.a]),[])
        self.assertEqual(json.loads((self.path.parent/'replay/accounts.json').read_text()),[ID,NEW])
    @patch('enrollment.journal')
    def test_uncertain_create_reconciles_without_second_post(self,j):
        created=[]
        def lost(token,method='GET',payload=None):
            if method=='POST':
                created.append(fake_created(payload))
                raise TimeoutError()
            return created
        j.side_effect=lost
        with self.assertRaises(TimeoutError):
            e.enroll(self.m,self.a,trader(),'USD',2000,True,self.path)
        persisted=json.loads(self.path.read_text())
        self.assertEqual(e.enroll(persisted,self.a,trader(),'USD',2000,True,self.path)['target'],NEW)
        self.assertEqual(len(created),1)
    @patch('enrollment.journal')
    def test_uncertain_create_not_retried(self,j):
        j.side_effect=[[],TimeoutError(),[]]
        with self.assertRaises(TimeoutError):
            e.enroll(self.m,self.a,trader(),'USD',2000,True,self.path)
        old=json.loads(self.path.read_text())
        self.assertIsNone(e.enroll(old,self.a,trader(),'USD',2000,True,self.path))
        self.assertEqual(j.call_count,3)

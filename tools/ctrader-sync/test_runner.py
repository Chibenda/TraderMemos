import json, hashlib, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import runner

class TestRunner(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.m={'suffix':'1234','target':'test','start':1000}
        self.row=(7,{'symbol':'XAUUSD','fills':[]},2000,3,.6,0,2.4,True)
        self.root=patch.object(runner,'ROOT',Path(self.tmp.name))
        self.root.start()
    def tearDown(self):
        self.root.stop()
        self.tmp.cleanup()
    @patch('runner.upload')
    @patch('runner.collect')
    def test_preview_then_repeat(self,collect,upload):
        collect.return_value=[self.row]
        runner.apply_one(None,9,self.m,3000,False)
        upload.assert_not_called()
        self.assertFalse(list(Path(self.tmp.name).glob('*.json')))
        runner.apply_one(None,9,self.m,3000,True)
        runner.apply_one(None,9,self.m,4000,True)
        upload.assert_called_once()
    @patch('runner.upload',side_effect=TimeoutError)
    @patch('runner.collect')
    def test_uncertain_upload(self,collect,upload):
        collect.return_value=[self.row]
        with self.assertRaises(TimeoutError):
            runner.apply_one(None,9,self.m,3000,True)
        with self.assertRaises(RuntimeError):
            runner.apply_one(None,9,self.m,4000,True)
        upload.assert_called_once()
    @patch('runner.upload')
    @patch('runner.collect')
    def test_mismatch(self,collect,upload):
        collect.return_value=[self.row[:-1]+(False,)]
        with self.assertRaises(RuntimeError):
            runner.apply_one(None,9,self.m,3000,True)
        upload.assert_not_called()

if __name__=='__main__':
    unittest.main()

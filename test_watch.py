from unittest import TestCase
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from watch_data import matcher, read_articles
from market_watch import CACHE


class WatchTests(TestCase):
    def test_matching(self):
        find = matcher({'2330':'台積電','4906':'正文','1303':'南亞','2408':'南亞科','2025':'千興'})
        self.assertEqual(find('正文 2025年 台積電、2330、南亞科'),['2330','2408'])
        self.assertEqual(find('TSMC 護國神山 https://example.org/4906'),['2330'])

    def test_corrupt(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/'broken.json'
            raw = '[{"a_ID":1,"g_推文":{"1":{}}},[{"a_ID":2},{"a_ID":'
            p.write_text(raw,encoding='utf8')
            issues=[]
            self.assertEqual([r['a_ID'] for r in read_articles(p,issues)],[1,2])
            self.assertTrue(issues)
            self.assertEqual(p.read_text(encoding='utf8'),raw)

    def test_snapshot(self):
        if not (CACHE/"summary.json").exists():
            self.skipTest("Requires generated local snapshot")
        data=json.loads((CACHE/'summary.json').read_bytes())
        for r in data['rows']:
            self.assertEqual(len(r),9)
            self.assertTrue(set(r[2])<=data['names'].keys())
            self.assertGreaterEqual(r[5],r[6]+r[7])
            self.assertEqual(len(r[3]),4)
            self.assertEqual(len(r[4]),4)
        self.assertTrue(all(x[0]>0 for x in data['market'].values()))


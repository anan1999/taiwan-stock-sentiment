"""Offline checks for TAIFEX data conversions and cache structure."""
from datetime import date, timedelta
import json
import math
import unittest

from derivatives import PATH, parse_pc, parse_vix, windows


class DerivativesTest(unittest.TestCase):
    first=date(2026,12,1)
    last=date(2026,12,11)
    sample=('日期,賣權成交量,買權成交量,買賣權成交量比率%,賣權未平倉量,買權未平倉量,買賣權未平倉量比率%\r\r\n'
            '2026/12/11,324847,387129,83.91,62493,112104,55.75,\r\r\n')

    def test_percentage_points(self):
        for enc in ('cp950','utf-8-sig'):
            self.assertEqual(parse_pc(self.sample.encode(enc),self.first,self.last),
                             {'2026-12-11':{'pc':83.91,'oi':55.75}})

    def test_pc_guards(self):
        for sample in [self.sample.replace('83.91','83.00'),self.sample.replace('55.75','nan'),
                       self.sample.replace('12/11','12/12'),'<html>error</html>']:
            with self.assertRaises(ValueError):
                parse_pc(sample.encode(),self.first,self.last)

    def test_vix(self):
        obj={'startDate':'20261201','endDate':'20261211','TrendData':[{'Time':'20261211','Price':42.69}]}
        self.assertEqual(parse_vix({'d':json.dumps(obj)},self.first,self.last),{'2026-12-11':{'vix':42.69}})
        for time,price in [('20261212',40),('20261211',0),('20261211','nan')]:
            obj['TrendData']=[dict(Time=time,Price=price)]
            with self.assertRaises(ValueError):
                parse_vix({'d':json.dumps(obj)},self.first,self.last)

    def test_sparse_windows(self):
        days=[self.first+timedelta(days=d) for d in [0,1,29,30,31,55,120]]
        spans=list(windows(days))
        self.assertTrue(all(0<=(b-a).days<30 for a,b in spans))
        for d in days:
            self.assertEqual(sum(a<=d<=b for a,b in spans),1)

    @unittest.skipUnless(PATH.exists(),'No TAIFEX cache yet')
    def test_cache(self):
        for day,row in json.loads(PATH.read_bytes()).items():
            self.assertEqual(date.fromisoformat(day).isoformat(),day)
            self.assertTrue(row and set(row)<={'pc','oi','vix'})
            self.assertTrue(all(math.isfinite(x) and x>=0 for x in row.values()))

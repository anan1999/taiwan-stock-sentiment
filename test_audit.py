"""Independent offline regression tests. Run python test_audit.py for timestamp coverage."""
from bisect import bisect_left
from collections import Counter
from datetime import timedelta
import json
import re
import unittest

from cutoff import eligible
import flows
import stance
from watch_data import CACHE, ROOT, parse_date, read_articles


def timestamp_audit():
    """Classify PTT timestamps at minute precision, with Dec/Jan rollover."""
    counts = Counter()
    stamp = re.compile(r'(\d\d)/(\d\d) (\d\d):(\d\d)')
    for path in sorted((ROOT/'data').glob('????????.json')):
        for article in read_articles(path, []):
            try:
                posted = parse_date(article['d_日期']).replace(second=0)
            except (KeyError, ValueError, TypeError):
                continue
            end = (posted + timedelta(hours=15)).replace(hour=9, minute=0)
            for msg in article['g_推文'].values():
                match = stamp.search(msg.get('留言時間',''))
                if not match:
                    counts['unknown'] += 1
                    continue
                month, day, hour, minute = map(int, match.groups())
                year = end.year + int(end.month==12 and month==1) - int(end.month==1 and month==12)
                try:
                    ts = end.replace(year=year, month=month, day=day, hour=hour, minute=minute)
                except ValueError:
                    counts['unknown'] += 1
                    continue
                category = 'early' if ts<posted else 'late' if ts>=end else 'within'
                counts[category] += 1
    return counts


class Audit(unittest.TestCase):
    def test_units_and_date_guard(self):
        fund = dict(stat='OK',date='20261211',data=[
            ['外資及陸資(不含外資自營商)','-1,234'],['外資自營商','40'],
            ['投信','56'],['自營商(避險)','-7'],['自營商(自行買賣)','30']])
        margin = dict(stat='OK',date='20261211',tables=[{'data':[
            ['融資金額(仟元)','1,100','1,022'],['融券(交易單位)','100','118']]}])
        self.assertEqual(flows.parse(fund,margin,'20261211'),[-1234,56,23,1022000,-78000,118,18])
        for report in [fund,margin]:
            report['date']='20261210'
            with self.assertRaises(ValueError):
                flows.parse(fund,margin,'20261211')
            report['date']='20261211'

    def test_stance(self):
        self.assertEqual(stance.measure(['繼續買進','看空','同時看多看空','看多？','不看好','反串看多']),[1,1,3,1])

    def test_actual_market_and_flow_keys(self):
        if not (CACHE/"summary.json").exists():
            self.skipTest("Requires generated local snapshot")
        summary = json.loads((CACHE/'summary.json').read_bytes())
        market = summary['market']
        self.assertTrue(all(len(r)==3 and min(r)>0 for r in market.values()))
        if not flows.PATH.exists():
            self.skipTest('TWSE flows not downloaded yet')
        reports = json.loads(flows.PATH.read_bytes())
        self.assertTrue(reports)
        self.assertFalse(set(reports)-set(market))
        self.assertTrue(all(len(r)==7 and r[3]>0 and r[5]>=0 for r in reports.values()))
        dates=sorted(market)
        for d in {row[0] for row in summary['rows']}:
            i=bisect_left(dates,d)
            if i:
                self.assertLess(dates[i-1],d)
        # Same-report previous balances can reflect revisions. They must still be nonnegative.
        self.assertTrue(all(r[3]-r[4]>=0 and r[5]-r[6]>=0 for r in reports.values()))

    def test_cutoff(self):
        start = parse_date("Thu Dec 31 23:59:48 2026")
        for text,want in [('12/31 23:58',False),('12/31 23:59',True),
                          ('01/01 08:59',True),('01/01 09:00',False),
                          ('01/01 10:00',False),('99/99 00:00',False),('',False)]:
            self.assertEqual(eligible(start,{'留言時間':text}),want,text)
        today = parse_date("Sun Dec 13 08:58:00 2026")
        self.assertFalse(eligible(today,{'留言時間':'12/13 09:00'}))
        self.assertTrue(eligible(today,{'留言時間':' 12/13 08:59 '}))
        self.assertFalse(eligible(today,{}))

    def test_stance_cache_alignment(self):
        if not (CACHE/"summary.json").exists():
            self.skipTest("Requires generated local snapshot")
        data=json.loads((CACHE/'summary.json').read_bytes())
        before=[len(r) for r in data['rows']]
        stance.enrich(data)
        self.assertNotIn('ids',data)
        for offset,row in zip(before,data['rows'],strict=True):
            self.assertEqual(sum(row[offset]),row[5])
            self.assertEqual(len(row[offset]),4)


if __name__=='__main__':
    print('PTT comment timestamps:',timestamp_audit())
    unittest.main()

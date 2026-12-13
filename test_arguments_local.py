from unittest import TestCase
from arguments_local import extract,enrich,CACHE
import json


class ArgumentsTests(TestCase):
    def test_conditional(self):
        body='若下季營收持續成長，獲利有望回升。'
        item=extract(body)
        self.assertEqual((item['kind'],item['horizon'],item['confidence']),('基本面','中期','條件式'))
        self.assertIn(item['evidence'],body)

    def test_unknown(self):
        for s in ('本文無任何論點','本益比','向大家問好','推 example_user：今年營收成長百分之二十','帳號 example_id 營收大幅提升持續成長','股價受到利率決策影響 192.0.2.1'):
            self.assertEqual(extract(s),{})

    def test_classification(self):
        for text,kind in [('外資持續賣超導致短線承壓','籌碼'),('股價突破季線後持續攀升','技術面'),('升息造成景氣持續放緩','總體政策'),('本益比過高導致股價下修','估值'),('產能擴張導致報價下滑','產業供需')]:
            self.assertEqual(extract(text)['kind'],kind)

    def test_alignment(self):
        if not (CACHE/"summary.json").exists():
            self.skipTest("Requires generated local snapshot")
        data=json.loads((CACHE/'summary.json').read_bytes())
        data['rows'].append(['', '', [], [], [],0,0,0,'Threads'])
        data['ids'].append(['Threads','abc'])
        before=len(data['ids'])
        enrich(data)
        self.assertEqual(data['rows'][-1][-1],{})
        self.assertEqual(len(data['ids']),before)
        self.assertTrue(all(len(r)==10 and isinstance(r[-1],dict) and len(r[-1].get('evidence',''))<=84 for r in data['rows']))
        self.assertTrue(any(r[-1] for r in data['rows']))


import unittest
from market_lens import _comment_cue

class ContextTests(unittest.TestCase):
    def test_exclusions(self):
        for text in ['我不認為會漲','想請問該看多嗎？','老師看空','看多但我看空','昨天我買了','「看多」']:
            with self.subTest(text=text):
                self.assertIsNone(_comment_cue(text))

    def test_signals(self):
        for text,expected in [('我看多',1),('我看空',2),('空單續抱',2),('穩了我先跑',0),('看多才怪',0)]:
            with self.subTest(text=text):
                self.assertEqual(_comment_cue(text),expected)

    def test_first_weekend_of_month(self):
        import market_watch as m
        from tempfile import TemporaryDirectory
        from datetime import date
        from pathlib import Path
        from unittest.mock import patch

        def fetch(url,**params):
            if url in (m.LISTED,m.OTC):
                return []
            if params['date']=='20260701':
                return {'data':[['115/07/31','123','1230','2','20000']]}
            return {'data':[]}

        with TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'data').mkdir()
            (root/'data'/'20260801.json').write_text('[]')
            with patch.multiple(m,ROOT=root,CACHE=root/'cache',get=fetch,
                                report_day=lambda:date(2026,8,1)),patch.object(m.time,'sleep'):
                m.refresh()
                self.assertIn('2026-07-31',(m.CACHE/'202607.json').read_text())

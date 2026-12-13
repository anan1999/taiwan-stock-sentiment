import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest
import dashboard

class SectorPipelineTests(unittest.TestCase):
    def test_bad_issuer_snapshot_does_not_erase_other_market(self):
        import json
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            lens=root/'watch_cache/lens'
            lens.mkdir(parents=True)
            (lens/'tpex.json').write_text(json.dumps({'codes':{'6488':'24'}}),encoding='utf-8')
            for bad in ('{','[]','{"codes":null}'):
                (lens/'twse.json').write_text(bad,encoding='utf-8')
                self.assertEqual(dashboard.load_issuer_markets(root),{'6488':'tpex'})
            (lens/'twse.json').write_text(json.dumps({'codes':{
                '2330':'24','private-author':'24','１２３４':'24','2454':'unknown','2317':['24']}}),encoding='utf-8')
            self.assertEqual(dashboard.load_issuer_markets(root),{'6488':'tpex','2330':'twse'})

    def test_failed_market_marks_stage_and_keeps_other_result(self):
        result={'sources':{'twse':{'status':'partial','error':'ValueError'},'tpex':{'status':'ok','error':None}}}
        self.assertEqual(dashboard.sector_source_failures(result),['twse'])
        with tempfile.TemporaryDirectory() as folder,patch.object(dashboard,'CACHE',Path(folder)),patch.object(dashboard,'STEPS',[]):
            returned=dashboard.run('sector_trading',lambda:result)
            self.assertIs(returned,result)
            self.assertEqual(dashboard.STEPS[-1]['result'],'SourceUnavailable')
            self.assertEqual(dashboard.STEPS[-1]['sources_failed'],['twse'])

    def test_bounded_backlog_is_not_a_source_error(self):
        result={'sources':{'twse':{'status':'partial','error':None},'tpex':{'status':'ok','error':None}}}
        self.assertEqual(dashboard.sector_source_failures(result),[])
        self.assertEqual(dashboard.sector_source_failures({'sources':{}}),['twse','tpex'])

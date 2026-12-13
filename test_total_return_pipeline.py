import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest
import dashboard

class TotalReturnPipelineTests(unittest.TestCase):
    def test_errors_and_missing_source_trigger_retry(self):
        for data in ({},{'source':{'status':'empty','error':None}},{'source':{'status':'busy','error':None}},
                     {'source':{'status':'error','error':'ValueError'}}):
            with self.subTest(data=data):self.assertTrue(dashboard.total_return_source_failure(data))
        with tempfile.TemporaryDirectory() as folder,patch.object(dashboard,'CACHE',Path(folder)),patch.object(dashboard,'STEPS',[]):
            dashboard.run('total_return',lambda:{'source':{'status':'error','error':'ValueError'}})
            self.assertEqual(dashboard.STEPS[-1]['result'],'SourceUnavailable')
            self.assertEqual(dashboard.STEPS[-1]['sources_failed'],['twse'])

    def test_partial_backlog_without_error_is_usable(self):
        for status in ('partial','ok'):
            self.assertFalse(dashboard.total_return_source_failure({'source':{'status':status,'error':None}}))


class ResearchCacheGateTests(unittest.TestCase):
    def setup_files(self,root,raw,state=None):
        import json
        cache=root/'watch_cache'
        folder=cache/'total_return'
        folder.mkdir(parents=True)
        (cache/'202502.json').write_text(raw,encoding='utf-8')
        record={'schema_version':1,'month':'202502','fetched_at':'2025-02-07T17:00:00+08:00',
                'series':{'2025-02-06':110}}
        (folder/'202502.json').write_text(json.dumps(record),encoding='utf-8')
        if state is not None:(folder/'state.json').write_text(state,encoding='utf-8')

    def test_bad_raw_month_never_runs_any_basis_or_shrinks_into_success(self):
        from datetime import datetime
        from daily_common import TAIPEI
        import total_return_research as study
        bads=['{"2025-02-06":[-1,1,2],"2025-02-06":[100,1,2]}',
              '{"2025-01-31":[100,1,2]}','{"2025-02-06":[100]}','{}']
        for bad in bads:
            with self.subTest(raw=bad),tempfile.TemporaryDirectory() as folder:
                root=Path(folder)
                self.setup_files(root,bad)
                with patch.object(study,'build',return_value={'signals':[]}),patch.object(study,'evaluate') as evaluate:
                    report=study.build_report(root,now=datetime(2025,2,7,17,tzinfo=TAIPEI))
                evaluate.assert_not_called()
                self.assertEqual(report['invalid_raw_months'],['202502'])
                for mode in report['modes'].values():
                    self.assertEqual(mode['status'],'insufficient')
                    self.assertEqual(mode['bases'],{})
                    self.assertEqual(mode['reason'],'InvalidCache')

    def test_duplicate_failure_state_is_not_treated_as_no_error(self):
        from datetime import datetime
        from daily_common import TAIPEI
        import total_return_research as study
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            text='{"202502":"ReadTimeout","202502":"HTTPError"}'
            self.setup_files(root,'{"2025-02-06":[100,1,2]}',text)
            with patch.object(study,'build',return_value={'signals':[]}),patch.object(study,'evaluate') as evaluate:
                report=study.build_report(root,now=datetime(2025,2,7,17,tzinfo=TAIPEI))
            evaluate.assert_not_called()
            self.assertEqual(report['source']['error'],'InvalidCache')
            self.assertEqual((root/'watch_cache/total_return/state.json').read_text(encoding='utf-8'),text)

    def test_valid_cached_data_remains_researchable_after_network_failure(self):
        from datetime import datetime
        from daily_common import TAIPEI
        import total_return_research as study
        from walkforward import evaluate as real_evaluate
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            self.setup_files(root,'{"2025-02-06":[100,1,2]}','{"202502":"HTTPError"}')
            with patch.object(study,'build',return_value={'signals':[]}),patch.object(study,'evaluate',wraps=real_evaluate) as evaluate:
                report=study.build_report(root,now=datetime(2025,2,7,17,tzinfo=TAIPEI))
            self.assertEqual(report['source']['error'],'HTTPError')
            self.assertEqual(evaluate.call_count,4)
            self.assertTrue(all(mode['status']=='compared' for mode in report['modes'].values()))

    def test_legacy_price_report_rejects_bad_raw_month_before_writing(self):
        import research_report as legacy
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            cache=root/'watch_cache'
            cache.mkdir()
            (cache/'202502.json').write_text('{"2025-02-06":[-1,1,2],"2025-02-06":[100,1,2]}',encoding='utf-8')
            previous=cache/'research_report.json'
            previous.write_text('preserve previous report',encoding='utf-8')
            with patch.object(legacy,'ROOT',root),patch.object(legacy,'build') as build:
                with self.assertRaises(ValueError):legacy.main()
            build.assert_not_called()
            self.assertEqual(previous.read_text(encoding='utf-8'),'preserve previous report')

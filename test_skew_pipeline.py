import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest
import dashboard

class SkewPipelineTests(unittest.TestCase):
    def test_source_failure_marks_taifex_and_preserves_result(self):
        data={'source':{'status':'error','error':'InvalidCache'}}
        with tempfile.TemporaryDirectory() as folder,patch.object(dashboard,'CACHE',Path(folder)),patch.object(dashboard,'STEPS',[]):
            returned=dashboard.run('option_skew',lambda:data)
            self.assertIs(returned,data)
            self.assertEqual(dashboard.STEPS[-1]['result'],'SourceUnavailable')
            self.assertEqual(dashboard.STEPS[-1]['sources_failed'],['taifex'])

    def test_good_acquisition_with_unestimable_quotes_is_not_transport_error(self):
        data={'days':{'2026-01-02':{'status':'insufficient','skew_pp':None}},
              'source':{'status':'partial','error':None}}
        self.assertFalse(dashboard.total_return_source_failure(data))

    def test_future_failure_state_stops_requests_and_is_preserved(self):
        import json
        from datetime import datetime
        from daily_common import TAIPEI
        import option_skew
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            cache=root/'watch_cache'
            (cache/'option_skew').mkdir(parents=True)
            (cache/'202601.json').write_text(json.dumps({'2026-01-02':[100,1,100]}),encoding='utf-8')
            state=cache/'option_skew/state.json'
            text='{"9999-12-31":"HTTPError"}'
            state.write_text(text,encoding='utf-8')
            with patch.object(option_skew,'_fetch') as fetch:
                result=option_skew.update(root,now=datetime(2026,1,3,17,tzinfo=TAIPEI))
            fetch.assert_not_called()
            self.assertEqual(result['source']['error'],'InvalidCache')
            self.assertEqual(state.read_text(encoding='utf-8'),text)

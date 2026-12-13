import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import dashboard

class EventPipelineTest(TestCase):
    def test_failure_is_recorded_without_losing_cached_result(self):
        data={"sources":{key:{"status":"error"} for key in dashboard.event_sources.URLS}}
        with TemporaryDirectory() as tmp:
            cache=Path(tmp)
            with patch.object(dashboard,"CACHE",cache),patch.object(dashboard,"STEPS",[]):
                self.assertIs(dashboard.run("event_sources",lambda:data),data)
                rows=json.loads((cache/"last_run.json").read_bytes())
            self.assertEqual(rows[-1]["result"],"SourceUnavailable")
            self.assertEqual(set(rows[-1]["sources_failed"]),set(dashboard.event_sources.URLS))

    def test_all_sources_required_for_success(self):
        self.assertTrue(dashboard.event_source_failures({}))
        data={"sources":{key:{"status":"ok"} for key in dashboard.event_sources.URLS}}
        self.assertEqual(dashboard.event_source_failures(data),[])

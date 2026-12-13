import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
import json
import daily_pipeline as job

class PipelineTests(unittest.TestCase):
    def test_alert_runs_after_success_is_published_and_cannot_fail_collection(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            def broken_alert(*,root):
                saved=json.loads((root/'watch_cache/daily_status.json').read_text(encoding='utf8'))
                self.assertTrue(saved['ok'])
                self.assertEqual(len(saved['steps']),2)
                raise RuntimeError('PRIVATE ERROR MUST NOT BE PUBLISHED')
            with patch.object(job.subprocess,'run',return_value=SimpleNamespace(returncode=0)),patch.object(job,'build_report',return_value={'warnings':[]}),patch.object(job,'markdown',return_value='fixture'):
                self.assertEqual(job.execute(root,alert_runner=broken_alert),0)
            self.assertNotIn('PRIVATE ERROR',(root/'watch_cache/daily_status.json').read_text(encoding='utf8'))

    def test_failed_update_never_checks_sentiment_alerts(self):
        with TemporaryDirectory() as temp:
            with patch.object(job.subprocess,'run',return_value=SimpleNamespace(returncode=1)),patch.object(job,'build_report',return_value={'warnings':[]}),patch.object(job,'markdown',return_value='fixture'):
                from unittest.mock import Mock
                alerts=Mock()
                self.assertEqual(job.execute(Path(temp),alert_runner=alerts),1)
                alerts.assert_not_called()

    def test_failure_stops_and_saves(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(job.subprocess,"run",return_value=SimpleNamespace(returncode=7)) as run,patch.object(job,"build_report",return_value={"warnings":["missing"]}),patch.object(job,"markdown",return_value="test report"):

                self.assertEqual(job.execute(root),1)
                self.assertEqual(run.call_count,1)
            data=json.loads((root/"watch_cache"/"daily_status.json").read_text(encoding="utf8"))
            self.assertFalse(data["ok"])
            self.assertEqual(data["steps"],[{"stage":"crawl","exit_code":7}])

    def test_success(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(job.subprocess,"run",return_value=SimpleNamespace(returncode=0)) as run,patch.object(job,"build_report",return_value={"warnings":[]}),patch.object(job,"markdown",return_value="test report"):

                self.assertEqual(job.execute(root),0)
                self.assertEqual(run.call_count,2)

    def test_quality_failure_does_not_leave_old_success(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(job.subprocess,"run",return_value=SimpleNamespace(returncode=0)),patch.object(job,"build_report",side_effect=ValueError("fixture")):
                self.assertEqual(job.execute(root),1)
            data=json.loads((root/"watch_cache"/"daily_status.json").read_text(encoding="utf8"))
            self.assertFalse(data["ok"])
            self.assertEqual(len(data["steps"]),2)

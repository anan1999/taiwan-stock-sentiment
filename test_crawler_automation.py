import json
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import crawler_automation as automation
from daily_common import TAIPEI


NOW = datetime(2026, 12, 13, 10, 0, tzinfo=TAIPEI)


class CrawlerAutomationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        data = self.root / "data"
        data.mkdir()
        # Leave one known day missing so the backfill job is due.
        (data / "20261211.json").write_text("{}", encoding="utf-8")

    @staticmethod
    def successful_runner(*args, **kwargs):
        return Mock(returncode=0)

    def test_successful_daily_runs_only_once_per_report_day(self):
        calls = []

        def runner(command, **kwargs):
            calls.append(Path(command[1]).name)
            return Mock(returncode=0)

        first = automation.run(self.root, NOW, runner)
        first_calls = list(calls)
        second = automation.run(self.root, NOW + timedelta(minutes=5), runner)

        self.assertEqual(first_calls.count("daily_pipeline.py"), 1)
        self.assertEqual(calls.count("daily_pipeline.py"), 1)
        self.assertEqual(second["daily"]["last_success_day"], first["daily"]["last_success_day"])
        self.assertFalse(second["failed_jobs"])

    def test_failed_daily_is_retried_on_next_run(self):
        daily_attempts = 0

        def runner(command, **kwargs):
            nonlocal daily_attempts
            if Path(command[1]).name == "daily_pipeline.py":
                daily_attempts += 1
                return Mock(returncode=1 if daily_attempts == 1 else 0)
            return Mock(returncode=0)

        first = automation.run(self.root, NOW, runner)
        second = automation.run(self.root, NOW + timedelta(minutes=5), runner)

        self.assertIn("daily", first["failed_jobs"])
        self.assertEqual(daily_attempts, 2)
        self.assertEqual(second["daily"]["last_success_day"], "2026-12-13")

    def test_snapshot_is_throttled_for_one_hour(self):
        calls = []

        def runner(command, **kwargs):
            calls.append(Path(command[1]).name)
            return Mock(returncode=0)

        before_boundary = NOW.replace(minute=59, second=0)
        automation.run(self.root, before_boundary, runner)
        automation.run(self.root, before_boundary + timedelta(minutes=1), runner)
        # A second attempt in the new bucket is suppressed even though it is
        # only a minute after the first attempt.
        automation.run(self.root, before_boundary + timedelta(minutes=2), runner)
        self.assertEqual(calls.count("snapshot_capture.py"), 2)
        # At the next exact hour boundary a fresh snapshot is due.
        automation.run(self.root, before_boundary + timedelta(hours=1, minutes=1), runner)
        self.assertEqual(calls.count("snapshot_capture.py"), 3)

    def test_backfill_end_is_strictly_yesterday(self):
        commands = []

        def runner(command, **kwargs):
            commands.append(command)
            return Mock(returncode=0)

        automation.run(self.root, NOW, runner)
        backfill = next(command for command in commands if Path(command[1]).name == "history_backfill.py")
        end_index = backfill.index("--end")
        self.assertEqual(backfill[end_index + 1], "2026-12-12")
        self.assertNotEqual(backfill[end_index + 1], "2026-12-13")
        self.assertIn("--retry-aware", backfill)

    def test_job_failure_does_not_stop_later_jobs_and_status_hides_error_text(self):
        calls = []

        def runner(command, **kwargs):
            job = Path(command[1]).name
            calls.append(job)
            return Mock(returncode=7 if job == "snapshot_capture.py" else 0)

        result = automation.run(self.root, NOW, runner)
        self.assertEqual(calls, ["snapshot_capture.py", "daily_pipeline.py", "history_backfill.py"])
        self.assertEqual(result["failed_jobs"], ["snapshot"])

        state_path = self.root / "watch_cache" / "automation" / "state.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        saved["snapshot"]["error"] = "private output: secret-token"
        state_path.write_text(json.dumps(saved), encoding="utf-8")
        visible = automation.status(self.root)
        self.assertIsNone(visible["snapshot"]["error"])
        self.assertNotIn("secret-token", json.dumps(visible))

    def test_running_phase_is_saved_before_child_and_notification_failure_is_isolated(self):
        phases=[]
        def runner(command,**kwargs):
            job={'snapshot_capture.py':'snapshot','daily_pipeline.py':'daily','history_backfill.py':'backfill'}[Path(command[1]).name]
            state=json.loads((self.root/'watch_cache/automation/state.json').read_text(encoding='utf-8'))
            phases.append(state[job]['phase'])
            self.assertIsNone(state[job]['exit_code'])
            return Mock(returncode=0)
        def broken_notifier(**kwargs):
            raise RuntimeError('synthetic-private-error')
        result=automation.run(self.root,NOW,runner,notifier=broken_notifier)
        self.assertEqual(phases,['running','running','running'])
        self.assertTrue(all(result[job]['phase']=='finished' for job in ('snapshot','daily','backfill')))
        self.assertFalse(result['failed_jobs'])
        self.assertEqual(result['notification_status'],'monitor_error')
        self.assertNotIn('synthetic-private-error',json.dumps(result))

    def test_os_lock_reports_busy_while_another_run_is_active(self):
        entered = threading.Event()
        release = threading.Event()

        def blocking_runner(command, **kwargs):
            entered.set()
            if not release.wait(timeout=3):
                raise TimeoutError("test runner timed out")
            return Mock(returncode=0)

        first_result = []
        thread = threading.Thread(target=lambda: first_result.append(
            automation.run(self.root, NOW, blocking_runner)
        ))
        thread.start()
        self.assertTrue(entered.wait(timeout=2), "first run did not acquire its lock")
        try:
            second = automation.run(self.root, NOW, self.successful_runner)
            self.assertTrue(second["busy"])
            self.assertFalse(second["failed_jobs"])
        finally:
            release.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(first_result[0]["busy"])


if __name__ == "__main__":
    unittest.main()

"""Offline contract tests for the collection scheduler.

The fake runner writes only the private result file named by the engine.  No
network access or live crawler process is needed by these tests.
"""

import json
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import collect_data
import collect_worker


UTC = timezone.utc


def at(minutes=0, *, base=None):
    base = base or datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    return base + timedelta(minutes=minutes)


class ReceiptRunner:
    """A subprocess.run-shaped fake that emits an atomic worker receipt."""

    def __init__(self, *, status="ok", error=None, counts=None, returncode=0,
                 omit_receipt=False, invalid_receipt=None):
        self.status = status
        self.error = error
        self.counts = counts or {"records": 3}
        self.returncode = returncode
        self.omit_receipt = omit_receipt
        self.invalid_receipt = invalid_receipt
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((list(command), kwargs))
        result_path = Path(command[command.index("--result") + 1])
        if not self.omit_receipt:
            receipt = self.invalid_receipt or {
                "status": self.status,
                "error": self.error,
                "counts": self.counts,
            }
            temp_path = result_path.with_suffix(result_path.suffix + ".tmp")
            temp_path.write_text(json.dumps(receipt), encoding="utf-8")
            os.replace(temp_path, result_path)
        return subprocess.CompletedProcess(command, self.returncode)


class CollectDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = "ptt_snapshot"

    def tearDown(self):
        self.tmp.cleanup()

    def run_source(self, runner, *, now=None, **kwargs):
        return collect_data.run(
            root=self.root,
            now=now or at(),
            sources=[self.source],
            runner=runner,
            **kwargs,
        )

    def test_plan_is_read_only_and_reports_due_and_blocked_sources(self):
        before = list(self.root.rglob("*"))
        result = collect_data.plan(root=self.root, now=at())
        after = list(self.root.rglob("*"))
        self.assertEqual(before, after)
        self.assertIn(self.source, result["sources"])
        self.assertEqual(result["sources"][self.source]["plan_status"], "due")
        self.assertTrue(set(collect_worker.BLOCKED).issubset(result["blocked"]))

    def test_unknown_and_blocked_ids_are_rejected_without_running(self):
        runner = ReceiptRunner()
        with self.assertRaises(ValueError):
            collect_data.run(root=self.root, now=at(), sources=["not_a_source"], runner=runner)
        blocked = next(iter(collect_worker.BLOCKED))
        with self.assertRaises(ValueError):
            collect_data.run(root=self.root, now=at(), sources=[blocked], runner=runner)
        self.assertEqual(runner.calls, [])

    def test_success_requires_a_valid_receipt_and_deduplicates(self):
        runner = ReceiptRunner(counts={"records": 12, "requests": 2})
        first = self.run_source(runner)
        self.assertEqual(len(runner.calls), 1)
        entry = first["sources"][self.source]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["counts"]["records"], 12)
        self.assertEqual(entry["failures"], 0)

        second = self.run_source(runner)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(second["sources"][self.source]["last_success_at"], entry["last_success_at"])

    def test_zero_exit_without_receipt_is_a_failure(self):
        result = self.run_source(ReceiptRunner(omit_receipt=True))
        entry = result["sources"][self.source]
        self.assertNotEqual(entry["status"], "ok")
        self.assertTrue(entry["error"])
        self.assertEqual(entry["failures"], 1)

    def test_invalid_receipt_and_exit_mismatch_do_not_count_as_success(self):
        cases = (
            ReceiptRunner(invalid_receipt={"status": "ok", "error": None, "counts": {"records": True}}),
            ReceiptRunner(status="ok", returncode=1),
        )
        for runner in cases:
            with self.subTest(runner=runner):
                result = self.run_source(runner, force=True)
                entry = result["sources"][self.source]
                self.assertNotEqual(entry["status"], "ok")
                self.assertTrue(entry["error"])

    def test_partial_result_retries_and_preserves_prior_success(self):
        self.run_source(ReceiptRunner())
        old_success = collect_data.status(root=self.root)["sources"][self.source]["last_success_at"]
        partial = self.run_source(
            ReceiptRunner(status="partial", error="IncompleteCoverage", returncode=1),
            now=at(minutes=1),
            force=True,
        )
        entry = partial["sources"][self.source]
        self.assertEqual(entry["status"], "partial")
        self.assertEqual(entry["last_success_at"], old_success)
        self.assertEqual(entry["failures"], 1)
        self.assertIsNotNone(entry["next_retry_at"])

    def test_retry_delay_grows_exponentially_to_a_capped_schedule(self):
        runner = ReceiptRunner(status="error", error="SourceUnavailable", returncode=1)
        delays = []
        minute = 0
        for expected in (15, 30, 60, 120):
            result = self.run_source(runner, now=at(minutes=minute), force=True)
            entry = result["sources"][self.source]
            retry = datetime.fromisoformat(entry["next_retry_at"])
            attempt = datetime.fromisoformat(entry["last_attempt_at"])
            delay = int((retry - attempt).total_seconds() // 60)
            delays.append(delay)
            self.assertEqual(delay, expected)
            minute += expected + 1
        self.assertEqual(delays, [15, 30, 60, 120])

    def test_clock_rollback_and_future_receipt_are_reported_as_stale(self):
        self.run_source(ReceiptRunner(), now=at())
        earlier = collect_data.plan(root=self.root, now=at(minutes=-1), sources=[self.source])
        self.assertEqual(earlier["state_error"], "ClockRollback")
        rolled_back = self.run_source(ReceiptRunner(), now=at(minutes=-1), force=True)
        self.assertEqual(rolled_back["state_error"], "ClockRollback")

        state_path = self.root / "watch_cache" / "collection" / "state.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        saved["sources"][self.source]["last_success_at"] = at(minutes=10).isoformat()
        state_path.write_text(json.dumps(saved), encoding="utf-8")
        stale = collect_data.plan(root=self.root, now=at(), sources=[self.source])
        self.assertEqual(stale["state_error"], "ClockRollback")

    def test_max_jobs_limits_launches(self):
        sources = ["ptt_snapshot", "ptt_daily", "market"]
        runner = ReceiptRunner()
        result = collect_data.run(root=self.root, now=at(), sources=sources, runner=runner, max_jobs=1)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(sum(1 for item in result["sources"].values() if item["last_attempt_at"]), 1)

    def test_failure_is_isolated_from_later_source(self):
        calls = []

        def mixed_runner(command, **kwargs):
            calls.append(command)
            source = command[command.index("--source") + 1]
            return ReceiptRunner(omit_receipt=True)(command, **kwargs) if source == "ptt_snapshot" else ReceiptRunner()(command, **kwargs)

        result = collect_data.run(
            root=self.root, now=at(), sources=["ptt_snapshot", "market"], runner=mixed_runner,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["sources"]["market"]["status"], "ok")
        self.assertIn("ptt_snapshot", result["failed_sources"])
        self.assertEqual(collect_data.status(root=self.root)["sources"]["market"]["status"], "ok")

    def test_existing_collection_lock_reports_busy_even_when_forced(self):
        lock_path = self.root / "watch_cache" / "collection" / "run.lock"
        lock_path.parent.mkdir(parents=True)
        runner = ReceiptRunner()
        with lock_path.open("a+b") as held:
            if os.name == "nt":
                import msvcrt
                held.seek(0)
                msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_source(runner, force=True)
        self.assertTrue(result["busy"])
        self.assertEqual(runner.calls, [])

    def test_running_receipt_is_recovered_as_interrupted_before_launch(self):
        state_path = self.root / "watch_cache" / "collection" / "state.json"
        state_path.parent.mkdir(parents=True)
        stamp = at().isoformat()
        running = {
            "last_success_at": None, "last_attempt_at": stamp, "phase": "running",
            "failures": 0, "next_retry_at": None, "status": None,
            "error": None, "counts": {},
        }
        state_path.write_text(json.dumps({"schema_version": 1, "sources": {self.source: running}}), encoding="utf-8")
        runner = ReceiptRunner()
        result = self.run_source(runner, now=at(minutes=1))
        entry = result["sources"][self.source]
        self.assertEqual(entry["phase"], "finished")
        self.assertEqual(entry["status"], "error")
        self.assertEqual(entry["error"], "Interrupted")
        self.assertEqual(entry["failures"], 1)
        self.assertEqual(runner.calls, [])

    def test_failed_running_state_persist_prevents_worker_launch(self):
        runner = ReceiptRunner()
        with patch.object(collect_data, "_persist", side_effect=OSError("disk full")):
            result = self.run_source(runner)
        self.assertEqual(result["state_error"], "StateWriteError")
        self.assertEqual(runner.calls, [])

    def test_corrupt_state_fails_closed_and_preserves_original_bytes(self):
        path = self.root / "watch_cache" / "collection" / "state.json"
        path.parent.mkdir(parents=True)
        original = b'{broken state\x00\xff'
        path.write_bytes(original)
        result = collect_data.run(root=self.root, now=at(), sources=[self.source], runner=ReceiptRunner())
        self.assertIn("state_error", result)
        self.assertEqual(path.read_bytes(), original)

    def test_force_skips_timing_gate_but_does_not_override_limits(self):
        runner = ReceiptRunner()
        self.run_source(runner)
        planned = collect_data.plan(root=self.root, now=at(minutes=1), sources=[self.source])
        self.assertNotEqual(planned["sources"][self.source]["plan_status"], "due")
        self.run_source(runner, now=at(minutes=1), force=True)
        self.assertEqual(len(runner.calls), 2)


if __name__ == "__main__":
    unittest.main()

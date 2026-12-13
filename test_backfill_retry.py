"""Synthetic regressions for retry-aware backfill selection and recovery."""

import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import history_backfill as backfill
from daily_common import TAIPEI
from test_history_backfill import DAY, NEXT_DAY, SyntheticBoard


class RetryAwareBackfillTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.manifest = self.root / "watch_cache" / "backfill_manifest.json"
        self.now = datetime(2025, 1, 10, 12, tzinfo=TAIPEI)

    def seed(self, dates, *, status="failed", attempts=2, last=None, next_retry=None):
        days = {}
        for day in dates:
            days[day.isoformat()] = {
                "status": status,
                "error": "Timeout" if status != "success" else "",
                "attempt_count": attempts,
                "last_attempt_at": (last or self.now - timedelta(days=1)).isoformat(),
                "next_retry_at": next_retry or (self.now - timedelta(minutes=1)).isoformat(),
            }
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text(json.dumps({"days": days}), encoding="utf-8")

    def run_backfill(self, start, end, **kwargs):
        return backfill.run(start, end, root=self.root, retry_aware=True,
                             as_of=self.now, **kwargs)

    def test_default_selection_stays_legacy_and_retry_mode_prioritizes_due_with_fresh(self):
        dates = [date(2025, 1, 1) + timedelta(days=i) for i in range(4)]
        # First two are failed and due; the rest are fresh. Legacy selection
        # remains chronological, while retry-aware reserves a fresh slot.
        self.seed(dates[:2], next_retry=(self.now - timedelta(minutes=1)).isoformat())
        with patch.object(backfill, "report_day", return_value=dates[-1] + timedelta(days=1)):
            legacy = backfill.run(dates[0], dates[-1], root=self.root, limit_days=2)
            aware = self.run_backfill(dates[0], dates[-1], limit_days=2)
        self.assertEqual(legacy["selected"], [d.isoformat() for d in dates[:2]])
        self.assertEqual(set(aware["selected"]), {dates[0].isoformat(), dates[2].isoformat()})

    def test_two_old_failures_do_not_block_fresh_work(self):
        dates = [date(2025, 2, 1) + timedelta(days=i) for i in range(4)]
        self.seed(dates[:2], last=self.now - timedelta(days=20),
                  next_retry=(self.now - timedelta(days=19)).isoformat())
        with patch.object(backfill, "report_day", return_value=dates[-1] + timedelta(days=1)):
            report = self.run_backfill(dates[0], dates[-1], limit_days=2)
        self.assertEqual(set(report["selected"]), {dates[0].isoformat(), dates[2].isoformat()})

    def test_due_retry_and_fresh_both_get_a_slot_when_limit_is_two(self):
        retry, fresh = date(2025, 3, 1), date(2025, 3, 2)
        self.seed([retry], next_retry=(self.now - timedelta(seconds=1)).isoformat())
        with patch.object(backfill, "report_day", return_value=fresh + timedelta(days=1)):
            report = self.run_backfill(retry, fresh, limit_days=2)
        self.assertEqual(set(report["selected"]), {retry.isoformat(), fresh.isoformat()})

    def test_cooldown_days_are_deferred_without_http(self):
        days = [date(2025, 4, 1) + timedelta(days=i) for i in range(3)]
        self.seed(days, next_retry=(self.now + timedelta(hours=1)).isoformat())
        board = SyntheticBoard()
        with patch.object(backfill, "report_day", return_value=days[-1] + timedelta(days=1)):
            report = self.run_backfill(days[0], days[-1], execute=True, get=board.get, limit_days=2)
        self.assertEqual(report["selected"], [])
        self.assertEqual(report["deferred"], len(days))
        self.assertEqual(board.calls, [])

    def test_retry_is_eligible_at_exact_due_boundary(self):
        day = date(2025, 5, 1)
        self.seed([day], next_retry=self.now.isoformat())
        with patch.object(backfill, "report_day", return_value=day + timedelta(days=1)):
            report = self.run_backfill(day, day, limit_days=1)
        self.assertEqual(report["selected"], [day.isoformat()])

    def test_backoff_caps_at_seven_days(self):
        day = date(2025, 6, 1)
        self.seed([day], attempts=40, last=self.now - timedelta(days=6),
                  next_retry=(self.now - timedelta(hours=1)).isoformat())
        board = SyntheticBoard()
        with patch.object(backfill, "report_day", return_value=day + timedelta(days=1)):
            self.run_backfill(day, day, execute=True, get=board.get, limit_days=1)
        record = json.loads(self.manifest.read_text(encoding="utf-8"))["days"][day.isoformat()]
        self.assertEqual(record["attempt_count"], 41)
        due = datetime.fromisoformat(record["next_retry_at"])
        self.assertEqual(due, datetime.fromisoformat(record["last_attempt_at"]) + timedelta(days=7))

    def test_attempt_is_persisted_before_collection_begins(self):
        day = date(2025, 7, 1)
        seen = []
        def collect(*args, **kwargs):
            seen.append(json.loads(self.manifest.read_text(encoding="utf-8"))["days"][day.isoformat()].copy())
            raise TimeoutError("synthetic timeout")
        with patch.object(backfill, "report_day", return_value=day + timedelta(days=1)), \
             patch.object(backfill, "collect", side_effect=collect):
            report = self.run_backfill(day, day, execute=True, limit_days=1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["attempt_count"], 1)
        self.assertEqual(report["results"][0]["status"], "failed")
        self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8"))["days"][day.isoformat()]["attempt_count"], 1)

    def test_base_exception_leaves_claim_persisted_and_retry_is_deferred(self):
        day = date(2025, 7, 2)
        def crash(*args, **kwargs):
            record = json.loads(self.manifest.read_text(encoding="utf-8"))["days"][day.isoformat()]
            self.assertEqual(record["attempt_count"], 1)
            self.assertEqual(record["status"], "failed")
            self.assertEqual(record["error"], "Interrupted")
            raise KeyboardInterrupt("simulated process interruption")
        with patch.object(backfill, "report_day", return_value=day + timedelta(days=1)), \
             patch.object(backfill, "collect", side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.run_backfill(day, day, execute=True, limit_days=1)
        record = json.loads(self.manifest.read_text(encoding="utf-8"))["days"][day.isoformat()]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error"], "Interrupted")
        self.assertEqual(record["attempt_count"], 1)
        self.assertTrue(record["next_retry_at"])
        with patch.object(backfill, "report_day", return_value=day + timedelta(days=1)):
            recovered = self.run_backfill(day, day, limit_days=1)
        self.assertEqual(recovered["selected"], [])
        self.assertEqual(recovered["deferred"], 1)

    def test_fresh_days_continue_across_runs_while_two_failures_cool_down(self):
        dates = [date(2025, 11, 1) + timedelta(days=i) for i in range(5)]
        self.seed(dates[:2], last=self.now - timedelta(days=6),
                  next_retry=(self.now + timedelta(days=1)).isoformat())
        board = SyntheticBoard()
        with patch.object(backfill, "report_day", return_value=dates[-1] + timedelta(days=1)):
            first = self.run_backfill(dates[0], dates[-1], execute=True, get=board.get,
                                      limit_days=2, max_pages=1)
        self.assertEqual(set(first["selected"]), {dates[2].isoformat(), dates[3].isoformat()})
        self.assertTrue(all(r["status"] in {"failed", "partial"} for r in first["results"]))
        # Advance eligibility clock without changing the original two retries:
        # both remain cooling down and the final fresh date is still selected.
        self.now += timedelta(minutes=5)
        with patch.object(backfill, "report_day", return_value=dates[-1] + timedelta(days=1)):
            second = self.run_backfill(dates[0], dates[-1], limit_days=2)
        self.assertIn(dates[4].isoformat(), second["selected"])
        self.assertGreaterEqual(second["deferred"], 2)

    def test_failed_partial_run_never_publishes_a_day_file(self):
        day = date(2025, 8, 1)
        board = SyntheticBoard()
        with patch.object(backfill, "report_day", return_value=day + timedelta(days=1)):
            report = self.run_backfill(day, day, execute=True, get=board.get, max_pages=1)
        self.assertIn(report["results"][0]["status"], {"failed", "partial"})
        self.assertFalse((self.root / "data" / f"{day:%Y%m%d}.json").exists())

    def test_success_still_never_overwrites_existing_file(self):
        day = date(2025, 9, 1)
        target = self.root / "data" / f"{day:%Y%m%d}.json"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"preserve these bytes")
        with patch.object(backfill, "report_day", return_value=day + timedelta(days=1)):
            report = self.run_backfill(day, day, execute=True, get=SyntheticBoard().get, limit_days=1)
        self.assertEqual(report["selected"], [])
        self.assertEqual(target.read_bytes(), b"preserve these bytes")

    def test_malformed_iso_offsets_fail_closed(self):
        day = date(2025, 10, 1)
        for stamp in ('2025-01-10T12:00:00+07:60',
                      '2025-01-10T12:00:00+08:99',
                      '2025-01-10 12:00:00+08:00'):
            with self.subTest(stamp=stamp):
                self.seed([day], next_retry=stamp)
                before = self.manifest.read_bytes()
                with patch.object(backfill, 'collect') as collect:
                    with self.assertRaises(ValueError):
                        self.run_backfill(day, day, execute=True)
                    collect.assert_not_called()
                self.assertEqual(self.manifest.read_bytes(), before)
        self.assertEqual(backfill.retry_timestamp('2025-01-10T04:00:00Z'), self.now)

    def test_invalid_manifest_fails_closed_without_rewriting_it(self):
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text('{"days":{"2025-10-01":{"attempt_count":"bad"}}}', encoding="utf-8")
        before = self.manifest.read_bytes()
        with patch.object(backfill, "report_day", return_value=date(2025, 10, 2)):
            with self.assertRaises(ValueError):
                self.run_backfill(date(2025, 10, 1), date(2025, 10, 1), limit_days=1)
        self.assertEqual(self.manifest.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

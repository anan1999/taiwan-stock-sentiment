"""Synthetic health-monitor behavior tests; no project corpus or OS notifications."""
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

import health_notifications as health


TZ = ZoneInfo("Asia/Taipei")


def at(day, hour=12, minute=0):
    return datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}:00+08:00")


def job(attempted, code=0, phase="finished", error=None, **extra):
    return {"attempted_at": attempted.isoformat(), "exit_code": code,
            "error": error, "phase": phase, **extra}


def state(**jobs):
    return {name: value for name, value in jobs.items()}


class DetectionTests(unittest.TestCase):
    def issues(self, value, now, enabled=None):
        return health.detect(value, now, enabled or (now - timedelta(days=2)))

    def test_failure_reports_typed_job_without_private_error_text(self):
        now = at("2026-12-13", 15)
        issues = self.issues(state(daily=job(at("2026-12-13", 9), 9,
                                           error="PRIVATE_TOKEN=do-not-display")), now)
        self.assertTrue(any(i.get("job") == "daily" and i.get("level") == "error"
                            for i in issues))
        self.assertNotIn("PRIVATE_TOKEN", json.dumps(issues))
        self.assertNotIn("do-not-display", json.dumps(issues))

    def test_backfill_failure_is_warning_and_running_is_not_stale_before_limit(self):
        now = at("2026-12-13", 15)
        failed = self.issues(state(backfill=job(at("2026-12-13", 14), 2,
                                               error="private")), now)
        self.assertTrue(any(i.get("job") == "backfill" and i.get("level") == "warning"
                            for i in failed))
        running = self.issues(state(backfill=job(at("2026-12-13", 14, 30), None,
                                                "running")), now)
        self.assertFalse(any(i.get("job") == "backfill" and "stale" in str(i.get("kind", ""))
                             for i in running))

    def test_running_over_35_minutes_is_stuck_not_process_death(self):
        now = at("2026-12-13", 15)
        fresh = self.issues(state(snapshot=job(now - timedelta(minutes=35), None,
                                               "running")), now)
        stuck = self.issues(state(snapshot=job(now - timedelta(minutes=35, seconds=1), None,
                                               "running")), now)
        self.assertFalse(any(i.get("job") == "snapshot" for i in fresh))
        self.assertTrue(any(i.get("job") == "snapshot" for i in stuck))
        self.assertNotIn("process died", json.dumps(stuck).lower())

    def test_snapshot_two_hour_boundary_and_startup_grace(self):
        now = at("2026-12-13", 15)
        boundary = self.issues(state(snapshot=job(now - timedelta(hours=2))), now)
        stale = self.issues(state(snapshot=job(now - timedelta(hours=2, seconds=1))), now)
        self.assertFalse(any(i.get("job") == "snapshot" for i in boundary))
        self.assertTrue(any(i.get("job") == "snapshot" for i in stale))
        startup = self.issues(state(), now, enabled=now - timedelta(minutes=1))
        self.assertFalse(startup)

    def test_daily_is_not_late_before_11_and_is_late_after_11_taipei(self):
        yesterday = at("2026-12-12", 9)
        before = at("2026-12-13", 10, 59)
        after = at("2026-12-13", 11, 1)
        value = state(daily=job(yesterday, 0, last_success_day="2026-12-12"))
        self.assertFalse(any(i.get("job") == "daily" for i in self.issues(value, before)))
        self.assertTrue(any(i.get("job") == "daily" for i in self.issues(value, after)))

    def test_completed_daily_report_for_today_is_fresh(self):
        now = at("2026-12-13", 15)
        value = state(daily=job(at("2026-12-13", 9), 0,
                                last_success_day="2026-12-13"))
        self.assertFalse(any(i.get("job") == "daily" for i in self.issues(value, now)))

    def test_corrupt_duplicate_keys_and_future_timestamps_are_invalid(self):
        now = at("2026-12-13", 15)
        for value in (None,
                      {"snapshot": job(now + timedelta(minutes=1))},
                      json.loads('{"snapshot":{},"snapshot":{}}')):
            issues = self.issues(value, now)
            self.assertTrue(issues)
            self.assertTrue(any(i.get("kind") == "state_invalid" or
                                i.get("job") is None for i in issues))

    def test_unknown_fields_and_private_error_are_never_exposed(self):
        now = at("2026-12-13", 15)
        value = state(snapshot={**job(now, 3, error="SECRET private stack"),
                                "unexpected": "PRIVATE_CORPUS"})
        encoded = json.dumps(self.issues(value, now))
        self.assertNotIn("SECRET", encoded)
        self.assertNotIn("PRIVATE_CORPUS", encoded)


class PersistenceAndTransportTests(unittest.TestCase):
    def _prepare(self, root, now):
        cache = root / "watch_cache" / "automation"
        cache.mkdir(parents=True)
        (cache / "state.json").write_text(json.dumps({
            "snapshot": job(now, 4, error="private failure detail")
        }), encoding="utf-8")
        (cache / "health_config.json").write_text(json.dumps({
            "native_enabled": False, "enabled_at": (now - timedelta(days=2)).isoformat()
        }), encoding="utf-8")

    def test_first_check_without_config_starts_unchecked_then_marks_missing_jobs_stale(self):
        first = at("2026-12-13", 9)
        later = first + timedelta(hours=2, minutes=1)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "watch_cache" / "automation"
            cache.mkdir(parents=True)
            (cache / "state.json").write_text("{}", encoding="utf-8")

            initial = health.run(root=root, now=first,
                                 sender=lambda payload: self.fail("default is disabled"))
            self.assertEqual(initial["status"], "unchecked")
            self.assertFalse(initial["native_enabled"])

            later_result = health.run(root=root, now=later,
                                      sender=lambda payload: self.fail("default is disabled"))
            by_job = {issue["job"]: issue["kind"] for issue in later_result["issues"]}
            self.assertEqual(later_result["status"], "attention")
            self.assertEqual(by_job.get("snapshot"), "snapshot_stale")
            self.assertEqual(by_job.get("daily"), "daily_stale")

    def test_repeated_fresh_snapshots_do_not_reset_missing_daily_baseline(self):
        first = at("2026-12-13", 9)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "watch_cache" / "automation"
            cache.mkdir(parents=True)
            state_path = cache / "state.json"
            state_path.write_text("{}", encoding="utf-8")
            initial = health.run(root=root, now=first)
            self.assertEqual(initial["status"], "unchecked")

            for offset in (45, 75, 105, 120):
                attempt = first + timedelta(minutes=offset)
                state_path.write_text(json.dumps({"snapshot": job(attempt, 0)}), encoding="utf-8")
                result = health.run(root=root, now=attempt + timedelta(minutes=1))

            daily = [issue for issue in result["issues"] if issue["job"] == "daily"]
            self.assertTrue(daily, "missing daily status must age from the original first check")
            self.assertEqual(daily[0]["kind"], "daily_stale")

    def test_disabled_configuration_does_not_call_sender(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            seen = []
            result = health.run(root=root, now=now,
                                sender=lambda payload: seen.append(payload) or
                                {"status": "accepted", "history_match": False})
            self.assertEqual(len(seen), 0)
            self.assertNotIn("private failure detail", json.dumps(seen))
            self.assertEqual(result.get("status"), "attention")
            self.assertFalse(result.get("native_enabled"))

    def test_enabled_configuration_uses_injected_sender_and_sanitizes(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            (root / "watch_cache" / "automation" / "state.json").write_text(json.dumps({
                "snapshot": job(now, 0),
                "daily": job(now, 4, error="private failure detail",
                             last_success_day="2026-12-12"),
            }), encoding="utf-8")
            (root / "watch_cache" / "automation" / "health_config.json").write_text(
                json.dumps({"native_enabled": True,
                            "enabled_at": (now - timedelta(days=2)).isoformat()}), encoding="utf-8")
            seen = []
            result = health.run(root=root, now=now,
                                sender=lambda payload: seen.append(payload) or
                                {"status": "accepted", "history_match": False})
            self.assertEqual(len(seen), 1)
            self.assertNotIn("private failure detail", json.dumps(seen))
            self.assertEqual(result.get("status"), "attention")
            self.assertTrue(result.get("native_enabled"))

    def test_three_job_failures_are_sent_as_one_sanitized_batch(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            (root / "watch_cache" / "automation" / "state.json").write_text(json.dumps({
                "snapshot": job(now, 1, error="PRIVATE_SNAPSHOT"),
                "daily": job(now, 2, error="PRIVATE_DAILY",
                             last_success_day="2026-12-12"),
                "backfill": job(now, 3, error="PRIVATE_BACKFILL"),
            }), encoding="utf-8")
            (root / "watch_cache" / "automation" / "health_config.json").write_text(
                json.dumps({"native_enabled": True,
                            "enabled_at": (now - timedelta(days=2)).isoformat()}), encoding="utf-8")
            sent = []
            result = health.run(root=root, now=now,
                                sender=lambda payload: sent.append(payload) or
                                {"status": "accepted", "history_match": False})
            self.assertEqual(len(sent), 1)
            self.assertEqual(len(result["issues"]), 3)
            for secret in ("PRIVATE_SNAPSHOT", "PRIVATE_DAILY", "PRIVATE_BACKFILL"):
                self.assertNotIn(secret, json.dumps(sent))

    def test_receipt_deduplicates_same_attempt_but_later_attempt_can_alert(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            (root / "watch_cache" / "automation" / "state.json").write_text(json.dumps({
                "snapshot": job(now, 0),
                "daily": job(now, 4, error="private failure detail",
                             last_success_day="2026-12-12"),
            }), encoding="utf-8")
            config = root / "watch_cache" / "automation" / "health_config.json"
            config.write_text(json.dumps({"native_enabled": True,
                                          "enabled_at": (now - timedelta(days=2)).isoformat(),
                                          "snapshot_stale_minutes": 1000}), encoding="utf-8")
            calls = []
            sender = lambda payload: calls.append(payload) or {"status": "accepted", "history_match": True}
            health.run(root=root, now=now, sender=sender)
            health.run(root=root, now=now + timedelta(hours=7), sender=sender)
            self.assertEqual(len(calls), 1)
            state_path = root / "watch_cache" / "automation" / "state.json"
            value = json.loads(state_path.read_text(encoding="utf-8"))
            value["daily"] = job(now + timedelta(hours=8), 5, error="private",
                                 last_success_day="2026-12-12")
            state_path.write_text(json.dumps(value), encoding="utf-8")
            health.run(root=root, now=now + timedelta(hours=8), sender=sender)
            self.assertEqual(len(calls), 2)

    def test_recovery_does_not_reset_six_hour_failure_cooldown(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            cache = root / "watch_cache" / "automation"
            state_path = cache / "state.json"
            state_path.write_text(json.dumps({
                "snapshot": job(now, 0),
                "daily": job(now, 4, error="synthetic", last_success_day="2026-12-12"),
            }), encoding="utf-8")
            (cache / "health_config.json").write_text(json.dumps({
                "native_enabled": True,
                "enabled_at": (now - timedelta(days=2)).isoformat(),
                "snapshot_stale_minutes": 1000,
            }), encoding="utf-8")
            sent = []
            sender = lambda payload: sent.append(payload) or {
                "status": "accepted", "history_match": False
            }
            health.run(root=root, now=now, sender=sender)
            self.assertEqual(len(sent), 1)

            recovered_at = now + timedelta(minutes=60)
            state_path.write_text(json.dumps({
                "snapshot": job(recovered_at, 0),
                "daily": job(recovered_at, 0, last_success_day="2026-12-13"),
            }), encoding="utf-8")
            health.run(root=root, now=recovered_at, sender=sender)
            self.assertEqual(len(sent), 2, "accepted recovery may notify immediately")

            failed_again_at = now + timedelta(minutes=120)
            state_path.write_text(json.dumps({
                "snapshot": job(failed_again_at, 0),
                "daily": job(failed_again_at, 5, error="synthetic again",
                             last_success_day="2026-12-13"),
            }), encoding="utf-8")
            health.run(root=root, now=failed_again_at, sender=sender)
            self.assertEqual(len(sent), 2, "recovery must preserve the original failure cooldown")

    def test_same_running_attempt_stuck_then_success_recovers_once(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            cache = root / "watch_cache" / "automation"
            state_path = cache / "state.json"
            state_path.write_text(json.dumps({
                "snapshot": job(now, None, "running"),
                "daily": job(now, 0, last_success_day="2026-12-13"),
            }), encoding="utf-8")
            (cache / "health_config.json").write_text(json.dumps({
                "native_enabled": True,
                "enabled_at": (now - timedelta(days=2)).isoformat(),
                "snapshot_stale_minutes": 1000,
            }), encoding="utf-8")
            sent = []
            sender = lambda payload: sent.append(payload) or {
                "status": "accepted", "history_match": False
            }
            stuck_at = now + timedelta(minutes=36)
            health.run(root=root, now=stuck_at, sender=sender)
            self.assertEqual(len(sent), 1)

            finished_at = now + timedelta(minutes=37)
            state_path.write_text(json.dumps({
                "snapshot": job(now, 0, "finished"),
                "daily": job(finished_at, 0, last_success_day="2026-12-13"),
            }), encoding="utf-8")
            health.run(root=root, now=finished_at, sender=sender)
            self.assertEqual(len(sent), 2)
            self.assertIn("正常結束", sent[-1]["message"])
            events = json.loads((cache / "health_receipts.json").read_text(encoding="utf-8"))["events"]
            self.assertEqual(sum(event["kind"] == "job_recovered" for event in events), 1)

    def test_same_running_attempt_stuck_then_finished_failure_is_not_resent(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            cache = root / "watch_cache" / "automation"
            state_path = cache / "state.json"
            state_path.write_text(json.dumps({
                "snapshot": job(now, None, "running"),
                "daily": job(now, 0, last_success_day="2026-12-13"),
            }), encoding="utf-8")
            (cache / "health_config.json").write_text(json.dumps({
                "native_enabled": True,
                "enabled_at": (now - timedelta(days=2)).isoformat(),
                "snapshot_stale_minutes": 1000,
            }), encoding="utf-8")
            sent = []
            sender = lambda payload: sent.append(payload) or {
                "status": "accepted", "history_match": False
            }
            stuck_at = now + timedelta(minutes=36)
            health.run(root=root, now=stuck_at, sender=sender)
            self.assertEqual(len(sent), 1)

            finished_at = now + timedelta(minutes=37)
            state_path.write_text(json.dumps({
                "snapshot": job(now, 9, "finished", error="synthetic failure"),
                "daily": job(finished_at, 0, last_success_day="2026-12-13"),
            }), encoding="utf-8")
            health.run(root=root, now=finished_at, sender=sender)
            self.assertEqual(len(sent), 1, "same attempted_at is the already-alerted attempt")

    def test_retry_is_bounded_and_recovery_is_single_event(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            (root / "watch_cache" / "automation" / "state.json").write_text(json.dumps({
                "daily": job(now, 4, error="private failure detail",
                             last_success_day="2026-12-12"),
            }), encoding="utf-8")
            (root / "watch_cache" / "automation" / "health_config.json").write_text(
                json.dumps({"native_enabled": True,
                            "enabled_at": (now - timedelta(days=2)).isoformat()}), encoding="utf-8")
            failed = lambda payload: {"status": "error", "history_match": False}
            health.run(root=root, now=now, sender=failed)
            health.run(root=root, now=now + timedelta(minutes=14), sender=failed)
            attempts = []
            health.run(root=root, now=now + timedelta(minutes=14),
                       sender=lambda payload: attempts.append(payload) or {"status": "error"})
            self.assertEqual(len(attempts), 0)
            health.run(root=root, now=now + timedelta(minutes=16),
                       sender=lambda payload: attempts.append(payload) or
                       {"status": "accepted", "history_match": False})
            self.assertEqual(len(attempts), 1)
            calls = []
            accepted = lambda payload: calls.append(payload) or {"status": "accepted", "history_match": False}
            state_path = root / "watch_cache" / "automation" / "state.json"
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
            state_data["daily"] = job(now + timedelta(minutes=20), 0,
                                      last_success_day="2026-12-13")
            state_path.write_text(json.dumps(state_data), encoding="utf-8")
            health.run(root=root, now=now + timedelta(minutes=21), sender=accepted)
            self.assertLessEqual(len(calls), 2)
            events = json.loads((root / "watch_cache" / "automation" /
                                 "health_receipts.json").read_text(encoding="utf-8"))["events"]
            self.assertEqual(sum(e["kind"] == "job_recovered" for e in events), 1)
            for payload in calls:
                self.assertNotIn("private failure detail", json.dumps(payload))

    def test_semantically_incomplete_accepted_receipt_fails_closed_without_rewrite(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            cache = root / "watch_cache" / "automation"
            (cache / "state.json").write_text(json.dumps({
                "snapshot": job(now, 0),
                "daily": job(now, 4, error="synthetic", last_success_day="2026-12-12"),
            }), encoding="utf-8")
            (cache / "health_config.json").write_text(json.dumps({
                "native_enabled": True,
                "enabled_at": (now - timedelta(days=2)).isoformat(),
                "snapshot_stale_minutes": 1000,
            }), encoding="utf-8")
            sent = []
            sender = lambda payload: sent.append(payload) or {
                "status": "accepted", "history_match": False
            }
            health.run(root=root, now=now, sender=sender)
            self.assertEqual(len(sent), 1)

            receipt_path = cache / "health_receipts.json"
            value = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertTrue(any(event["kind"] == "job_failure" and
                                event["delivery"] == "accepted" for event in value["events"]))
            value["tracks"] = {}
            receipt_path.write_text(json.dumps(value), encoding="utf-8")
            corrupted_bytes = receipt_path.read_bytes()

            result = health.run(root=root, now=now + timedelta(minutes=1), sender=sender)
            self.assertEqual(result["status"], "monitor_error")
            self.assertEqual(len(sent), 1)
            self.assertEqual(receipt_path.read_bytes(), corrupted_bytes)

    def test_fabricated_pending_recovery_without_accepted_failure_is_rejected(self):
        now = at("2026-12-13", 15)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._prepare(root, now)
            cache = root / "watch_cache" / "automation"
            (cache / "state.json").write_text(json.dumps({
                "snapshot": job(now, 0),
                "daily": job(now, 0, last_success_day="2026-12-13"),
            }), encoding="utf-8")
            (cache / "health_config.json").write_text(json.dumps({
                "native_enabled": True,
                "enabled_at": (now - timedelta(days=2)).isoformat(),
                "snapshot_stale_minutes": 1000,
            }), encoding="utf-8")
            receipt = health._empty()
            recovery = health._issue("job_recovered", "snapshot", now)
            receipt["tracks"] = {
                "snapshot:job_recovered": {
                    "issue": recovery, "pending": True,
                    "accepted_at": None, "claimed_at": None,
                }
            }
            receipt_path = cache / "health_receipts.json"
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
            fabricated_bytes = receipt_path.read_bytes()
            sent = []

            result = health.run(root=root, now=now, sender=lambda payload: sent.append(payload) or {
                "status": "accepted", "history_match": False
            })
            self.assertEqual(result["status"], "monitor_error")
            self.assertFalse(sent)
            self.assertEqual(receipt_path.read_bytes(), fabricated_bytes)

    def test_corrupt_config_or_receipts_fail_closed_and_preserve_bytes(self):
        now = at("2026-12-13", 15)
        for filename in ("health_config.json", "health_receipts.json"):
            with self.subTest(filename=filename), TemporaryDirectory() as tmp:
                root = Path(tmp)
                self._prepare(root, now)
                path = root / "watch_cache" / "automation" / filename
                raw = '{"broken":'
                path.write_text(raw, encoding="utf-8")
                sent = []
                result = health.run(root=root, now=now,
                                    sender=lambda payload: sent.append(payload) or {"status": "accepted"})
                self.assertEqual(path.read_text(encoding="utf-8"), raw)
                self.assertFalse(sent)
                self.assertIn(result.get("status"), {"monitor_error", "state_invalid"})

if __name__ == "__main__":
    unittest.main()

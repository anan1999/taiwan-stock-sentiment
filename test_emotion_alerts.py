"""Synthetic acceptance tests for the local, fail-closed emotion alert runner."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import emotion_alerts as alerts


DAY = "2026-12-10"
NOW = datetime.fromisoformat("2026-12-10T10:00:00+08:00")


def base_config(**changes):
    value = {
        "schema_version": 1,
        "native_enabled": True,
        "scopes": ["market", "2330"],
        "thresholds": {"change": 15, "buzz": 2, "gap": 20,
                        "minArticles": 5, "cooldownHours": 24},
    }
    value.update(changes)
    return value


def day_status(day=DAY, *, ok=True, time=None, steps=None):
    return {"time": (time or f"{day}T09:30:00+08:00"), "ok": ok,
            "steps": steps or [{"stage": "crawl", "exit_code": 0},
                                {"stage": "dashboard", "exit_code": 0}], "warnings": []}


def dashboard(days, *, market=None, names=None, rows=None):
    if rows is None:
        rows = [synthetic_row(d) for d in days]
    return {"market": market or {}, "names": names or {"2330": "Synthetic issuer"},
            "rows": rows, "options": {}}


def synthetic_row(day, *, code="2330", article=(10, 0, 0, 0), comment=(5, 0, 0, 0)):
    return [day, "synthetic title", [code], list(article), list(comment), 5, 0, 0,
            "Stock", [5, 0, 0, 0], None, {}, {}, [0, 0, 0]]


def put_snapshot(root: Path, days, *, status=None, data=None):
    cache = root / "watch_cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "daily_status.json").write_text(
        json.dumps(status or day_status(), ensure_ascii=False), encoding="utf-8")
    payload = json.dumps(data or dashboard(days), ensure_ascii=False)
    (root / "dashboard.html").write_text(
        '<script id="data" type="application/json">' + payload + '</script>', encoding="utf-8")


class EmotionAlertTests(unittest.TestCase):
    def test_three_js_alerts_and_exact_thresholds(self):
        cfg = alerts.settings(base_config())
        history = [{"c": 0.0, "articles": 10, "ct": [1, 1, 1, 1], "at": [1, 1, 1, 1]}
                   for _ in range(5)]
        current = {"c": -15.0, "a": 20.0, "articles": 20,
                   "ct": [5, 0, 0, 0], "at": [0, 5, 0, 0]}
        got = alerts.observation_alerts(current, history, cfg)
        self.assertEqual([item["id"] for item in got], ["change", "buzz", "gap"])
        self.assertEqual(got[0]["value"], -15.0)
        self.assertEqual(got[1]["value"], 2.0)
        self.assertEqual(got[2]["value"], -35.0)

    def test_history_and_article_gates_prevent_dilution(self):
        cfg = alerts.settings(base_config())
        prior = [{"c": 0, "articles": 10, "ct": [5], "at": [5]}] * 4
        current = {"c": -50, "a": 50, "articles": 30, "ct": [5], "at": [5]}
        self.assertEqual(alerts.observation_alerts(current, prior, cfg), [])
        enough_history = prior + [{"c": 0, "articles": 10, "ct": [5], "at": [5]}]
        current["articles"] = 4
        self.assertEqual(alerts.observation_alerts(current, enough_history, cfg), [])

    def test_scope_validation_and_bad_config_fail_closed(self):
        cfg = alerts.settings(base_config())
        self.assertEqual(cfg["scopes"], ["market", "2330"])
        for malformed in ("{\"schema_version\":1,\"schema_version\":1}",
                          "{\"thresholds\":{\"change\":NaN}}"):
            with self.assertRaises((ValueError, TypeError)):
                alerts.settings(malformed)
        with self.assertRaises((ValueError, TypeError)):
            alerts.settings(base_config(thresholds={"change": True}))
        with self.assertRaises((ValueError, TypeError)):
            alerts.settings(base_config(scopes=["market", "ABC1"]))

    def test_fresh_morning_cutoff_and_exact_day_rollover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = [(datetime.fromisoformat(DAY) - timedelta(days=i)).date().isoformat()
                    for i in range(5, -1, -1)]
            rows = [synthetic_row(day) for day in days[:-1]]
            rows.extend(synthetic_row(DAY) for _ in range(5))
            put_snapshot(root, days, data=dashboard(days, rows=rows))
            config_path = root / "watch_cache" / "automation" / "emotion_config.json"
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(json.dumps(base_config(scopes=["2330"])), encoding="utf-8")
            view = alerts.preview(root, NOW)
            self.assertEqual(view["report_day"], DAY)
            self.assertEqual(view["status"], "ok")
            before_cutoff = alerts.preview(root, NOW.replace(hour=8, minute=59))
            self.assertIn(before_cutoff["status"], {"unchecked", "stale_data", "monitor_error"})
            next_day = alerts.preview(root, NOW + timedelta(days=1))
            self.assertEqual(next_day["status"], "stale_data")

    def test_stale_failed_future_and_malformed_daily_status_do_not_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
            for st in (day_status(ok=False),
                       day_status(time="2026-12-10T09:00:00"),
                       day_status(time="2026-12-11T09:00:00+08:00"),
                       {"time": "not-a-date", "ok": True, "steps": []}):
                put_snapshot(root, days, status=st)
                result = alerts.preview(root, NOW)
                self.assertEqual(result["events"], [])
                self.assertIn(result["status"], {"stale_data", "monitor_error", "unchecked"})

    def test_daily_status_rejects_boolean_exit_code_and_bad_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
            invalid_statuses = [
                day_status(steps=[{"stage": "crawl", "exit_code": True},
                                  {"stage": "dashboard", "exit_code": 0}]),
                day_status(steps=[{"stage": "crawl", "exit_code": 0}]),
            ]
            for status in invalid_statuses:
                put_snapshot(root, days, status=status)
                result = alerts.preview(root, NOW)
                self.assertEqual(result["events"], [])
                self.assertIn(result["status"], {"stale_data", "monitor_error", "unchecked"})
            cache = root / "watch_cache"
            (cache / "daily_status.json").write_text('{"ok":true,', encoding="utf-8")
            result = alerts.preview(root, NOW)
            self.assertEqual(result["events"], [])
            self.assertIn(result["status"], {"stale_data", "monitor_error", "unchecked"})

    def test_invalid_code_and_secret_path_never_escape_view(self):
        with tempfile.TemporaryDirectory(prefix="emotion-private-") as tmp:
            root = Path(tmp)
            put_snapshot(root, ["2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY],
                         data=dashboard([], names={"ABC1": "Private Name"}))
            result = alerts.preview(root, NOW)
            rendered = json.dumps(result, ensure_ascii=False)
            self.assertNotIn("emotion-private-", rendered)
            self.assertNotIn("Private Name", rendered)
            self.assertNotIn("ABC1", rendered)

    def test_configure_rejects_duplicate_keys_without_overwriting_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "watch_cache" / "automation"
            cache.mkdir(parents=True)
            saved = json.dumps(base_config(), separators=(",", ":")).encode()
            target = cache / "emotion_config.json"
            target.write_bytes(saved)
            proposal = root / "proposal.json"
            proposal.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
            with self.assertRaises((ValueError, TypeError)):
                alerts.configure(proposal, root, NOW)
            self.assertEqual(target.read_bytes(), saved)

    def test_corrupt_receipt_fails_closed_without_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "watch_cache" / "automation"
            cache.mkdir(parents=True)
            path = cache / "emotion_receipts.json"
            corrupt = b'{"schema_version":1,"schema_version":1}'
            path.write_bytes(corrupt)
            result = alerts.load(root, NOW)
            self.assertEqual(result["status"], "monitor_error")
            self.assertEqual(path.read_bytes(), corrupt)

    def test_failed_delivery_retries_after_15_minutes_and_stale_run_clears_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
            rows = [synthetic_row(day) for day in days[:-1]]
            rows.extend(synthetic_row(DAY, comment=(0, 5, 0, 0)) for _ in range(10))
            put_snapshot(root, days, data=dashboard(days, rows=rows))
            config = root / "watch_cache" / "automation" / "emotion_config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps(base_config(scopes=["2330"])), encoding="utf-8")
            calls = []
            def sender(payload):
                calls.append(payload)
                return {"status": "error", "history_match": False}
            alerts.run(root, NOW, sender)
            alerts.run(root, NOW + timedelta(minutes=14), sender)
            self.assertEqual(len(calls), 1)
            stale_status = day_status(time="2026-12-09T09:30:00+08:00")
            put_snapshot(root, days, status=stale_status, data=dashboard(days, rows=rows))
            alerts.run(root, NOW + timedelta(minutes=16), sender)
            self.assertEqual(len(calls), 1)
            quiet_rows = [synthetic_row(day) for day in days]
            put_snapshot(root, days, data=dashboard(days, rows=quiet_rows))
            alerts.run(root, NOW + timedelta(minutes=17), sender)
            self.assertEqual(len(calls), 1)
            put_snapshot(root, days, data=dashboard(days, rows=rows))
            alerts.run(root, NOW + timedelta(minutes=18), sender)
            self.assertEqual(len(calls), 2)

    def test_success_claim_blocks_same_day_and_releases_at_24_hour_rollover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
            rows = [synthetic_row(day) for day in days[:-1]]
            rows.extend(synthetic_row(DAY, comment=(0, 5, 0, 0)) for _ in range(10))
            put_snapshot(root, days, data=dashboard(days, rows=rows))
            config = root / "watch_cache" / "automation" / "emotion_config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps(base_config(scopes=["2330"])), encoding="utf-8")
            calls = []
            def sender(payload):
                calls.append(payload)
                return {"status": "accepted", "history_match": True}
            alerts.run(root, NOW, sender)
            proposal = root / "scope.json"
            proposal.write_text(json.dumps(base_config(scopes=["market"])), encoding="utf-8")
            alerts.configure(proposal, root, NOW + timedelta(minutes=5))
            proposal.write_text(json.dumps(base_config(scopes=["2330"])), encoding="utf-8")
            alerts.configure(proposal, root, NOW + timedelta(minutes=6))
            alerts.run(root, NOW + timedelta(hours=1), sender)
            self.assertEqual(len(calls), 1)

            next_day = "2026-12-11"
            next_days = days + [next_day]
            next_rows = rows + [synthetic_row(next_day, comment=(0, 5, 0, 0)) for _ in range(10)]
            put_snapshot(root, next_days, status=day_status(next_day),
                         data=dashboard(next_days, rows=next_rows))
            alerts.run(root, NOW + timedelta(days=1), sender)
            self.assertEqual(len(calls), 2)

    def test_derived_emotion_overflow_fails_closed_and_preserves_old_receipt(self):
        for bad_day in ("2026-12-05", DAY):
            with self.subTest(bad_day=bad_day), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
                rows = [synthetic_row(day) for day in days[:-1]]
                rows.extend(synthetic_row(DAY) for _ in range(5))
                put_snapshot(root, days, data=dashboard(days, rows=rows))
                config = root / "watch_cache" / "automation" / "emotion_config.json"
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(json.dumps(base_config(scopes=["2330"])), encoding="utf-8")
                alerts.run(root, NOW)
                receipt = root / "watch_cache" / "automation" / "emotion_receipts.json"
                old_receipt = receipt.read_bytes()
                changed = list(rows)
                index = next(i for i, row in enumerate(changed) if row[0] == bad_day)
                changed[index] = list(changed[index])
                changed[index][3] = [1e308, 0, 0, 0]
                put_snapshot(root, days, data=dashboard(days, rows=changed))
                sent = []
                result = alerts.run(root, NOW, lambda payload: sent.append(payload) or {"status": "accepted", "history_match": True})
                self.assertEqual(result["status"], "monitor_error")
                self.assertEqual(sent, [])
                self.assertEqual(receipt.read_bytes(), old_receipt)

    def test_receipt_rejects_semantically_impossible_change_and_buzz(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
            rows = [synthetic_row(day) for day in days[:-1]]
            rows.extend(synthetic_row(DAY, comment=(0, 5, 0, 0)) for _ in range(10))
            put_snapshot(root, days, data=dashboard(days, rows=rows))
            config = root / "watch_cache" / "automation" / "emotion_config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps(base_config(native_enabled=False, scopes=["2330"])), encoding="utf-8")
            alerts.run(root, NOW)
            receipt_path = root / "watch_cache" / "automation" / "emotion_receipts.json"
            original = json.loads(receipt_path.read_text(encoding="utf-8"))
            current = next(x for x in original["scopes"] if x["scope"] == "2330")
            change = next(x for x in current["alerts"] if x["id"] == "change")
            change["value"] = 200
            receipt_path.write_text(json.dumps(original), encoding="utf-8")
            self.assertEqual(alerts.load(root, NOW)["status"], "monitor_error")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
            rows = []
            for day, count in zip(days[:-1], [4, 5, 5, 5, 5]):
                rows.extend(synthetic_row(day) for _ in range(count))
            rows.extend(synthetic_row(DAY) for _ in range(10))
            put_snapshot(root, days, data=dashboard(days, rows=rows))
            config = root / "watch_cache" / "automation" / "emotion_config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            thresholds = {"change": 15, "buzz": 1.5, "gap": 20, "minArticles": 5, "cooldownHours": 24}
            config.write_text(json.dumps(base_config(native_enabled=False, scopes=["2330"], thresholds=thresholds)), encoding="utf-8")
            alerts.run(root, NOW)
            receipt_path = root / "watch_cache" / "automation" / "emotion_receipts.json"
            original = json.loads(receipt_path.read_text(encoding="utf-8"))
            scope = next(x for x in original["scopes"] if x["scope"] == "2330")
            buzz = next(x for x in scope["alerts"] if x["id"] == "buzz")
            # The actual writer ratio is 10/(24/5); 1.9 passes the configured
            # threshold but implies a historical mean above current-5.
            buzz["value"] = 1.9
            receipt_path.write_text(json.dumps(original), encoding="utf-8")
            self.assertEqual(alerts.load(root, NOW)["status"], "monitor_error")

    def test_failed_delivery_before_cutoff_stays_throttled_across_0900_rollover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = datetime.fromisoformat("2026-12-10T08:59:00+08:00")
            current_day = "2026-12-09"
            past_days = ["2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08"]
            days = past_days + [current_day]
            rows = [synthetic_row(day) for day in past_days]
            rows.extend(synthetic_row(current_day, comment=(0, 5, 0, 0)) for _ in range(10))
            put_snapshot(root, days, status=day_status(current_day), data=dashboard(days, rows=rows))
            config = root / "watch_cache" / "automation" / "emotion_config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps(base_config(scopes=["2330"])), encoding="utf-8")
            calls = []
            def sender(payload):
                calls.append(payload)
                return {"status": "error", "history_match": False}
            alerts.run(root, before, sender)
            self.assertEqual(len(calls), 1)

            new_day = "2026-12-10"
            new_days = days + [new_day]
            new_rows = rows + [synthetic_row(new_day, comment=(0, 5, 0, 0)) for _ in range(10)]
            status = day_status(new_day, time="2026-12-10T09:00:00+08:00")
            put_snapshot(root, new_days, status=status, data=dashboard(new_days, rows=new_rows))
            alerts.run(root, datetime.fromisoformat("2026-12-10T09:00:00+08:00"), sender)
            alerts.run(root, datetime.fromisoformat("2026-12-10T09:13:59+08:00"), sender)
            self.assertEqual(len(calls), 1)
            alerts.run(root, datetime.fromisoformat("2026-12-10T09:14:00+08:00"), sender)
            self.assertEqual(len(calls), 2)

    def test_three_watchlist_swaps_preserve_capacity_for_fresh_code_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codes = [str(number) for number in range(1000, 1080)]
            prior_days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09"]
            days = prior_days + [DAY]
            rows = []
            for code in codes:
                for day in prior_days:
                    rows.append(synthetic_row(day, code=code))
                rows.extend(synthetic_row(DAY, code=code, comment=(0, 5, 0, 0)) for _ in range(10))
            data = dashboard(days, names={code: "Synthetic issuer" for code in codes}, rows=rows)
            put_snapshot(root, days, data=data)
            config = root / "watch_cache" / "automation" / "emotion_config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            calls = []
            def sender(payload):
                calls.append(payload)
                return {"status": "accepted", "history_match": True}

            for offset in range(0, len(codes), 20):
                selected = codes[offset:offset + 20]
                config.write_text(json.dumps(base_config(scopes=selected)), encoding="utf-8")
                result = alerts.run(root, NOW, sender)
                self.assertEqual(result["status"], "attention")
                last_code_view = next(x for x in result["scopes"] if x["scope"] == selected[-1])
                self.assertEqual({x["id"] for x in last_code_view["alerts"]}, {"change", "buzz", "gap"})
            receipt = json.loads((root / "watch_cache" / "automation" / "emotion_receipts.json").read_text(encoding="utf-8"))
            self.assertEqual(len(receipt["tracks"]), 240)
            self.assertEqual(len(calls), 4)

    def test_concurrent_run_claims_once_and_sender_gets_only_synthetic_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", DAY]
            rows = []
            for day in days[:-1]:
                rows.extend(synthetic_row(day) for _ in range(5))
            rows.extend(synthetic_row(DAY, comment=(0, 5, 0, 0)) for _ in range(10))
            data = dashboard(days, rows=rows)
            put_snapshot(root, days, data=data)
            config = root / "watch_cache" / "automation" / "emotion_config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps(base_config()), encoding="utf-8")
            calls = []
            barrier = threading.Barrier(2)
            lock = threading.Lock()

            def sender(payload):
                with lock:
                    calls.append(payload)
                return {"status": "accepted", "history_match": True}

            output = []
            def invoke():
                barrier.wait(timeout=3)
                output.append(alerts.run(root, NOW, sender=sender))
            threads = [threading.Thread(target=invoke) for _ in range(2)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(timeout=5)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(len(calls), 1)
            self.assertTrue(all(set(call) <= {"tag", "message"} for call in calls))
            self.assertTrue(all("Private Name" not in json.dumps(x) for x in output))


if __name__ == "__main__":
    unittest.main()

"""Offline checks for the TWSE total-return index and its bounded local cache."""

from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from total_return import load, parse_month, update


INDEX_NAME = "發行量加權股價報酬指數"
MONTH = "202502"
DAY = "2025-02-06"
LEVEL = 47501.26
SENSITIVE_TEXT = "synthetic private text for projection test"


def payload(month=MONTH, levels=None):
    if levels is None:
        levels = {DAY: LEVEL}
    year, number = int(month[:4]), int(month[4:])
    return {
        "stat": "OK",
        "date": month + "01",
        "title": f"{year - 1911}年{number:02d}月 {INDEX_NAME}",
        "fields": ["日　期", INDEX_NAME],
        "data": [[f"{year - 1911}/{day[5:7]}/{day[8:]}", f"{level:,.2f}"]
                 for day, level in levels.items()],
        "total": len(levels),
        "unrecognized": SENSITIVE_TEXT,
    }


def raw_month(root, month, *days):
    path = root / "watch_cache" / (month + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({day: [100.0, 47, 12345] for day in days}), encoding="utf-8")


def month_path(root, month):
    return root / "watch_cache" / "total_return" / (month + ".json")


class ParseMonthTests(TestCase):
    def test_extracts_index_level_only(self):
        source = payload(levels={"2025-02-07": 48200.25, DAY: LEVEL})
        self.assertEqual(parse_month(source, MONTH), {DAY: LEVEL, "2025-02-07": 48200.25})

    def test_rejects_malformed_response_identity_and_shape(self):
        cases = (
            ("stat", "error"),
            ("date", "20250206"),
            ("date", "20250301"),
            ("title", "114年02月 發行量加權股價指數"),
            ("title", f"114年03月 {INDEX_NAME}"),
            ("fields", ["日　期", "發行量加權股價指數"]),
            ("fields", ["日　期", INDEX_NAME, "成交金額"]),
            ("total", 2),
            ("data", []),
            ("data", [["114/02/06"]]),
            ("data", [["114/02/06", "47,501.26", "unexpected"]]),
        )
        for key, value in cases:
            with self.subTest(key=key, value=value):
                source = payload()
                source[key] = value
                with self.assertRaises(ValueError):
                    parse_month(source, MONTH)

    def test_rejects_empty_month_even_when_the_count_matches(self):
        with self.assertRaises(ValueError):
            parse_month(payload(levels={}), MONTH)

    def test_rejects_other_month_invalid_dates_and_duplicates(self):
        for invalid in ("113/02/06", "114/01/06", "114/02/29", "114/02/06"):
            with self.subTest(date=invalid):
                source = payload(levels={DAY: LEVEL, "2025-02-07": 48200.25})
                source["data"][1][0] = invalid
                with self.assertRaises(ValueError):
                    parse_month(source, MONTH)

    def test_any_invalid_level_invalidates_the_month(self):
        for invalid in ("--", "0.00", "-1.00", "nan", "inf", "4,75,01.26", True):
            with self.subTest(level=invalid):
                source = payload(levels={DAY: LEVEL, "2025-02-07": 48200.25})
                source["data"][1][1] = invalid
                with self.assertRaises(ValueError):
                    parse_month(source, MONTH)


class TotalReturnCacheTests(TestCase):
    def test_cutoff_and_projection(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            raw_month(root, MONTH, DAY, "2025-02-07", "2025-02-10")
            fetch = Mock(return_value=payload(levels={
                DAY: LEVEL, "2025-02-07": 48200.25, "2025-02-10": 48400.25,
            }))
            early = datetime(2025, 2, 7, 15, 59)
            closed = datetime(2025, 2, 7, 16, 0)
            before_close = update(root, now=early, get=fetch, sleep=Mock())
            fetch.assert_called_once_with(MONTH)
            self.assertEqual(before_close["schema_version"], 1)
            self.assertEqual(before_close["series"], {DAY: LEVEL})
            self.assertEqual(before_close["coverage"]["market_days"], 1)
            self.assertEqual(before_close["coverage"]["matched_days"], 1)
            self.assertNotIn(SENSITIVE_TEXT, month_path(root, MONTH).read_text(encoding="utf-8"))
            self.assertNotIn(SENSITIVE_TEXT, json.dumps(before_close))
            self.assertEqual(load(root, now=early)["series"], {DAY: LEVEL})

            # Today's raw close needs a fresh fetch despite the earlier attempt.
            fetch.reset_mock()
            after_close = update(root, now=closed, get=fetch, sleep=Mock())
            fetch.assert_called_once_with(MONTH)
            expected = {DAY: LEVEL, "2025-02-07": 48200.25}
            self.assertEqual(after_close["series"], expected)
            self.assertEqual(after_close["coverage"]["matched_days"], 2)
            self.assertEqual(load(root, now=closed)["series"], expected)

    def test_budget_prior_and_open_month_refresh_and_closed_cache_reuse(self):
        dates = {
            "202501": "2025-01-16",
            MONTH: DAY,
            "202503": "2025-03-06",
            "202504": "2025-04-07",
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for month, day in dates.items():
                raw_month(root, month, day)
            fetch = Mock(side_effect=lambda month: payload(month, {dates[month]: 48000.25}))
            pause = Mock()
            now = datetime(2025, 4, 7, 17)
            first = update(root, max_months=2, now=now, get=fetch, sleep=pause)
            requested = [call.args[0] for call in fetch.call_args_list]
            self.assertCountEqual(requested, ["202503", "202504"])
            self.assertEqual(first["coverage"]["pending_months"], 2)
            self.assertEqual(first["source"]["status"], "partial")
            pause.assert_called_once()

            fetch.reset_mock()
            second = update(root, max_months=2, now=now, get=fetch, sleep=pause)
            requested = [call.args[0] for call in fetch.call_args_list]
            self.assertCountEqual(requested, ["202501", MONTH])
            self.assertEqual(second["coverage"]["matched_days"], 4)
            self.assertEqual(second["coverage"]["pending_months"], 0)

            fetch.reset_mock()
            update(root, now=datetime(2025, 4, 7, 18), get=fetch, sleep=pause)
            fetch.assert_not_called()
            update(root, now=datetime(2025, 4, 8, 17), get=fetch, sleep=pause)
            requested = [call.args[0] for call in fetch.call_args_list]
            self.assertCountEqual(requested, ["202503", "202504"])

    def test_bad_refresh_preserves_verified_month(self):
        invalid = payload(levels={DAY: LEVEL + 1, "2025-02-07": 48100.0})
        invalid["data"][1][1] = "--"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            raw_month(root, MONTH, DAY, "2025-02-07")
            pause = Mock()
            update(
                root, now=datetime(2025, 2, 6, 17), get=Mock(return_value=payload()),
                sleep=pause,
            )
            path = month_path(root, MONTH)
            original = path.read_bytes()
            for day, fetch in (
                (7, Mock(return_value=invalid)),
                (8, Mock(side_effect=requests.Timeout(SENSITIVE_TEXT))),
            ):
                with self.subTest(day=day):
                    result = update(root, now=datetime(2025, 2, day, 17), get=fetch, sleep=pause)
                    fetch.assert_called_once_with(MONTH)
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual(result["series"], {DAY: LEVEL})
                    self.assertEqual(result["coverage"]["failed_months"], 1)
                    self.assertEqual(result["coverage"]["missing_days"], 1)
                    self.assertEqual(result["source"]["status"], "error")
                    self.assertNotIn(SENSITIVE_TEXT, json.dumps(result))

    def test_default_transport_checks_http_status_and_never_caches_error_bodies(self):
        body = json.dumps(payload(), ensure_ascii=False).encode("utf-8")
        now = datetime(2025, 2, 6, 17)
        for status_code, response_body in ((200, body), (302, body), (429, body), (200, b"<html>")):
            with (
                self.subTest(status_code=status_code, is_index=response_body == body),
                TemporaryDirectory() as directory,
                patch("total_return.requests.get") as request,
            ):
                root = Path(directory)
                raw_month(root, MONTH, DAY)
                request.return_value.status_code = status_code
                request.return_value.content = response_body
                result = update(root, now=now, sleep=Mock())
                request.assert_called_once_with(
                    "https://www.twse.com.tw/rwd/zh/TAIEX/MFI94U",
                    params={"date": f"{MONTH}01", "response": "json"},
                    timeout=(5, 15),
                    allow_redirects=False,
                )
                if status_code == 200 and response_body == body:
                    self.assertEqual(result["series"], {DAY: LEVEL})
                    self.assertTrue(month_path(root, MONTH).exists())
                else:
                    self.assertEqual(result["source"]["status"], "error")
                    self.assertEqual(result["series"], {})
                    self.assertFalse(month_path(root, MONTH).exists())

    def test_valid_response_cannot_drop_a_previously_observed_day(self):
        later_day = "2025-02-07"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            raw_month(root, MONTH, DAY, later_day)
            first_fetch = Mock(return_value=payload())
            update(root, now=datetime(2025, 2, 6, 17), get=first_fetch, sleep=Mock())
            path = month_path(root, MONTH)
            original = path.read_bytes()
            second_fetch = Mock(return_value=payload(levels={later_day: 48000.25}))
            result = update(root, now=datetime(2025, 2, 7, 17), get=second_fetch, sleep=Mock())
            self.assertEqual(result["source"]["status"], "error")
            self.assertEqual(result["series"], {DAY: LEVEL})
            self.assertEqual(path.read_bytes(), original)

    def test_no_raw_calendar_means_no_fetch(self):
        with TemporaryDirectory() as directory:
            fetch = Mock()
            result = update(Path(directory), now=datetime(2025, 4, 7, 17), get=fetch, sleep=Mock())
            fetch.assert_not_called()
            self.assertEqual(result["series"], {})
            self.assertEqual(result["source"]["status"], "empty")
            self.assertEqual(result["coverage"]["market_days"], 0)

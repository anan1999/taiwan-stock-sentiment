import json
import re
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bs4 import BeautifulSoup
from requests import Response, Timeout

import history_backfill as backfill
from daily_common import TAIPEI


BOARD = "https://www.ptt.cc/bbs/Stock/"
DAY = date(2025, 1, 1)
NEXT_DAY = DAY + timedelta(days=1)
END = datetime(2025, 1, 1, 9, tzinfo=TAIPEI)
START = END - timedelta(days=1)
FIRST_PAGE = 137
LATEST_PAGE = 256


def article_name(stamp):
    return f"M.{int(stamp.timestamp())}.A.123.html"


def article_page(stamp, pushes=""):
    weekdays = "Mon Tue Wed Thu Fri Sat Sun".split()
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    posted = f"{weekdays[stamp.weekday()]} {months[stamp.month - 1]} {stamp:%d %H:%M:%S %Y}"
    fields = "".join(
        f'<span class="article-meta-value">{field}</span>'
        for field in ("", "Stock", "合成標題", posted)
    )
    return f'<div id="main-content">{fields}合成內容{pushes}</div>'


class SyntheticBoard:
    def __init__(self):
        self.calls = []
        self.extras = {}
        self.articles = {}
        self.redirect = None
        self.latest = LATEST_PAGE
        for page in range(1, LATEST_PAGE + 1):
            self.add_article(page, START + timedelta(hours=6 * (page - FIRST_PAGE)))

    def add_article(self, page, stamp, posted=None):
        name = article_name(stamp)
        self.extras.setdefault(page, []).append((stamp, f"/bbs/Stock/{name}"))
        self.articles[name] = article_page(posted or stamp)
        return name

    @property
    def index_calls(self):
        return [url for url in self.calls if re.fullmatch(re.escape(BOARD) + r"index\d*\.html", url)]

    def get(self, url):
        self.calls.append(url)
        if not url.startswith(BOARD):
            raise AssertionError("unexpected URL outside the fixture board")
        name = url.removeprefix(BOARD)
        match = re.fullmatch(r"index(\d*)\.html", name)
        if match:
            page = int(match[1]) if match[1] else self.latest
            if not 1 <= page <= self.latest:
                raise AssertionError("unexpected page outside the fixture bounds")
            entries = "".join(
                f'<div class="r-ent"><div class="title"><a href="{href}">合成</a></div></div>'
                for _, href in sorted(self.extras[page])
            )
            previous = f"/bbs/Stock/index{page - 1}.html"
            if not match[1] and self.redirect is not None:
                previous = self.redirect
            markup = (
                f'<div class="r-list-container">{entries}</div>'
                f'<a class="btn wide" href="{previous}">‹ 上頁</a>'
            )
        else:
            markup = self.articles[name]
            if isinstance(markup, Exception):
                raise markup
            if markup is None:
                return None
        return BeautifulSoup(markup, "html.parser")


class HistoryBackfillTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        clock = patch.object(backfill, "report_day", return_value=NEXT_DAY)
        clock.start()
        self.addCleanup(clock.stop)
        self.manifest = self.root / "watch_cache" / "backfill_manifest.json"

    def path(self, day=DAY):
        return self.root / "data" / f"{day:%Y%m%d}.json"

    def saved_day(self, day=DAY):
        return json.loads(self.manifest.read_text(encoding="utf-8"))["days"][day.isoformat()]

    def execute(self, board, end=DAY, **options):
        return backfill.run(DAY, end, root=self.root, execute=True, get=board.get, **options)

    def test_plan_skips_existing_files_and_never_opens_a_session(self):
        existing = self.path()
        existing.parent.mkdir()
        existing.write_bytes(b"existing bytes")
        earlier = DAY - timedelta(days=1)

        with patch("requests.Session", side_effect=AssertionError("plan started networking")) as session:
            report = backfill.run(earlier, NEXT_DAY, root=self.root, limit_days=1)

        session.assert_not_called()
        self.assertEqual(report["missing"], [earlier.isoformat(), NEXT_DAY.isoformat()])
        self.assertEqual(len(report["selected"]), 1)
        self.assertIn(report["selected"][0], report["missing"])
        self.assertEqual(report["results"], [])
        self.assertEqual(existing.read_bytes(), b"existing bytes")
        self.assertFalse(self.path(earlier).exists())
        self.assertFalse(self.path(NEXT_DAY).exists())
        self.assertFalse(self.manifest.exists())

    def test_indexes_reach_old_page_with_bounded_requests_and_exact_taipei_window(self):
        board = SyntheticBoard()
        early = board.add_article(FIRST_PAGE, START - timedelta(seconds=1))
        skewed = START + timedelta(minutes=2)
        board.add_article(FIRST_PAGE, START - timedelta(minutes=5), posted=skewed)
        duplicate = f"/bbs/Stock/{article_name(START)}"
        board.extras[FIRST_PAGE].append((START, duplicate))
        late = article_name(END)
        report = self.execute(board, max_pages=20)

        record = report["results"][0]
        self.assertEqual(record["status"], "success")
        self.assertEqual(record, self.saved_day())
        self.assertEqual(datetime.fromisoformat(record["start"]), START)
        self.assertEqual(datetime.fromisoformat(record["end"]), END)
        self.assertIsNotNone(datetime.fromisoformat(record["fetched_at"]).utcoffset())
        self.assertLessEqual(len(board.index_calls), 20)
        self.assertEqual(len(board.index_calls), len(set(board.index_calls)))
        self.assertIn(BOARD + early, board.calls)
        self.assertIn(BOARD + late, board.calls)
        self.assertEqual(board.calls.count(BOARD + article_name(START)), 1)
        rows = json.loads(self.path().read_text(encoding="utf-8"))
        expected = {START, skewed, *(START + timedelta(hours=hours) for hours in (6, 12, 18))}
        self.assertCountEqual([row["d_日期"] for row in rows], [
            BeautifulSoup(article_page(stamp), "html.parser").select(".article-meta-value")[3].text
            for stamp in expected
        ])
        self.assertEqual(record["articles"], len(rows))
        for row in rows:
            self.assertTrue(row["source_url"].startswith(BOARD))
            self.assertEqual(row["source_type"], record["source_type"])
            self.assertIsNotNone(datetime.fromisoformat(row["fetched_at"]).utcoffset())

    def test_stale_latest_page_does_not_publish_only_part_of_the_window(self):
        board = SyntheticBoard()
        board.latest = FIRST_PAGE + 1

        record = self.execute(board)["results"][0]

        self.assertIn(record["status"], {"partial", "failed"})
        self.assertTrue(record["error"])
        self.assertEqual(record, self.saved_day())
        self.assertFalse(self.path().exists())

    def test_an_empty_day_is_published_when_both_boundaries_are_observed(self):
        board = SyntheticBoard()
        for offset in range(5):
            page = FIRST_PAGE + offset
            board.extras[page] = []
            board.add_article(page, END + timedelta(hours=2, minutes=offset))

        record = self.execute(board)["results"][0]

        self.assertEqual(record["status"], "success")
        self.assertEqual(record["articles"], 0)
        self.assertEqual(json.loads(self.path().read_text(encoding="utf-8")), [])

    def test_deleted_article_is_counted_and_missing_metadata_keeps_day_incomplete(self):
        board = SyntheticBoard()
        deleted = article_name(START)
        missing = article_name(START + timedelta(hours=6))
        board.articles[deleted] = None
        board.articles[missing] = '<div id="main-content"></div>'

        report = self.execute(board)

        record = report["results"][0]
        self.assertEqual(record, self.saved_day())
        self.assertEqual(record["status"], "partial")
        self.assertEqual(record["deleted"], 1)
        self.assertEqual(record["missing_metadata"], 1)
        self.assertFalse(self.path().exists())

    def test_malformed_comment_is_counted_without_dropping_the_article(self):
        board = SyntheticBoard()
        pushes = (
            '<div class="push"></div>'
            '<div class="push"><span class="push-tag">推</span>'
            '<span class="push-userid"></span><span class="push-content">:合成留言</span>'
            '<span class="push-ipdatetime">12/31 09:01</span></div>'
        )
        board.articles[article_name(START)] = article_page(START, pushes)

        record = self.execute(board)["results"][0]

        self.assertEqual(record["status"], "success")
        self.assertEqual(record["malformed_comments"], 1)
        self.assertEqual(self.saved_day(), record)
        rows = json.loads(self.path().read_text(encoding="utf-8"))
        row = next(row for row in rows if row["source_url"].endswith(article_name(START)))
        self.assertEqual(row["h_推文總數"]["all"], 1)

    def test_page_budget_exhaustion_does_not_write_a_day(self):
        board = SyntheticBoard()
        record = self.execute(board, max_pages=2)["results"][0]

        self.assertIn(record["status"], {"partial", "failed"})
        self.assertEqual(record["error"], "PageLimit")
        self.assertLessEqual(len(board.index_calls), 2)
        self.assertEqual(record, self.saved_day())
        self.assertFalse(self.path().exists())

    def test_previous_page_cannot_leave_the_stock_board(self):
        for href in (
            "https://example.invalid/bbs/Stock/index255.html",
            "//example.invalid/bbs/Stock/index255.html",
            "/bbs/other/index255.html",
            "/bbs/Stock/../other/index255.html",
            "/bbs/Stock/index255.html?jump=1",
        ):
            with self.subTest(href=href):
                board = SyntheticBoard()
                board.redirect = href
                record = self.execute(board)["results"][0]

                self.assertEqual(board.calls, [BOARD + "index.html"])
                self.assertIn(record["status"], {"partial", "failed"})
                self.assertFalse(self.path().exists())

    def test_article_links_cannot_leave_the_stock_board(self):
        board = SyntheticBoard()
        board.extras[FIRST_PAGE].append((START, f"//example.invalid/bbs/Stock/{article_name(START)}"))

        record = self.execute(board)["results"][0]

        self.assertTrue(board.calls)
        self.assertTrue(all(url.startswith(BOARD) for url in board.calls))
        self.assertIn(record["status"], {"partial", "failed"})
        self.assertFalse(self.path().exists())

    def test_http_redirect_is_disabled_on_the_default_transport(self):
        redirect = Response()
        redirect.status_code = 302
        redirect.headers["Location"] = "https://example.invalid/"
        with patch("requests.sessions.Session.get", return_value=redirect) as get, patch("time.sleep"):
            record = backfill.run(DAY, DAY, root=self.root, execute=True)["results"][0]

        get.assert_called_once_with(BOARD + "index.html", timeout=(5, 15), allow_redirects=False)
        self.assertIn(record["status"], {"partial", "failed"})
        self.assertFalse(self.path().exists())

    def test_failed_day_retries_and_preserves_existing_day_and_its_manifest(self):
        board = SyntheticBoard()
        article = article_name(START)
        board.articles[article] = Timeout("fixture with content omitted from the manifest")
        first = self.execute(board, NEXT_DAY, limit_days=2)

        self.assertEqual(set(first["selected"]), {DAY.isoformat(), NEXT_DAY.isoformat()})
        self.assertIn(self.saved_day()["status"], {"partial", "failed"})
        self.assertEqual(self.saved_day()["error"], "Timeout")
        self.assertFalse(self.path().exists())
        self.assertNotIn("content omitted", self.manifest.read_text(encoding="utf-8"))
        other_record = self.saved_day(NEXT_DAY)
        other_bytes = self.path(NEXT_DAY).read_bytes()

        recovered = self.execute(SyntheticBoard(), NEXT_DAY, limit_days=2)

        self.assertEqual(recovered["selected"], [DAY.isoformat()])
        self.assertEqual(self.saved_day()["status"], "success")
        self.assertTrue(self.path().is_file())
        self.assertEqual(self.saved_day(NEXT_DAY), other_record)
        self.assertEqual(self.path(NEXT_DAY).read_bytes(), other_bytes)
        unused = SyntheticBoard()
        self.assertEqual(self.execute(unused, NEXT_DAY, limit_days=2)["selected"], [])
        self.assertEqual(unused.calls, [])


if __name__ == "__main__":
    unittest.main()

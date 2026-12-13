import hashlib
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from requests import Timeout

import snapshot_capture as snapshots
from daily_common import TAIPEI


BOARD = "https://www.ptt.cc/bbs/Stock/"
INDEX = BOARD + "index.html"
PREVIOUS_INDEX = BOARD + "index9.html"
POSTED = datetime(2025, 1, 1, 10, tzinfo=TAIPEI)
CAPTURED = POSTED + timedelta(hours=1)
ARTICLE = BOARD + f"M.{int(POSTED.timestamp())}.A.123.html"


def index_page(article=ARTICLE, previous="/bbs/Stock/index9.html", *, additional=(), pinned=()):
    def entries(urls):
        return "".join(
            '<div class="r-ent"><div class="title">'
            f'<a href="{url}">合成標題</a></div></div>'
            for url in urls
        )

    return BeautifulSoup(
        f'<div class="r-list-container">{entries((article, *additional))}'
        f'<div class="r-list-sep"></div>{entries(pinned)}</div>'
        f'<a class="btn wide" href="{previous}">‹ 上頁</a>',
        "html.parser",
    )


def article_page(posted="Wed Jan 1 10:00:00 2025", *, stamps=("192.0.2.11 01/01 10:05",)):
    metadata = "".join(
        f'<span class="article-meta-value">{value}</span>'
        for value in ("SyntheticAuthor", "Stock", "合成標題", posted)
    )
    comments = "".join(
        '<div class="push"><span class="push-tag">推 </span>'
        '<span class="push-userid">SyntheticCommenter</span>'
        '<span class="push-content">: 合成推文</span>'
        f'<span class="push-ipdatetime">{stamp}</span></div>'
        for stamp in stamps
    )
    return BeautifulSoup(
        f'<div id="main-content">{metadata}\n合成文章內容\n'
        f'※ 發信站: 批踢踢實業坊(ptt.cc), 來自: 192.0.2.10\n{comments}</div>',
        "html.parser",
    )


class SnapshotCaptureTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        # Build fresh HTML on every fetch since a parser may edit its input.
        self.get = Mock(side_effect=lambda url: {
            INDEX: index_page,
            PREVIOUS_INDEX: lambda: index_page(previous="/bbs/Stock/index8.html"),
            ARTICLE: article_page,
        }[url]())

    def capture(self, *, pages=1, get=None, clock=CAPTURED):
        with patch.object(snapshots, "now", return_value=clock):
            return snapshots.capture(
                root=self.root, pages=pages, execute=True,
                get=self.get if get is None else get,
            )

    def run_directory(self, report):
        return self.root / "snapshots" / report["run_id"]

    @staticmethod
    def read_json(path):
        return json.loads(path.read_text(encoding="utf-8"))

    def rewrite_article(self, directory, **changes):
        article_path = directory / "articles.json"
        manifest_path = directory / "manifest.json"
        rows = self.read_json(article_path)
        rows[0].update(changes)
        payload = json.dumps(rows, ensure_ascii=False).encode("utf-8")
        article_path.write_bytes(payload)
        manifest = self.read_json(manifest_path)
        manifest["sha256"] = hashlib.sha256(payload).hexdigest()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_dry_run_uses_no_network_and_creates_no_files(self):
        report = snapshots.capture(root=self.root, pages=2, get=self.get)

        self.assertEqual(report["status"], "planned")
        self.get.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_snapshot_survives_another_run_and_a_name_collision(self):
        first = self.capture()
        original = {path.name: path.read_bytes() for path in self.run_directory(first).iterdir()}

        with self.assertRaises(FileExistsError):
            self.capture()
        second = self.capture(clock=CAPTURED + timedelta(seconds=1))

        self.assertEqual(first["status"], "complete")
        self.assertEqual(second["status"], "complete")
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(
            {path.name: path.read_bytes() for path in self.run_directory(first).iterdir()},
            original,
        )
        self.assertEqual(len(snapshots.load_snapshots(self.root)), 2)

    def test_manifest_digest_detects_article_bytes_changed(self):
        directory = self.run_directory(self.capture())
        path = directory / "articles.json"
        payload = path.read_bytes()
        manifest = self.read_json(directory / "manifest.json")
        self.assertEqual(manifest["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(len(snapshots.load_snapshots(self.root)), 1)

        # Whitespace preserves valid JSON and changes the byte digest.
        path.write_bytes(payload + b"\n")

        with self.assertRaises(ValueError):
            snapshots.load_snapshots(self.root)

    def test_verified_loader_rejects_forged_capture_times_with_valid_digest(self):
        directory = self.run_directory(self.capture())
        for fetched in (
            (POSTED - timedelta(seconds=1)).isoformat(),
            (CAPTURED + timedelta(seconds=1)).isoformat(),
            CAPTURED.replace(tzinfo=None).isoformat(),
        ):
            with self.subTest(fetched=fetched):
                self.rewrite_article(directory, fetched_at=fetched)
                with self.assertRaises(ValueError):
                    snapshots.load_snapshots(self.root)

    def test_future_publication_is_never_stored_as_captured(self):
        get = Mock(side_effect=lambda url: {
            INDEX: index_page,
            ARTICLE: lambda: article_page("Wed Jan 1 12:00:00 2025"),
        }[url]())

        report = self.capture(get=get)

        self.assertNotEqual(report["status"], "complete")
        self.assertEqual(report["articles"], 0)
        self.assertEqual(snapshots.load_snapshots(self.root), [])

    def test_invalid_article_and_index_links_are_never_requested(self):
        for offset, markup in enumerate((
            index_page(article=ARTICLE.replace("www.ptt.cc", "example.invalid")),
            index_page(article=ARTICLE.replace("/Stock/", "/OtherBoard/")),
            index_page(previous="https://example.invalid/bbs/Stock/index9.html"),
        )):
            with self.subTest(markup=markup):
                get = Mock(return_value=markup)
                report = self.capture(pages=2, get=get, clock=CAPTURED + timedelta(seconds=offset))

                self.assertNotEqual(report["status"], "complete")
                get.assert_called_once_with(INDEX)

    def test_verified_loader_rejects_off_board_url_with_valid_digest(self):
        directory = self.run_directory(self.capture())
        self.rewrite_article(directory, source_url=ARTICLE.replace("/Stock/", "/OtherBoard/"))

        with self.assertRaises(ValueError):
            snapshots.load_snapshots(self.root)

    def test_later_index_failure_marks_partial_and_keeps_verified_articles(self):
        def get(url):
            if url == PREVIOUS_INDEX:
                raise Timeout("synthetic index timeout")
            return self.get(url)

        report = self.capture(pages=2, get=get)

        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["requested_pages"], 2)
        self.assertEqual(report["pages"], 1)
        self.assertEqual(report["articles"], 1)
        self.assertTrue(report["errors"])
        self.assertEqual([row["source_url"] for row in snapshots.load_snapshots(self.root)], [ARTICLE])

    def test_pinned_articles_are_seen_and_duplicates_are_fetched_once(self):
        pinned = ARTICLE.replace(".123.html", ".abc.html")
        get = Mock(side_effect=lambda url: {
            INDEX: lambda: index_page(pinned=(pinned,)),
            PREVIOUS_INDEX: lambda: index_page(previous="/bbs/Stock/index8.html", pinned=(pinned,)),
            ARTICLE: article_page,
            pinned: article_page,
        }[url]())

        report = self.capture(pages=2, get=get)

        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["pages"], 2)
        self.assertEqual(report["articles"], 2)
        self.assertEqual([call.args[0] for call in get.call_args_list], [INDEX, ARTICLE, pinned, PREVIOUS_INDEX])
        self.assertEqual([row["source_url"] for row in snapshots.load_snapshots(self.root)], [ARTICLE, pinned])

    def test_deleted_pinned_article_marks_the_run_partial(self):
        listing = index_page()
        deleted = BeautifulSoup('<div class="r-ent"><div class="title">(本文已被刪除)</div></div>', "html.parser")
        listing.select_one(".r-list-container").append(deleted.div)
        get = Mock(side_effect=lambda url: {INDEX: lambda: listing, ARTICLE: article_page}[url]())

        report = self.capture(get=get)

        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["deleted"], 1)
        self.assertEqual(report["articles"], 1)
        self.assertEqual(len(snapshots.load_snapshots(self.root)), 1)

    def test_article_request_limit_keeps_the_bounded_sample(self):
        links = tuple(ARTICLE.replace(".123.html", f".{number:03x}.html") for number in range(101))

        def get(url):
            if url == INDEX:
                return index_page(links[0], additional=links[1:])
            self.assertIn(url, links[:100])
            return article_page()

        fetch = Mock(side_effect=get)
        report = self.capture(get=fetch)

        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["articles"], 100)
        self.assertEqual(fetch.call_count, 101)
        self.assertEqual([row["source_url"] for row in snapshots.load_snapshots(self.root)], list(links[:100]))

    def test_snapshot_retains_discussion_and_omits_explicit_identifiers(self):
        directory = self.run_directory(self.capture())
        raw = (directory / "articles.json").read_text(encoding="utf-8")
        for identifier in ("SyntheticAuthor", "SyntheticCommenter", "192.0.2.10", "192.0.2.11"):
            with self.subTest(identifier=identifier):
                self.assertNotIn(identifier, raw)

        row, = snapshots.load_snapshots(self.root)
        self.assertEqual(row["source_type"], "live_snapshot")
        self.assertEqual(row["source_url"], ARTICLE)
        self.assertEqual(datetime.fromisoformat(row["fetched_at"]), CAPTURED)
        self.assertEqual(row["c_標題"], "合成標題")
        self.assertIn("合成文章內容", row["f_內文"])
        comment, = row["g_推文"].values()
        self.assertIn("合成推文", comment["留言內容"])
        self.assertNotIn("留言者", comment)
        self.assertEqual(row["h_推文總數"]["all"], 1)

    def test_future_invalid_and_missing_comment_times_mark_the_run_partial(self):
        stamps = ("01/01 11:01", "13/35 45:99", "", "01/01 10:59")
        get = Mock(side_effect=lambda url: {
            INDEX: index_page,
            ARTICLE: lambda: article_page(stamps=stamps),
        }[url]())

        report = self.capture(get=get)

        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["malformed_comments"], 3)
        row, = snapshots.load_snapshots(self.root)
        self.assertEqual([comment["留言時間"] for comment in row["g_推文"].values()], ["", "", "", stamps[-1]])
        self.assertEqual(row["h_推文總數"]["all"], len(stamps))

    def test_comment_time_can_cross_the_new_year(self):
        posted = datetime(2025, 12, 31, 23, 59, 30, tzinfo=TAIPEI)
        url = BOARD + f"M.{int(posted.timestamp())}.A.123.html"
        get = Mock(side_effect=lambda link: {
            INDEX: lambda: index_page(url),
            url: lambda: article_page("Wed Dec 31 23:59:30 2025", stamps=("01/01 00:01",)),
        }[link]())

        report = self.capture(get=get, clock=posted + timedelta(minutes=3))

        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["malformed_comments"], 0)
        row, = snapshots.load_snapshots(self.root)
        comment, = row["g_推文"].values()
        self.assertEqual(comment["留言時間"], "01/01 00:01")

    def test_verified_loader_rejects_forged_nonempty_comment_times_with_valid_digest(self):
        directory = self.run_directory(self.capture())
        row, = snapshots.load_snapshots(self.root)
        comments = row["g_推文"]
        comment, = comments.values()
        for stamp in ("13/35 45:99", "01/01 11:01", "01/01 09:59"):
            with self.subTest(stamp=stamp):
                comment["留言時間"] = stamp
                self.rewrite_article(directory, g_推文=comments)
                with self.assertRaises(ValueError):
                    snapshots.load_snapshots(self.root)


if __name__ == "__main__":
    unittest.main()

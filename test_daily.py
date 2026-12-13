import runpy
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from bs4 import BeautifulSoup

from daily_common import ROOT, TAIPEI, atomic_write
from calulate_sentiment_scores import count_words

crawler = runpy.run_path(str(ROOT / "pttcrawler(daytime).py"))


class DailyTests(unittest.TestCase):
    def test_repeated_words(self):
        result = count_words(["悲傷", "悲傷", "忽略"], {"悲傷": "sad", "忽略": "fear"}, {"忽略"})
        self.assertEqual(result, {"sad": 2})

    def test_replace(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "data" / "test.json"
            atomic_write(path, "[1]")
            atomic_write(path, "[2]")
            self.assertEqual(path.read_text(), "[2]")

    def test_window_and_duplicates(self):
        start = int(datetime(2026, 12, 12, 9, tzinfo=TAIPEI).timestamp())
        def page(times):
            entries = "".join(f'<div class="r-ent"><div class="title"><a href="/M.{t}.html">x</a></div></div>'
                              for t in times)
            return f'<div class="r-list-container">{entries}</div><a class="btn wide" href="/prev">上頁</a>'

        def article(stamp):
            fields = "".join(f'<span class="article-meta-value">{v}</span>'
                             for v in ["author", "Stock", "title", stamp])
            return f'<div id="main-content">{fields}本文※ 發信站: 批踢踢實業坊<div class="push"><span class="push-tag">推 </span><span class="push-userid">a</span><span class="push-content">: comment</span><span class="push-ipdatetime">192.0.2.2 12/12 10:21</span></div></div>'

        pages = {"index.html": page([start-1, start, start, start+86400]),
                 "prev": page([start-90000]),
                 f"M.{start-1}.html": article("Sat Dec 12 08:59:59 2026"),
                 f"M.{start}.html": article("Sat Dec 12 09:00:00 2026"),
                 f"M.{start+86400}.html": article("Sun Dec 13 09:00:00 2026")}
        def get(url):
            return BeautifulSoup(pages.pop(url.split("/")[-1]), "html.parser")

        rows = crawler["crawl"](date(2026, 12, 13), get)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["f_內文"], "本文")
        self.assertEqual(rows[0]["h_推文總數"]["g"], 1)
        self.assertNotIn("b_作者",rows[0])
        self.assertNotIn("e_ip",rows[0])
        self.assertNotIn("留言者",rows[0]["g_推文"][1])
        self.assertEqual(rows[0]["g_推文"][1]["留言時間"],"12/12 10:21")
        self.assertFalse(pages)


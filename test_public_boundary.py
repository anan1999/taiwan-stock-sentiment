import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import unittest

from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parent
CRAWLER_PATH = ROOT / "pttcrawler(daytime).py"
CRAWLER_SPEC = importlib.util.spec_from_file_location("ptt_crawler", CRAWLER_PATH)
CRAWLER = importlib.util.module_from_spec(CRAWLER_SPEC)
CRAWLER_SPEC.loader.exec_module(CRAWLER)


class PublicBoundaryTest(unittest.TestCase):
    def test_generated_and_private_paths_stay_out_of_git(self):
        directories = ("data", "snapshots", "watch_cache", "private_lexicon")
        files = ("dashboard.html", ".env")
        paths = [f"{directory}/boundary-probe.json" for directory in directories]
        paths.extend(files)

        result = subprocess.run(
            ["git", "check-ignore", "--verbose", "--no-index", "--", *paths],
            cwd=ROOT, capture_output=True, check=True, text=True,
        )
        ignored = {}
        for line in result.stdout.splitlines():
            rule, path = line.split("\t", maxsplit=1)
            source, _, pattern = rule.split(":", maxsplit=2)
            if source == ".gitignore" and not pattern.startswith("!"):
                ignored[path] = pattern
        self.assertCountEqual(ignored.keys(), paths)

        tracked = subprocess.run(
            ["git", "ls-files", "--", *directories, *files],
            cwd=ROOT, capture_output=True, check=True, text=True,
        )
        self.assertEqual(tracked.stdout, "")

    def test_article_omits_identifiers_and_keeps_comment_times(self):
        start = datetime(2026, 12, 12, 9, tzinfo=CRAWLER.TAIPEI)
        end = start + timedelta(days=1)
        stamp = "Sat Dec 12 10:15:00 2026"
        footer = "※ 發信站: 批踢踢實業坊(ptt.cc), 來自: 192.0.2.10"
        for case, footer_text in (("with footer", footer), ("without footer", "")):
            with self.subTest(case=case):
                article = BeautifulSoup(f"""
                    <div id="main-content">
                      <span class="article-meta-value">synthetic-author</span>
                      <span class="article-meta-value">Stock</span>
                      <span class="article-meta-value">合成文章</span>
                      <span class="article-meta-value">{stamp}</span>
                      合成內文
                      {footer_text}
                      <div class="push">
                        <span class="push-tag">推</span>
                        <span class="push-userid">synthetic-commenter-one</span>
                        <span class="push-content">: 第一則留言</span>
                        <span class="push-ipdatetime"> 198.51.100.10 12/12 10:49</span>
                      </div>
                      <div class="push">
                        <span class="push-tag">→</span>
                        <span class="push-userid">synthetic-commenter-two</span>
                        <span class="push-content">: 第二則留言</span>
                        <span class="push-ipdatetime"> 12/12 11:03</span>
                      </div>
                    </div>
                """, "html.parser")
                row = CRAWLER.parse_article(
                    article, 1, "https://example.invalid/article", start, end,
                )
                self.assertIsNotNone(row)
                self.assertNotIn("b_作者", row)
                self.assertNotIn("e_ip", row)
                self.assertIn("合成內文", row["f_內文"])
                self.assertEqual(row["g_推文"], {
                    1: {"狀態": "推", "留言內容": " 第一則留言", "留言時間": "12/12 10:49"},
                    2: {"狀態": "→", "留言內容": " 第二則留言", "留言時間": "12/12 11:03"},
                })
                serialized = json.dumps(row, ensure_ascii=False)
                for identifier in ("synthetic-author", "synthetic-commenter-one",
                                   "synthetic-commenter-two", "192.0.2.10", "198.51.100.10"):
                    self.assertNotIn(identifier, serialized)


if __name__ == "__main__":
    unittest.main()

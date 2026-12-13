import json
import unittest
from collections import defaultdict
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

from annotation_workbench import prepare, render_html
from crawler_automation import _exclusive


def make_article(title, day, **fields):
    posted = datetime(2026, 11, day, 8, 30)
    return {"c_標題": title, "d_日期": posted.strftime("%a %b %d %H:%M:%S %Y"), **fields}


class WorkbenchHTML(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.tags = []
        self.task = []
        self.in_task = False
        self.feed(source)

    def handle_starttag(self, name, attrs):
        attributes = dict(attrs)
        self.tags.append((name, attributes))
        if name == "script" and attributes == {"id": "task", "type": "application/json"}:
            self.in_task = True

    def handle_data(self, data):
        if self.in_task:
            self.task.append(data)

    def handle_endtag(self, name):
        if name == "script":
            self.in_task = False


class AnnotationWorkbenchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "data").mkdir()

    def write_articles(self, name, rows):
        path = self.root / "data" / name
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return path

    def test_title_export_ignores_private_fields_and_escapes_html(self):
        safe_text = "合成標題 fixture-phrase"
        payload = (
            safe_text
            + '</script><img data-fixture="injected" src=x onerror="fixtureAttack()">'
            + '<script data-fixture="injected">fixtureAttack()</script>'
        )
        private_fields = {
            "b_作者": "fixture-article-author",
            "e_ip": "192.0.2.123",
            "f_內文": "fixture-body-not-for-workbench",
            "g_推文": {1: {"留言者": "fixture-comment-author", "留言內容": "fixture-comment"}},
            "source_url": "https://example.invalid/fixture-source-link",
        }
        self.write_articles("20261101.json", [make_article(payload, 1, **private_fields)])
        original = prepare(self.root)
        self.assertEqual(original["schema_version"], 1)
        self.assertEqual(len(original["items"]), 1)
        self.assertIn(safe_text, original["items"][0]["text"])
        self.assertIn('<img data-fixture="injected"', original["items"][0]["text"])
        self.assertEqual(set(original["items"][0]), {"id", "group_id", "text", "day", "split"})

        html = render_html(original)
        cache = self.root / "watch_cache" / "annotations"
        self.assertEqual(json.loads((cache / "dataset.json").read_text(encoding="utf-8")), original)
        self.assertEqual((cache / "index.html").read_text(encoding="utf-8").strip(), html.strip())
        serialized = json.dumps(original)
        for private_value in (
            private_fields["b_作者"], private_fields["e_ip"], private_fields["f_內文"],
            "fixture-comment-author", "fixture-comment", private_fields["source_url"],
        ):
            with self.subTest(private_value=private_value):
                self.assertNotIn(private_value, serialized)
                self.assertNotIn(private_value, html)
        page = WorkbenchHTML(html)
        self.assertFalse(any(attrs.get("data-fixture") == "injected" for _, attrs in page.tags))
        task = json.loads("".join(page.task))
        expected_item = {key: original["items"][0][key] for key in ("id", "text")}
        self.assertEqual(task, {"schema_version": 1, "dataset_id": original["dataset_id"], "items": [expected_item]})

        self.write_articles("20261101.json", [make_article(payload, 1)])
        self.assertEqual(prepare(self.root), original)

    def test_scrubs_contact_details_and_known_handles_inside_titles(self):
        title = "合成觀點 fixturearticleauthor. fixturecommentauthor! 192.0.2.123 https://example.invalid/path"
        self.write_articles("20261101.json", [make_article(
            title, 1,
            b_作者="fixturearticleauthor (顯示名稱)",
            g_推文={1: {"留言者": "fixturecommentauthor", "留言內容": "合成留言"}},
        )])
        text = prepare(self.root)["items"][0]["text"]
        self.assertIn("合成觀點", text)
        for value in ("fixturearticleauthor", "fixturecommentauthor", "192.0.2.123", "example.invalid"):
            with self.subTest(value=value):
                self.assertNotIn(value, text)

    def test_deterministic_sampling_and_identical_items_after_input_reorder(self):
        rows = [make_article(f"合成標題 {day}", day) for day in range(1, 11)]
        input_path = self.write_articles("20261101.json", rows)
        original = prepare(self.root, limit=7, seed=12)
        self.assertEqual(len(original["items"]), 7)
        self.write_articles("20261101.json", list(reversed(rows)))
        self.assertEqual(prepare(self.root, limit=7, seed=12), original)
        self.assertEqual(len({item["id"] for item in original["items"]}), 7)
        self.assertEqual(len({item["group_id"] for item in original["items"]}), 7)
        alternate_root = self.root / "alternate"
        (alternate_root / "data").mkdir(parents=True)
        (alternate_root / "data" / input_path.name).write_bytes(input_path.read_bytes())
        alternate = prepare(alternate_root, limit=7, seed=13)
        self.assertNotEqual({item["id"] for item in alternate["items"]}, {item["id"] for item in original["items"]})

    def test_normalized_duplicate_uses_latest_day_and_split_has_date_boundaries(self):
        rows = [make_article(f"日別標題 {day}", day) for day in range(1, 11)]
        rows.extend(make_article(f"同日附加標題 {number}", 6) for number in range(5))
        rows.extend([
            make_article("ＥＴＦ  合成觀點", 1),
            make_article("Re: etf 合成觀點", 10),
        ])
        self.write_articles("20261101.json", rows)
        dataset = prepare(self.root)
        self.assertEqual(len(dataset["items"]), 16)
        duplicates = [item for item in dataset["items"] if "合成觀點" in item["text"]]
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(duplicates[0]["day"], "2026-11-10")

        dates = defaultdict(set)
        for item in dataset["items"]:
            dates[item["split"]].add(item["day"])
        self.assertEqual(set(dates), {"train", "validation", "test"})
        self.assertLess(max(dates["train"]), min(dates["validation"]))
        self.assertLess(max(dates["validation"]), min(dates["test"]))

    def test_skips_malformed_rows_and_single_day_remains_training(self):
        self.write_articles("20261101.json", [
            make_article("舊資料仍可讀取", 1),
            make_article(" ", 2),
            make_article(7, 2),
            None,
            {},
        ])
        dataset = prepare(self.root)
        self.assertEqual(len(dataset["items"]), 1)
        self.assertEqual(dataset["items"][0]["split"], "train")

    def test_rejects_damaged_corpus_file(self):
        path = self.write_articles("20261101.json", [make_article("既有工作台", 1)])
        expected = prepare(self.root)
        exported = self.root / "watch_cache" / "annotations" / "dataset.json"
        for malformed in ("{broken", '{"items": []}'):
            with self.subTest(malformed=malformed):
                path.write_text(malformed, encoding="utf-8")
                with self.assertRaises(ValueError):
                    prepare(self.root)
                self.assertEqual(json.loads(exported.read_text(encoding="utf-8")), expected)

    def test_changed_corpus_cannot_replace_existing_dataset(self):
        path = self.write_articles("20261101.json", [make_article("既有工作台", 1)])
        expected = prepare(self.root)
        self.assertEqual(prepare(self.root), expected)
        cache = self.root / "watch_cache" / "annotations"
        prior_files = {name: (cache / name).read_bytes() for name in ("dataset.json", "index.html")}

        self.write_articles(path.name, [make_article("既有工作台", 1), make_article("更新後標題", 2)])
        with self.assertRaises(ValueError):
            prepare(self.root)
        for name, content in prior_files.items():
            with self.subTest(name=name):
                self.assertEqual((cache / name).read_bytes(), content)

    def test_busy_prepare_refuses_to_write_and_can_be_retried(self):
        self.write_articles("20261101.json", [make_article("合成標題", 1)])
        cache = self.root / "watch_cache" / "annotations"
        with _exclusive(cache / "prepare.lock") as acquired:
            self.assertTrue(acquired)
            with self.assertRaisesRegex(ValueError, "正在準備中"):
                prepare(self.root)
            self.assertFalse((cache / "dataset.json").exists())
            self.assertFalse((cache / "index.html").exists())

        dataset = prepare(self.root)
        self.assertEqual(len(dataset["items"]), 1)


if __name__ == "__main__":
    unittest.main()

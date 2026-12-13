"""Synthetic contract tests for the privacy preserving pattern report."""
from __future__ import annotations

import json
import hashlib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pattern_watch


UTC = timezone.utc
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def article(identifier, text, minutes=0, author="writer"):
    posted = T0 + timedelta(minutes=minutes)
    return {"id": identifier, "text": text,
            "posted_at": posted.isoformat(), "author": author}


def repeated_words(seed, count=115):
    # A long, deterministic body with varied character n-grams.
    return "。".join(f"{seed}第{i}項市場觀察與營運分析" for i in range(count))


def flagged(report, identifier):
    return report["flags"].get(identifier, [])


class PatternWatchTests(unittest.TestCase):
    def test_public_report_shape_and_private_content_are_excluded(self):
        secret_author = "private-author-7d2f"
        secret_text = "PRIVATE BODY CANARY 91f7 " + repeated_words("稀有內容")
        report = pattern_watch.analyze(
            [article("a", secret_text, author=secret_author)], min_chars=80)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(set(report), {"schema_version", "counts", "flags", "limits", "settings"})
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn(secret_author, serialized)
        self.assertNotIn("PRIVATE BODY CANARY", serialized)
        self.assertNotIn("稀有內容", serialized)

    def test_exact_duplicate_normalizes_body_url_and_metadata(self):
        body = repeated_words("營收觀察")
        rows = [
            article("one", "  " + body + " https://example.test/a?utm_source=x  ", 0, "alice"),
            article("two", body.replace("。", " 。\n") + " https://example.test/a?utm_source=y", 2, "bob"),
        ]
        report = pattern_watch.analyze(rows, min_chars=80)
        self.assertEqual(flagged(report, "one"), ["exact_duplicate"])
        self.assertEqual(flagged(report, "two"), ["exact_duplicate"])
        self.assertEqual(report["counts"]["exact_duplicate"], 2)

    def test_near_duplicates_and_unrelated_text(self):
        base = repeated_words("產業景氣")
        changed = base[:-30] + "公司公布全新的季度營運和產業展望。" + base[-30:]
        unrelated = "。".join(f"海島旅行第{i}次搭船，沿途記錄風景與天氣變化"
                               for i in range(115))
        report = pattern_watch.analyze(
            [article("base", base, author="a"), article("changed", changed, 4, "b"),
             article("other", unrelated, 8, "c")], min_chars=80, near_threshold=.85,
            burst_min_posts=4)
        self.assertEqual(flagged(report, "base"), ["near_duplicate"])
        self.assertEqual(flagged(report, "changed"), ["near_duplicate"])
        self.assertEqual(flagged(report, "other"), [])

    def test_same_id_repeated_capture_is_one_distinct_post(self):
        body = repeated_words("同一貼文")
        report = pattern_watch.analyze(
            [article("same", body), article("same", body, 1)], min_chars=80)
        self.assertEqual(report["counts"]["input_rows"], 2)
        self.assertEqual(report["counts"]["distinct_posts"], 1)
        self.assertEqual(report["counts"]["repeated_captures"], 1)

    def test_reversing_input_keeps_report_deterministic(self):
        rows = [article("a", repeated_words("一致樣本")),
                article("b", repeated_words("一致樣本")[:-10] + "最新消息。", 3),
                article("c", repeated_words("無關樣本"), 7)]
        first = pattern_watch.analyze(rows, min_chars=80)
        second = pattern_watch.analyze(list(reversed(rows)), min_chars=80)
        self.assertEqual(first, second)

    def test_rapid_posts_include_window_boundary(self):
        body = repeated_words("短時間發文")
        rows = [article("r1", body, 0, "same-author"),
                article("r2", body + "第一篇新增文字。", 15, "same-author"),
                article("r3", body + "第二篇新增文字。", 30, "same-author")]
        report = pattern_watch.analyze(rows, min_chars=80, rapid_min_posts=3,
                                       rapid_minutes=30)
        self.assertTrue(all("rapid_posts" in flagged(report, key)
                            for key in ("r1", "r2", "r3")))

    def test_shared_burst_requires_multiple_authors(self):
        base = repeated_words("共同議題")
        rows = [article("s1", base, 0, "alice"),
                article("s2", base[:-20] + "不同句尾甲。", 30, "bob"),
                article("s3", base[:-20] + "不同句尾乙。", 60, "carol")]
        report = pattern_watch.analyze(rows, min_chars=80, burst_min_posts=3,
                                       burst_minutes=60, near_threshold=.85)
        self.assertTrue(all("shared_burst" in flagged(report, key)
                            for key in ("s1", "s2", "s3")))

    def test_missing_author_never_invents_coordination(self):
        base = repeated_words("缺作者樣本")
        rows = [article("m1", base, 0, None),
                article("m2", base + "甲", 5, None),
                article("m3", base + "乙", 10, None)]
        report = pattern_watch.analyze(rows, min_chars=80, burst_min_posts=3)
        self.assertTrue(all("shared_burst" not in flagged(report, key)
                            for key in ("m1", "m2", "m3")))
        self.assertGreaterEqual(report["limits"]["missing_authors"], 3)

    def test_invalid_and_naive_timestamps_are_rejected(self):
        body = repeated_words("日期樣本")
        rows = [article("valid", body),
                {"id": "naive", "text": body, "posted_at": "2026-12-01T12:00:00", "author": "x"},
                {"id": "bad", "text": body, "posted_at": "not-a-date", "author": "x"},
                {"id": "offset", "text": body, "posted_at": "2026-12-01T12:00:00+07:60", "author": "x"}]
        report = pattern_watch.analyze(rows, min_chars=80)
        self.assertEqual(report["limits"]["invalid_timestamps"], 3)
        self.assertEqual(set(report["flags"]), {"valid", "naive", "bad", "offset"})
        for uid in ("naive", "bad", "offset"):
            self.assertNotIn("rapid_posts", flagged(report, uid))
            self.assertNotIn("shared_burst", flagged(report, uid))

    def test_long_body_is_excluded_from_near_comparison_and_reported(self):
        base = repeated_words("長文樣本")
        report = pattern_watch.analyze(
            [article("short", base), article("long", base + "超長" * 2100, 3)],
            min_chars=80, max_near_chars=4000)
        self.assertNotIn("near_duplicate", flagged(report, "short"))
        self.assertNotIn("near_duplicate", flagged(report, "long"))
        self.assertGreaterEqual(report["limits"]["near_excluded_long"], 1)

    def test_short_texts_do_not_become_near_candidates(self):
        report = pattern_watch.analyze(
            [article("a", "很短的內容"), article("b", "很短的內容", 1)], min_chars=80)
        self.assertEqual(report["counts"]["short_posts"], 2)
        self.assertEqual(report["counts"]["near_duplicate"], 0)

    def test_candidate_cap_marks_report_incomplete(self):
        base = repeated_words("候選上限")
        rows = [article(str(i), base + f"第{i}個版本。", i) for i in range(8)]
        report = pattern_watch.analyze(rows, min_chars=80, candidate_cap=1)
        self.assertTrue(report["limits"]["near_truncated"])
        self.assertEqual(report["limits"]["near_candidates_cap"], 1)

    def test_near_match_is_pairwise_not_transitive(self):
        # A~B and B~C, while A and C are below threshold. C must not be marked
        # merely because it shares a connected component with A.
        common = "".join(chr(0xE000 + i) for i in range(900))
        x = "".join(chr(0xE800 + i) for i in range(90))
        y = "".join(chr(0xE900 + i) for i in range(90))
        a, b, c = common + x, common + x + y, common + y
        self.assertLess(len(pattern_watch._grams(a) & pattern_watch._grams(c)) /
                        len(pattern_watch._grams(a) | pattern_watch._grams(c)), .85)
        self.assertGreaterEqual(len(pattern_watch._grams(a) & pattern_watch._grams(b)) /
                                len(pattern_watch._grams(a) | pattern_watch._grams(b)), .85)
        self.assertGreaterEqual(len(pattern_watch._grams(b) & pattern_watch._grams(c)) /
                                len(pattern_watch._grams(b) | pattern_watch._grams(c)), .85)
        report = pattern_watch.analyze(
            [article("a", a, author="a"), article("b", b, 1, "b"),
             article("c", c, 2, "c")],
            min_chars=80, near_threshold=.85)
        self.assertEqual(report["counts"]["near_duplicate"], 3)  # endpoint marks

    def test_nickname_changes_do_not_create_extra_authors(self):
        text=repeated_words('固定帳號')
        report=pattern_watch.analyze([
            article('one',text,0,'fixeduser (暱稱甲)'),
            article('two',text,10,'fixeduser (暱稱乙)'),
            article('three',text,20,'fixeduser （暱稱丙）')])
        self.assertEqual(report['counts']['rapid_posts'],3)
        self.assertEqual(report['counts']['shared_burst'],0)

    def test_overflow_source_date_is_counted_and_skipped(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'data').mkdir()
            bad={'a_ID':1,'c_標題':'synthetic','b_作者':'synthetic',
                 'd_日期':'Mon Jan 01 00:00:00 9999999999999999',
                 'f_內文':repeated_words('overflow')}
            (root/'data/20261201.json').write_text(json.dumps([bad]),encoding='utf-8')
            data={'ids':[],'rows':[]}
            pattern_watch.enrich(data,root)
            self.assertEqual(data['patterns']['limits']['source_invalid_rows'],1)
            self.assertEqual(data['patterns']['checked_rows'],[])

    def test_enrich_maps_legacy_uids_to_row_indices_without_leaking(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            # Existing crawler storage format consumed by watch_data.read_articles.
            entries = []
            legacy_ids = []
            for when, writer in (("Tue Dec 01 20:00:00 2026", "secret-a"),
                                 ("Tue Dec 01 20:02:00 2026", "secret-b")):
                # read_articles' legacy IDs are hashes of parsed metadata.
                from datetime import datetime
                from watch_data import parse_date
                parsed = parse_date(when)
                legacy_ids.append(hashlib.sha256(
                    str((parsed.isoformat(), "title", writer)).encode()).hexdigest()[:24])
                entries.append({"a_ID": 101 + len(entries), "d_日期": when,
                                "b_作者": writer, "c_標題": "title",
                                "f_內文": repeated_words("legacy內容"), "g_推文": {}})
            (root / "data" / "20261201.json").write_text(
                json.dumps(entries, ensure_ascii=False), encoding="utf-8")
            data = {"ids": legacy_ids, "rows": [["old", "row-a"], ["old", "row-b"]]}
            pattern_watch.enrich(data, root)
            self.assertEqual(set(data["patterns"]["rows"]), {"0", "1"})
            rendered = json.dumps(data["patterns"], ensure_ascii=False)
            self.assertNotIn("101", rendered)
            self.assertNotIn("secret-a", rendered)
            self.assertNotIn("legacy內容", rendered)
            self.assertIn("counts", data["patterns"])
            self.assertIn("limits", data["patterns"])
            self.assertIn("settings", data["patterns"])


if __name__ == "__main__":
    unittest.main()

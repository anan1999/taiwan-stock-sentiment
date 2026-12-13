import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import social_store


NOW = datetime.now(timezone.utc) - timedelta(hours=1)


def item(id="abc", *, text="hello", published=None, url=None):
    return {"id": id, "source": "youtube", "url": url or f"https://www.youtube.com/watch?v={id}",
            "published_at": published or (NOW - timedelta(days=1)).isoformat(), "text": text,
            "kind": "video", "parent_id": None, "metrics": {"views": 2, "likes": 1}}


class SocialStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    @property
    def path(self):
        return self.root / "watch_cache" / "social" / "youtube.json"

    def test_dedup_preserves_first_seen_and_refreshes_last_seen(self):
        self.assertEqual(social_store.merge(self.root, "youtube", [item()], now=NOW),
                         {"records": 1, "new_records": 1})
        later = NOW + timedelta(minutes=10)
        self.assertEqual(social_store.merge(self.root, "youtube", [item(text="updated")], now=later),
                         {"records": 1, "new_records": 0})
        saved = social_store.load(self.root, "youtube")["items"][0]
        self.assertEqual(saved["first_seen_at"], NOW.isoformat().replace("+00:00", "Z"))
        self.assertEqual(saved["last_seen_at"], later.isoformat().replace("+00:00", "Z"))
        self.assertEqual(saved["text"], "updated")
        self.assertEqual(saved["content_sha256"], hashlib.sha256(b"updated").hexdigest())

    def test_missing_store_is_empty_initial_state(self):
        self.assertEqual(social_store.load(self.root, "youtube"),
                         {"schema_version": 1, "source": "youtube", "items": [], "report": {}})

    def test_rejects_naive_invalid_and_future_publication_timestamps(self):
        for timestamp in ("2026-12-12T10:00:00", "yesterday", "2027-01-01T00:00:00Z"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                social_store.merge(self.root, "youtube", [item(published=timestamp)], now=NOW)
        self.assertFalse(self.path.exists())

    def test_rejects_future_clock_and_changed_published_at_without_mutation(self):
        with self.assertRaisesRegex(ValueError, "future"):
            social_store.merge(self.root, "youtube", [item()], now=datetime.now(timezone.utc)+timedelta(days=1))
        social_store.merge(self.root, "youtube", [item()], now=NOW)
        before = self.path.read_bytes()
        changed = item(text="changed", published=(NOW-timedelta(hours=1)).isoformat())
        with self.assertRaisesRegex(ValueError, "published_at changed"):
            social_store.merge(self.root, "youtube", [changed], now=NOW+timedelta(hours=1))
        self.assertEqual(self.path.read_bytes(), before)

    def test_rejects_unknown_fields_and_unsafe_urls(self):
        extra = item(); extra["author"] = "private"
        with self.assertRaises(ValueError): social_store.merge(self.root, "youtube", [extra], now=NOW)
        bad_urls = ("http://www.youtube.com/watch?v=abc", "https://user@www.youtube.com/watch?v=abc",
                    "https://www.youtube.com:443/watch?v=abc", "https://evil.test/watch?v=abc",
                    "https://www.youtube.com/watch?v=abc&redirect=https")
        for url in bad_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                social_store.merge(self.root, "youtube", [item(url=url)], now=NOW)

    def test_batch_conflict_and_clock_rollback_leave_old_bytes_unchanged(self):
        social_store.merge(self.root, "youtube", [item()], now=NOW)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            social_store.merge(self.root, "youtube", [item(), item(text="different")], now=NOW)
        with self.assertRaisesRegex(ValueError, "rollback"):
            social_store.merge(self.root, "youtube", [item(text="rollback")], now=NOW-timedelta(seconds=1))
        self.assertEqual(self.path.read_bytes(), before)

    def test_duplicate_json_unknown_envelope_and_nonfinite_are_rejected_without_overwrite(self):
        self.path.parent.mkdir(parents=True)
        for raw in ('{"schema_version":1,"schema_version":1}',
                    '{"schema_version":1,"source":"youtube","items":[],"report":{},"extra":true}',
                    '{"schema_version":true,"source":"youtube","items":[],"report":{}}',
                    '{"schema_version":1,"source":"youtube","items":[],"report":{"x":NaN}}'):
            self.path.write_text(raw, encoding="utf-8")
            before = self.path.read_bytes()
            with self.subTest(raw=raw), self.assertRaises(ValueError): social_store.load(self.root, "youtube")
            with self.assertRaises(ValueError): social_store.merge(self.root, "youtube", [item()], now=NOW)
            self.assertEqual(self.path.read_bytes(), before)

    def test_report_rejects_sensitive_keys_before_creating_store(self):
        with self.assertRaises(ValueError):
            social_store.merge(self.root, "youtube", [item()], now=NOW, report={"api_key": "secret"})
        self.assertFalse(self.path.exists())

    def test_load_rejects_future_observation_and_tampered_content_hash(self):
        social_store.merge(self.root, "youtube", [item()], now=NOW)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        saved["items"][0]["first_seen_at"] = (NOW + timedelta(days=1)).isoformat()
        saved["items"][0]["last_seen_at"] = saved["items"][0]["first_seen_at"]
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "observation"):
            social_store.load(self.root, "youtube")
        saved["items"][0]["first_seen_at"] = NOW.isoformat()
        saved["items"][0]["last_seen_at"] = NOW.isoformat()
        saved["items"][0]["content_sha256"] = "0" * 64
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "hash"):
            social_store.load(self.root, "youtube")

    def test_load_enforces_published_before_first_seen_and_source_kind(self):
        social_store.merge(self.root, "youtube", [item()], now=NOW)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        saved["items"][0]["first_seen_at"] = (NOW-timedelta(hours=1)).isoformat()
        saved["items"][0]["published_at"] = (NOW-timedelta(minutes=30)).isoformat()
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "first_seen"):
            social_store.load(self.root, "youtube")
        saved["items"][0]["published_at"] = (NOW-timedelta(days=1)).isoformat()
        saved["items"][0]["first_seen_at"] = NOW.isoformat()
        saved["items"][0]["kind"] = "post"
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "kind"):
            social_store.load(self.root, "youtube")

    def test_load_rejects_invalid_or_future_report_times_and_nonobject_report(self):
        self.path.parent.mkdir(parents=True)
        base = {"schema_version": 1, "source": "youtube", "items": [], "report": None}
        self.path.write_text(json.dumps(base), encoding="utf-8")
        with self.assertRaises(ValueError): social_store.load(self.root, "youtube")
        base["report"] = {"queried_at": "2099-01-01T00:00:00Z"}
        self.path.write_text(json.dumps(base), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "future report"):
            social_store.load(self.root, "youtube")

    def test_existing_id_immutable_fields_rejected_atomically(self):
        social_store.merge(self.root, "youtube", [item()], now=NOW)
        original = self.path.read_bytes()
        for changes in ({"kind": "comment"}, {"parent_id": "parent"},
                        {"url": "https://www.youtube.com/watch?v=other"},
                        {"published_at": (NOW-timedelta(hours=12)).isoformat()}):
            updated = item(text="new")
            updated.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                social_store.merge(self.root, "youtube", [updated], now=NOW+timedelta(minutes=1))
            self.assertEqual(self.path.read_bytes(), original)

    def test_expire_rejects_future_clock_and_cache_clock_rollback(self):
        social_store.merge(self.root, "youtube", [item()], now=NOW)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "future"):
            social_store.expire(self.root, now=datetime.now(timezone.utc)+timedelta(days=90))
        with self.assertRaisesRegex(ValueError, "rollback"):
            social_store.expire(self.root, now=NOW-timedelta(seconds=1))
        self.assertEqual(self.path.read_bytes(), original)

    def test_rejects_symlinked_cache_directory(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        try:
            (self.root / "watch_cache").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(ValueError): social_store.merge(self.root, "youtube", [item()], now=NOW)

    def test_rejects_dangling_store_symlink(self):
        self.path.parent.mkdir(parents=True)
        try:
            self.path.symlink_to(self.root / "missing.json")
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(ValueError): social_store.load(self.root, "youtube")

    def test_rejects_dangling_parent_symlink(self):
        for relative in (Path("watch_cache"), Path("watch_cache") / "social"):
            with self.subTest(path=str(relative)):
                parent = self.root / relative.parent
                parent.mkdir(parents=True, exist_ok=True)
                link = self.root / relative
                try:
                    link.symlink_to(self.root / "missing-parent", target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest("symlink creation unavailable")
                with self.assertRaises(ValueError): social_store.load(self.root, "youtube")
                link.unlink()

    def test_youtube_reply_url_allows_safe_lc_reply_id(self):
        reply = item(url="https://www.youtube.com/watch?v=abc&lc=Ugx.reply.1")
        social_store.merge(self.root, "youtube", [reply], now=NOW)
        self.assertEqual(social_store.load(self.root, "youtube")["items"][0]["id"], "abc")

    def test_busy_lock_and_item_size_guard(self):
        social_store.merge(self.root, "youtube", [item()], now=NOW)
        before = self.path.read_bytes()
        class Lock:
            def __enter__(self): return False
            def __exit__(self, *args): return False
        with patch.object(social_store, "_exclusive", lambda path: Lock()):
            with self.assertRaisesRegex(RuntimeError, "Busy"):
                social_store.merge(self.root, "youtube", [item()], now=NOW)
        self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "item limit"):
            social_store.merge(self.root, "youtube", [item(str(i)) for i in range(social_store.MAX_ITEMS + 1)], now=NOW)

    def test_expire_prunes_only_records_older_than_policy(self):
        old_now = NOW-timedelta(days=31)
        social_store.merge(self.root, "youtube", [item("old", published=(old_now-timedelta(days=1)).isoformat())], now=old_now)
        social_store.merge(self.root, "youtube", [item("new")], now=NOW)
        self.assertEqual(social_store.expire(self.root, now=NOW), {"records": 1, "expired_records": 1})
        self.assertEqual([row["id"] for row in social_store.load(self.root, "youtube")["items"]], ["new"])


if __name__ == "__main__":
    unittest.main()

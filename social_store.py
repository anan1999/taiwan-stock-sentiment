"""Bounded, privacy-conscious persistence for normalized social records."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import parse_qsl, urlsplit

from crawler_automation import _exclusive

SCHEMA_VERSION = 1
SOURCES = {"mobile01": {"www.mobile01.com"}, "bluesky": {"bsky.app"},
           "youtube": {"www.youtube.com", "youtube.com"}}
MAX_FILE = 64 * 1024 * 1024
MAX_ITEMS = 50_000
MAX_REPORT = 64 * 1024
KINDS = {"post", "thread", "video", "comment"}
SOURCE_KINDS = {"mobile01": {"thread", "comment"}, "bluesky": {"post", "comment"},
                "youtube": {"video", "comment"}}
METRICS = {"views", "likes", "replies", "comments", "reposts"}
FIELDS = {"id", "source", "url", "published_at", "text", "kind", "parent_id", "metrics"}
_ID = re.compile(r"^[A-Za-z0-9._:/-]{1,512}$")
_SAFE_QID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _source(source):
    if source not in SOURCES:
        raise ValueError("unsupported source")


def _stamp(value, name):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError(f"{name} must be an offset-aware ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid {name}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _iso(value):
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _url(source, value):
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("invalid URL")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid URL") from exc
    if (parsed.scheme != "https" or parsed.hostname not in SOURCES[source] or
            parsed.username is not None or parsed.password is not None or parsed.fragment or port is not None):
        raise ValueError("URL host or components are not allowed")
    if source == "mobile01":
        if parsed.path not in {"/topicdetail.php", "/f/viewtopic.php"}:
            raise ValueError("unsupported Mobile01 URL path")
        query = parse_qsl(parsed.query, keep_blank_values=True)
        if not query or any(k not in {"f", "t", "p"} or not _SAFE_QID.fullmatch(v) for k, v in query):
            raise ValueError("unsafe Mobile01 URL query")
    elif source == "youtube":
        if not (parsed.path == "/watch" or parsed.path.startswith("/shorts/") or parsed.path.startswith("/live/") or parsed.path.startswith("/channel/") or parsed.path.startswith("/@")):
            raise ValueError("unsupported YouTube URL path")
        query = parse_qsl(parsed.query, keep_blank_values=True)
        if any(k not in {"v", "lc", "list", "index", "t", "si"} or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", v) or (k != "lc" and "." in v) for k, v in query):
            raise ValueError("unsafe YouTube URL query")
    elif parsed.path != "/" and not parsed.path.startswith("/profile/") and not parsed.path.startswith("/post/"):
        raise ValueError("unsupported Bluesky URL path")


def _validate_item(item, source, now):
    if not isinstance(item, dict) or set(item) != FIELDS:
        raise ValueError("item must have exactly the normalized fields")
    if item["source"] != source:
        raise ValueError("item source mismatch")
    if not isinstance(item["id"], str) or not _ID.fullmatch(item["id"]):
        raise ValueError("invalid item id")
    _url(source, item["url"])
    published = _stamp(item["published_at"], "published_at")
    if published > now:
        raise ValueError("future published_at")
    if not isinstance(item["text"], str) or len(item["text"]) > 50_000:
        raise ValueError("text must be a string of at most 50000 characters")
    if item["kind"] not in KINDS or item["kind"] not in SOURCE_KINDS[source]:
        raise ValueError("invalid item kind")
    if item["parent_id"] is not None and (not isinstance(item["parent_id"], str) or not _ID.fullmatch(item["parent_id"])):
        raise ValueError("invalid parent_id")
    metrics = item["metrics"]
    if not isinstance(metrics, dict) or set(metrics) - METRICS:
        raise ValueError("invalid metrics")
    for key, value in metrics.items():
        if type(value) is not int or not 0 <= value <= 10**12:
            raise ValueError(f"invalid metric {key}")
    return published


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json_load(path):
    if path.stat().st_size > MAX_FILE:
        raise ValueError("social store exceeds 64 MiB")
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=_object, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON number")))


def _report(report, now=None):
    if report is None:
        return {}
    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if not isinstance(k, str) or any(word in k.casefold() for word in ("key", "token", "password", "secret", "credential")):
                    raise ValueError("unsafe report key")
                if k in {"queried_at", "fetched_at", "observed_at", "started_at", "finished_at"}:
                    stamp = _stamp(v, k)
                    if stamp > (now or datetime.now(timezone.utc)):
                        raise ValueError(f"future report timestamp: {k}")
                walk(v)
        elif isinstance(obj, list):
            for v in obj: walk(v)
        elif obj is not None and type(obj) not in (str, int, float, bool):
            raise ValueError("report contains unsupported value")
    walk(report)
    try:
        encoded = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid report") from exc
    if len(encoded) > MAX_REPORT:
        raise ValueError("report exceeds 64 KiB")
    return report


def _paths(root, source, create=False):
    _source(source)
    root = Path(root).resolve(strict=True)
    cache = root / "watch_cache"
    social = cache / "social"
    for p in (cache, social):
        if p.is_symlink() or (p.exists() and not p.resolve().is_relative_to(root)):
            raise ValueError("unsafe social cache path")
    if create:
        social.mkdir(parents=True, exist_ok=True)
    path = social / f"{source}.json"
    if path.is_symlink() or (path.exists() and not path.resolve().is_relative_to(root)):
        raise ValueError("unsafe social store file")
    return root, social, path


def _empty(source):
    return {"schema_version": SCHEMA_VERSION, "source": source, "items": [], "report": {}}


def load(root, source):
    """Load and validate one source cache; never creates or repairs files."""
    _source(source)
    root = Path(root).resolve(strict=True)
    social = root / "watch_cache" / "social"
    for p in (root / "watch_cache", social):
        if p.is_symlink() or (p.exists() and not p.resolve().is_relative_to(root)):
            raise ValueError("unsafe social cache path")
    path = social / f"{source}.json"
    if path.is_symlink():
        raise ValueError("unsafe social store file")
    if not path.exists():
        return _empty(source)
    if not path.resolve().is_relative_to(root):
        raise ValueError("unsafe social store file")
    data = _json_load(path)
    if not isinstance(data, dict) or set(data) != {"schema_version", "source", "items", "report"} or type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION or data["source"] != source or not isinstance(data["items"], list):
        raise ValueError("invalid social store envelope")
    if not isinstance(data["report"], dict):
        raise ValueError("invalid social store report")
    _report(data["report"])
    if len(data["items"]) > MAX_ITEMS:
        raise ValueError("social store item limit exceeded")
    seen = set()
    last = None
    observed_now = datetime.now(timezone.utc)
    for record in data["items"]:
        if not isinstance(record, dict) or set(record) != FIELDS | {"first_seen_at", "last_seen_at", "content_sha256"}:
            raise ValueError("invalid stored record")
        if record["id"] in seen:
            raise ValueError("duplicate stored id")
        seen.add(record["id"])
        first, final = _stamp(record["first_seen_at"], "first_seen_at"), _stamp(record["last_seen_at"], "last_seen_at")
        if final < first or final > observed_now or first > observed_now or (last is not None and first < last):
            raise ValueError("invalid stored observation order")
        last = first
        published = _validate_item({k: record[k] for k in FIELDS}, source, final)
        if published > first:
            raise ValueError("published_at is later than first_seen_at")
        if not isinstance(record["content_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", record["content_sha256"]):
            raise ValueError("invalid content hash")
        expected_hash = hashlib.sha256(record["text"].encode("utf-8")).hexdigest()
        if record["content_sha256"] != expected_hash:
            raise ValueError("content hash mismatch")
    return data


def _atomic(path, payload):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        try: os.unlink(name)
        except FileNotFoundError: pass


def merge(root, source, items, *, now=None, report=None):
    """Validate a batch completely, then atomically merge by stable ID."""
    _source(source)
    current = datetime.now(timezone.utc) if now is None else now
    if isinstance(current, str): current = _stamp(current, "now")
    elif isinstance(current, datetime):
        if current.tzinfo is None or current.utcoffset() is None: raise ValueError("now must include timezone")
        current = current.astimezone(timezone.utc)
    else: raise ValueError("now must be an aware datetime or ISO timestamp")
    if current > datetime.now(timezone.utc): raise ValueError("now cannot be in the future")
    safe_report = _report(report, current)
    if not isinstance(items, (list, tuple)):
        raise ValueError("items must be a list")
    incoming = {}
    for item in items:
        _validate_item(item, source, current)
        serialized = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        previous = incoming.get(item["id"])
        if previous is not None and previous != serialized:
            raise ValueError("conflicting duplicate id in batch")
        incoming[item["id"]] = serialized
    if len(incoming) > MAX_ITEMS:
        raise ValueError("social store item limit exceeded")
    _, social, path = _paths(root, source, create=True)
    with _exclusive(social / f"{source}.lock") as locked:
        if not locked:
            raise RuntimeError("Busy")
        old = load(root, source)
        if old["items"] and current < max(_stamp(r["last_seen_at"], "last_seen_at") for r in old["items"]):
            raise ValueError("clock rollback")
        old_records = {r["id"]: r for r in old["items"]}
        old_ids = set(old_records)
        if len(old_records) + sum(i not in old_ids for i in incoming) > MAX_ITEMS:
            raise ValueError("social store item limit exceeded")
        new_count = 0
        for key, encoded in incoming.items():
            item = json.loads(encoded)
            record = old_records.get(key)
            if record is None:
                record = dict(item, first_seen_at=_iso(current), last_seen_at=_iso(current),
                              content_sha256=hashlib.sha256(item["text"].encode("utf-8")).hexdigest())
                old_records[key] = record
                new_count += 1
            else:
                if _stamp(item["published_at"], "published_at") != _stamp(record["published_at"], "published_at"):
                    raise ValueError("published_at changed for existing id")
                if any(item[field] != record[field] for field in ("kind", "parent_id", "url")):
                    raise ValueError("immutable item fields changed for existing id")
                previous_seen = _stamp(record["last_seen_at"], "last_seen_at")
                if current < previous_seen:
                    raise ValueError("clock rollback")
                record.update(item)
                record["last_seen_at"] = _iso(current)
                record["content_sha256"] = hashlib.sha256(item["text"].encode("utf-8")).hexdigest()
        # Stable order: existing records keep their position; new IDs follow batch order.
        order = [r["id"] for r in old["items"]]
        order.extend(i for i in incoming if i not in old_ids)
        records = [old_records[k] for k in order]
        envelope = {"schema_version": SCHEMA_VERSION, "source": source, "items": records,
                    "report": safe_report if report is not None else old["report"]}
        payload = (json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        if len(payload) > MAX_FILE:
            raise ValueError("social store exceeds 64 MiB")
        _atomic(path, payload)
        return {"records": len(records), "new_records": new_count}


def expire(root, source="youtube", *, now=None):
    """Prune public YouTube API data after 29 days since last observation."""
    if source != "youtube":
        raise ValueError("expiry policy is defined only for youtube")
    current = datetime.now(timezone.utc) if now is None else now
    if isinstance(current, str): current = _stamp(current, "now")
    elif isinstance(current, datetime):
        if current.tzinfo is None or current.utcoffset() is None: raise ValueError("now must include timezone")
        current = current.astimezone(timezone.utc)
    else: raise ValueError("now must be an aware datetime or ISO timestamp")
    if current > datetime.now(timezone.utc): raise ValueError("now cannot be in the future")
    _, social, path = _paths(root, source, create=True)
    with _exclusive(social / f"{source}.lock") as locked:
        if not locked: raise RuntimeError("Busy")
        old = load(root, source)
        if old["items"] and current < max(_stamp(r["last_seen_at"], "last_seen_at") for r in old["items"]):
            raise ValueError("clock rollback")
        cutoff = current.timestamp() - 29 * 24 * 60 * 60
        retained = [r for r in old["items"] if _stamp(r["last_seen_at"], "last_seen_at").timestamp() >= cutoff]
        report = old["report"]
        if isinstance(report, dict) and isinstance(report.get("queried_at"), str):
            try: report_time = _stamp(report["queried_at"], "queried_at")
            except ValueError: raise ValueError("invalid report queried_at")
            if report_time.timestamp() < cutoff: report = {}
        removed = len(old["items"]) - len(retained)
        if removed or report != old["report"]:
            payload = (json.dumps({**old, "items": retained, "report": report}, ensure_ascii=False,
                                  indent=2, allow_nan=False) + "\n").encode("utf-8")
            _atomic(path, payload)
        return {"records": len(retained), "expired_records": removed}

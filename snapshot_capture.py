"""Plan or capture a bounded, append-only live sample of the PTT Stock board."""
import argparse
import hashlib
import json
import re
import sys
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cutoff import STAMP
from daily_common import ROOT, TAIPEI
from history_backfill import BASE, INDEX, StockSession, _daily, fetch, parse_article, read_page

SOURCE = "live_snapshot"
MAX_ARTICLES = 100
WINDOW = timedelta(hours=48)
ARTICLE = re.compile(re.escape(BASE) + r"M\.[0-9]{10}(?:\.[A-Za-z]\.[0-9a-fA-F]+)?\.html")
ARTICLE_FIELDS = {"source_url", "source_type", "fetched_at", "a_ID", "c_標題", "d_日期",
                  "f_內文", "g_推文", "h_推文總數"}
COMMENT_FIELDS = {"狀態", "留言內容", "留言時間"}
parse_date = _daily["parse_date"]


def now():
    return datetime.now(TAIPEI)


def _run_id(start):
    return start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _valid_stamp(match, posted, fetched):
    """PTT records Taipei month/day and minute, without year or seconds."""
    if not match:
        return False
    month, day, hour, minute = map(int, match.groups())
    year = posted.year + int(posted.month == 12 and month == 1)
    try:
        stamp = datetime(year, month, day, hour, minute, tzinfo=TAIPEI)
    except ValueError:
        return False
    return posted.replace(second=0, microsecond=0) <= stamp <= fetched


def _article(soup, number, url, start):
    meta = soup.select("#main-content .article-meta-value")
    if len(meta) < 4 or meta[1].get_text(strip=True) != "Stock":
        raise ValueError("Invalid Stock metadata")
    posted = parse_date(meta[3].get_text())
    if posted > start:
        raise ValueError("Post is dated after the sample started")
    pushes = len(soup.select("#main-content div.push"))
    # Daily parser uses an exclusive upper bound. Include the start instant here.
    row = parse_article(soup, number, url, start - WINDOW, start + timedelta(microseconds=1))
    fetched = now()
    if row is None:
        return None, 0
    row.update(source_type=SOURCE, source_url=url, fetched_at=fetched.isoformat())
    row.pop("b_作者",None)
    row.pop("e_ip",None)
    malformed = pushes - len(row["g_推文"])
    for comment in row["g_推文"].values():
        comment.pop("留言者",None)
        # PTT's push-ipdatetime field can contain an address before the timestamp.
        stamp = STAMP.search(comment["留言時間"])
        if _valid_stamp(stamp, posted, fetched):
            comment["留言時間"] = stamp.group()
        else:
            comment["留言時間"] = ""
            malformed += 1
    return row, malformed


def _collect(get, start, record):
    rows = []
    seen = set()
    errors = record["errors"]
    number = None
    for _ in range(record["requested_pages"]):
        if number == 0:
            errors.append("NoPreviousPage")
            break
        index = INDEX if number is None else BASE + f"index{number}.html"
        try:
            soup = get(index)
            page = read_page(soup, number)
        except Exception as exc:
            errors.append("Index." + type(exc).__name__)
            break
        record["pages"] += 1
        number = page.number - 1
        # read_page validates every tombstone but counts only regular ones.
        entries = soup.select(".r-list-container > div.r-ent")
        record["deleted"] += len(entries) - len(page.regular) - len(page.pinned)
        for _, url in page.regular + page.pinned:
            if url in seen:
                continue
            if len(seen) >= MAX_ARTICLES:
                errors.append("ArticleLimit")
                return rows
            seen.add(url)
            try:
                soup = get(url)
                if soup is None:
                    record["deleted"] += 1
                    continue
                row, malformed = _article(soup, len(rows) + 1, url, start)
            except Exception as exc:
                # Never persist exception messages, which may contain source text.
                errors.append("Article." + type(exc).__name__)
                continue
            record["malformed_comments"] += malformed
            if row is not None:
                rows.append(row)
    return rows


def _status(record):
    if not record["pages"]:
        return "failed"
    if (record["pages"] < record["requested_pages"] or record["errors"]
            or record["deleted"] or record["malformed_comments"]):
        return "partial"
    return "complete"


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _base(root):
    base = Path(root).resolve() / "snapshots"
    if base.is_symlink() or base.resolve() != base or (base.exists() and not base.is_dir()):
        raise ValueError("Invalid snapshots directory")
    return base


def capture(root=ROOT, pages=2, execute=False, get=None):
    if type(pages) is not int or not 1 <= pages <= 5:
        raise ValueError("pages must be an integer from 1 to 5")
    record = dict(status="planned", source_type=SOURCE, requested_pages=pages,
                  max_articles=MAX_ARTICLES, window_hours=48, pages=0, articles=0,
                  deleted=0, malformed_comments=0, errors=[])
    if not execute:
        return record

    start = now()
    folder = _base(root) / _run_id(start)
    folder.mkdir(parents=True, exist_ok=False)
    with StockSession() as session:
        rows = _collect(get or (lambda url: fetch(session, url)), start, record)
    payload = _encode(rows)
    with (folder / "articles.json").open("xb") as stream:
        stream.write(payload)
    record.update(run_id=folder.name, status=_status(record), articles=len(rows),
                  started_at=start.isoformat(), finished_at=now().isoformat(),
                  sha256=hashlib.sha256(payload).hexdigest())
    # The manifest is written last. Incomplete runs never qualify for ingestion.
    with (folder / "manifest.json").open("xb") as stream:
        stream.write(_encode(record))
    return record


def _check_comments(row, posted, fetched):
    comments = row["g_推文"]
    counts = row["h_推文總數"]
    if not isinstance(comments, dict) or not isinstance(counts, dict):
        raise ValueError("Invalid comment schema")
    expected = dict(g=0, b=0, n=0, all=len(comments))
    missing = 0
    for number in range(1, len(comments) + 1):
        comment = comments[str(number)]
        if (not isinstance(comment, dict) or comment.keys() != COMMENT_FIELDS
                or not all(isinstance(value, str) for value in comment.values())):
            raise ValueError("Invalid comment fields")
        expected[{"推": "g", "噓": "b"}.get(comment["狀態"].strip(), "n")] += 1
        stamp = comment["留言時間"]
        if stamp == "":
            missing += 1
        elif not _valid_stamp(STAMP.fullmatch(stamp), posted, fetched):
            raise ValueError("Invalid comment time")
    if counts != expected or any(type(value) is not int for value in counts.values()):
        raise ValueError("Invalid comment counts")
    return missing


def _load_run(folder):
    manifest = folder / "manifest.json"
    articles = folder / "articles.json"
    if any(path.is_symlink() or path.resolve() != path.absolute()
           for path in (folder, manifest, articles)):
        raise ValueError("Linked snapshot")
    record = json.loads(manifest.read_bytes())
    data = articles.read_bytes()
    start = datetime.fromisoformat(record["started_at"])
    finish = datetime.fromisoformat(record["finished_at"])
    if (not start.tzinfo or not finish.tzinfo or not start <= finish <= now()
            or record["source_type"] != SOURCE or record["run_id"] != folder.name
            or folder.name != _run_id(start)
            or record["sha256"] != hashlib.sha256(data).hexdigest()
            or any(type(record[key]) is not int or record[key] < 0
                   for key in ("pages", "requested_pages", "deleted", "malformed_comments", "articles"))
            or not 1 <= record["requested_pages"] <= 5
            or record["pages"] > record["requested_pages"]
            or not isinstance(record["errors"], list) or record["status"] != _status(record)
            or record["max_articles"] != MAX_ARTICLES or record["window_hours"] != 48):
        raise ValueError("Invalid manifest")
    rows = json.loads(data)
    if (not isinstance(rows, list) or not len(rows) == record["articles"] <= MAX_ARTICLES
            or (rows and not record["pages"])):
        raise ValueError("Invalid article count")
    seen = set()
    missing_stamps = 0
    for number, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or row.keys() != ARTICLE_FIELDS
                or type(row["a_ID"]) is not int or row["a_ID"] != number):
            raise ValueError("Invalid article fields")
        url = row["source_url"]
        posted = parse_date(row["d_日期"])
        fetched = datetime.fromisoformat(row["fetched_at"])
        if (row["source_type"] != SOURCE or not ARTICLE.fullmatch(url) or url in seen
                or not start - WINDOW <= posted <= start
                or not fetched.tzinfo or not start <= fetched <= finish
                or not isinstance(row["c_標題"], str) or not isinstance(row["f_內文"], str)):
            raise ValueError("Invalid article")
        missing_stamps += _check_comments(row, posted, fetched)
        seen.add(url)
    if missing_stamps > record["malformed_comments"]:
        raise ValueError("Unreported missing comment times")
    return rows


def load_snapshots(root=ROOT):
    """Return verified rows in run order, including usable observations in partial runs."""
    base = _base(root)
    if not base.exists():
        return []
    rows = []
    for folder in sorted(base.iterdir()):
        try:
            rows.extend(_load_run(folder))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError(f"Invalid snapshot: {folder.name}") from exc
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    with redirect_stdout(sys.stderr):
        record = capture(**vars(args))
    print(json.dumps(record, indent=2))
    return int(record["status"] in ("partial", "failed"))


if __name__ == "__main__":
    raise SystemExit(main())

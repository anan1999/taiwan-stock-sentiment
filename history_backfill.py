"""Plan missing PTT Stock report days offline, or explicitly retrieve them."""
import argparse
import json
import os
import re
import runpy
import sys
import tempfile
from contextlib import redirect_stdout
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

import requests

from daily_common import ROOT, TAIPEI, atomic_write, report_day

_daily = runpy.run_path(str(ROOT / "pttcrawler(daytime).py"))
INDEX = _daily["INDEX"]
fetch = _daily["fetch"]
parse_article = _daily["parse_article"]
BASE = INDEX.removesuffix("index.html")
SOURCE = "historical_backfill"
MARGIN = 3600
RETRY_DELAY_HOURS = (1, 2, 4, 8, 16, 32, 64, 128, 168)
MAX_RETRY_DELAY = timedelta(hours=RETRY_DELAY_HOURS[-1])
RETRY_FIELDS = {"attempt_count", "last_attempt_at", "next_retry_at"}


class PageLimit(Exception):
    pass


class InvalidIndex(Exception):
    pass


class InvalidManifest(ValueError):
    pass


class StockSession(requests.Session):
    """Never follow a server redirect outside the expected board."""
    def get(self, url, **kwargs):
        response = super().get(url, allow_redirects=False, **kwargs)
        if 300 <= response.status_code < 400:
            raise requests.HTTPError(response=response)
        return response


@dataclass
class Page:
    number: int
    regular: list
    pinned: list
    deleted: int

    @property
    def newest(self):
        return max((stamp for stamp, _ in self.regular), default=None)


def read_page(soup, number):
    if soup is None:
        raise InvalidIndex
    previous = next((a for a in soup.select(".btn.wide[href]") if "上頁" in a.text), None)
    if number != 1 or previous:
        if not previous:
            raise InvalidIndex
        match = re.fullmatch(re.escape(BASE) + r"index([1-9][0-9]*)\.html",
                             urljoin(INDEX, previous["href"]))
        if not match or (number and int(match[1]) + 1 != number):
            raise InvalidIndex
        number = int(match[1]) + 1
    page = Page(number, [], [], 0)
    links = page.regular
    for entry in soup.select(".r-list-container > div"):
        if "r-list-sep" in entry.get("class", []):
            links = page.pinned
        if "r-ent" not in entry.get("class", []):
            continue
        link = entry.select_one(".title a[href]")
        if not link:
            title = entry.select_one(".title")
            if not title or not re.search(r"刪除|已刪|deleted", title.get_text(), re.I):
                raise InvalidIndex
            if links is page.regular:
                page.deleted += 1
            continue
        url = urljoin(INDEX, link["href"])
        match = re.fullmatch(re.escape(BASE) + r"M\.([0-9]{10})(?:\.[A-Za-z]\.[0-9a-fA-F]+)?\.html", url)
        if not match:
            raise InvalidIndex
        links.append((int(match[1]), url))
    if not page.regular and not page.deleted:
        raise InvalidIndex
    return page


def collect(day, get, max_pages, record, rows):
    end = datetime(day.year, day.month, day.day, 9, tzinfo=TAIPEI)
    start = end - timedelta(days=1)
    record.update(start=start.isoformat(), end=end.isoformat())
    lower, upper = int(start.timestamp()) - MARGIN, int(end.timestamp()) + MARGIN
    cache = {}

    def load(number):
        if number not in cache:
            if record["pages"] >= max_pages:
                raise PageLimit
            record["pages"] += 1
            url = BASE + f"index{number}.html" if number else INDEX
            page = read_page(get(url), number)
            cache[page.number] = page
            return page
        return cache[number]

    # First page with a regular post at/after the padded upper boundary.
    # A page of tombstones cannot decide a binary search, so look left.
    latest = load(None)
    left, right = 1, latest.number
    if latest.newest is not None and latest.newest < upper:
        left = right
    while left < right:
        mid = (left + right) // 2
        probe = mid
        while probe >= left and load(probe).newest is None:
            probe -= 1
        if probe < left or load(probe).newest < upper:
            left = mid + 1
        else:
            right = probe

    seen = set()
    record["page_max"] = right
    for number in range(right, 0, -1):
        page = load(number)
        record["page_min"] = number
        if number == right and (page.newest is None or page.newest < end.timestamp()):
            return "MissingUpperBound"
        record["deleted"] += page.deleted
        links = page.regular + (latest.pinned if number == right else [])
        for stamp, url in links:
            if url in seen or not lower <= stamp < upper:
                continue
            seen.add(url)
            soup = get(url)
            if soup is None:
                record["deleted"] += 1
                continue
            # parse_article may remove push nodes while extracting the body.
            comments = len(soup.select("#main-content div.push"))
            try:
                row = parse_article(soup, len(rows) + 1, url, start, end)
            except (ValueError, OverflowError):
                record["missing_metadata"] += 1
                continue
            if row:
                record["malformed_comments"] += comments - row["h_推文總數"]["all"]
                row.update(source_url=url, source_type=SOURCE, fetched_at=now())
                rows.append(row)
        if page.newest is not None and page.newest < lower:
            if record["missing_metadata"]:
                return "MissingMetadata"
            if not rows and record["deleted"]:
                return "UnverifiedEmpty"
            return None
    return "MissingLowerBound"


def now():
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


def publish(path, rows):
    """Atomically install a complete file only if the destination is absent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        temp = Path(staging) / "day.json"
        temp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        os.link(temp, path)


def unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise InvalidManifest("Duplicate manifest keys.")
    return fields


def invalid_constant(_value):
    raise InvalidManifest("Manifest numbers must be finite.")


def read_history(manifest):
    try:
        raw = manifest.read_text(encoding="utf-8")
    except FileNotFoundError:
        if os.path.lexists(manifest):
            raise InvalidManifest("Manifest cannot be opened.") from None
        return {"days": {}}
    except UnicodeError:
        raise InvalidManifest("Manifest is not UTF-8.") from None
    try:
        history = json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise InvalidManifest("Manifest is not valid JSON.") from None
    if not isinstance(history, dict) or not isinstance(history.get("days"), dict):
        raise InvalidManifest("Manifest requires a days object.")
    return history


def retry_timestamp(value):
    iso = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
    if not isinstance(value, str) or not re.fullmatch(iso, value):
        raise InvalidManifest("Retry timestamps require canonical ISO format and a valid UTC offset.")
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() is not None:
            return timestamp.astimezone(TAIPEI)
    except (TypeError, ValueError, OverflowError):
        pass
    raise InvalidManifest("Retry timestamps must include a UTC offset.")


def retry_schedule(days, current):
    schedule = {}
    for day, record in days.items():
        try:
            valid_day = date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid_day = False
        if not valid_day or not isinstance(record, dict):
            raise InvalidManifest("Manifest day records require ISO dates and objects.")
        status = record.get("status")
        if status not in ("success", "partial", "failed"):
            raise InvalidManifest("Unknown manifest day status.")

        present = RETRY_FIELDS.intersection(record)
        schedule[day] = None
        if not present:
            continue
        count = record.get("attempt_count")
        if present != RETRY_FIELDS or type(count) is not int or count < 1:
            raise InvalidManifest("Invalid retry attempt count or incomplete retry fields.")
        attempted = retry_timestamp(record["last_attempt_at"])
        if status == "success" and record["next_retry_at"] is None:
            continue
        deadline = retry_timestamp(record["next_retry_at"])
        if (status == "success" or not timedelta(0) < deadline - attempted <= MAX_RETRY_DELAY
                or deadline - current > MAX_RETRY_DELAY):
            raise InvalidManifest("Invalid retry deadline.")
        schedule[day] = deadline
    return schedule


def select_retry_days(missing, schedule, current, limit_days):
    fresh = [day for day in missing if day not in schedule]
    due = [day for day in missing if day in schedule and
           (schedule[day] is None or schedule[day] <= current)]
    earliest = datetime.min.replace(tzinfo=TAIPEI)
    due.sort(key=lambda day: schedule[day] or earliest)
    deferred = len(missing) - len(fresh) - len(due)

    # Share the budget when both groups are ready. With one slot, each new
    # day moves out of the fresh group on its first attempt, even if killed.
    fresh_slots = limit_days - int(limit_days > 1 and bool(due))
    selected = fresh[:fresh_slots]
    selected.extend(due[:limit_days - len(selected)])
    return selected, deferred


def save_history(manifest, history):
    atomic_write(manifest, json.dumps(history, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def run(start, end, *, root=ROOT, limit_days=1, max_pages=50, execute=False, get=None,
        retry_aware=False, as_of=None):
    if start > end or end > report_day() or limit_days < 1 or max_pages < 1:
        raise ValueError("Use completed report days in order and positive limits.")
    if as_of is not None:
        if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
            raise ValueError("as_of must include a UTC offset.")
        as_of = as_of.astimezone(TAIPEI)

    def clock():
        return as_of if as_of is not None else datetime.now(TAIPEI)

    root = Path(root)
    missing = {}
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        path = root / "data" / f"{day:%Y%m%d}.json"
        if not os.path.lexists(path):
            missing[day.isoformat()] = path
    manifest = root / "watch_cache" / "backfill_manifest.json"
    report = dict(missing=list(missing), selected=list(missing)[:limit_days], results=[])
    if retry_aware or (execute and missing):
        current = clock()
        history = read_history(manifest)
        days = history["days"]
        schedule = retry_schedule(days, current)
        if retry_aware:
            report["selected"], report["deferred"] = select_retry_days(
                missing, schedule, current, limit_days)
    selected = report["selected"]
    if not execute or not selected:
        return report

    with StockSession() as session:
        for key in selected:
            rows = []
            record = dict(day=key, source_type=SOURCE, pages=0, page_min=None, page_max=None,
                          deleted=0, missing_metadata=0, malformed_comments=0, status="failed")
            previous = days.get(key, {})
            if retry_aware or "attempt_count" in previous:
                attempted = clock()
                count = previous.get("attempt_count", 0) + 1
                delay = timedelta(hours=RETRY_DELAY_HOURS[min(count, len(RETRY_DELAY_HOURS)) - 1])
                record.update(attempt_count=count, last_attempt_at=attempted.isoformat(),
                              next_retry_at=(attempted + delay).isoformat())
                days[key] = dict(record, fetched_at=attempted.isoformat(), articles=0, error="Interrupted")
                save_history(manifest, history)
            try:
                error = collect(date.fromisoformat(key), get or (lambda url: fetch(session, url)),
                                max_pages, record, rows)
                if not error:
                    publish(missing[key], rows)
                    record["status"] = "success"
                    if "next_retry_at" in record:
                        record["next_retry_at"] = None
            except Exception as exc:
                error = type(exc).__name__
            if error and record["page_min"] is not None:
                record["status"] = "partial"
            record.update(fetched_at=clock().isoformat(timespec="seconds"), articles=len(rows), error=error)
            report["results"].append(record)
            days[key] = record
            save_history(manifest, history)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--limit-days", type=int, default=1)
    parser.add_argument("--max-pages", type=int, default=50)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--retry-aware", action="store_true",
                        help="schedule new days and retries using the manifest")
    args = parser.parse_args(argv)
    try:
        # The daily crawler may print retry notices. Keep standard output JSON.
        with redirect_stdout(sys.stderr):
            report = run(**vars(args))
    except (OSError, ValueError) as exc:
        parser.error(f"{type(exc).__name__}: check dates, limits, paths and manifest")
    print(json.dumps(report, indent=2))
    return int(any(r["status"] != "success" for r in report["results"]))


if __name__ == "__main__":
    raise SystemExit(main())

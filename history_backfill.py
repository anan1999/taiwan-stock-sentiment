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


class PageLimit(Exception):
    pass


class InvalidIndex(Exception):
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


def run(start, end, *, root=ROOT, limit_days=1, max_pages=50, execute=False, get=None):
    if start > end or end > report_day() or limit_days < 1 or max_pages < 1:
        raise ValueError("Use completed report days in order and positive limits.")
    root = Path(root)
    missing = {}
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        path = root / "data" / f"{day:%Y%m%d}.json"
        if not os.path.lexists(path):
            missing[day.isoformat()] = path
    selected = list(missing)[:limit_days]
    report = dict(missing=list(missing), selected=selected, results=[])
    if not execute or not selected:
        return report

    manifest = root / "watch_cache" / "backfill_manifest.json"
    history = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {"days": {}}
    if not isinstance(history, dict) or not isinstance(history.get("days"), dict):
        raise ValueError("Invalid manifest")
    with StockSession() as session:
        for key in selected:
            rows = []
            record = dict(day=key, source_type=SOURCE, pages=0, page_min=None, page_max=None,
                          deleted=0, missing_metadata=0, malformed_comments=0, status="failed")
            try:
                error = collect(date.fromisoformat(key), get or (lambda url: fetch(session, url)),
                                max_pages, record, rows)
                if not error:
                    publish(missing[key], rows)
                    record["status"] = "success"
            except Exception as exc:
                error = type(exc).__name__
            if error and record["page_min"] is not None:
                record["status"] = "partial"
            record.update(fetched_at=now(), articles=len(rows), error=error)
            report["results"].append(record)
            history["days"][key] = record
            atomic_write(manifest, json.dumps(history, ensure_ascii=False, indent=2) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--limit-days", type=int, default=1)
    parser.add_argument("--max-pages", type=int, default=50)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--execute", action="store_true")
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

"""Download one completed 09:00–09:00 Stock board window."""
import argparse
import json
import re
import time
from datetime import datetime, timedelta
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from daily_common import ROOT, TAIPEI, atomic_write, report_day

INDEX = "https://www.ptt.cc/bbs/Stock/index.html"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def fetch(session, url):
    for attempt in range(3):
        time.sleep(0.1 if not attempt else 2 ** attempt)
        try:
            response = session.get(url, timeout=(5, 15))
            if response.status_code in (404, 410) and "/M." in url:
                print(f"Removed article: {url}")
                return None
            response.raise_for_status()
            soup = BeautifulSoup(response.content, "html.parser", from_encoding="utf-8")
            if soup.title and "Service Temporarily" in soup.title.get_text():
                raise requests.RequestException(f"Busy: {url}")
            return soup
        except requests.RequestException as error:
            if attempt == 2 or (error.response is not None and
                                error.response.status_code not in (408, 429, 500, 502, 503, 504)):
                raise
            print(f"Retrying {url}")


def parse_date(value):
    _, month, day, clock, year = value.split()
    hour, minute, second = map(int, clock.split(":"))
    return datetime(int(year), MONTHS.index(month) + 1, int(day),
                    hour, minute, second, tzinfo=TAIPEI)


def parse_article(soup, number, url, start, end):
    main = soup.select_one("#main-content")
    if main is None:
        raise ValueError(f"Missing article: {url}")
    meta = [tag.get_text() for tag in main.select(".article-meta-value")]
    if len(meta) < 4:
        raise ValueError(f"Missing metadata: {url}")
    title, date = meta[2:4]
    if not start <= parse_date(date) < end:
        return None
    # Keep quoted comments inside replies, before the PTT footer.
    body = main.get_text().partition(date)[2]
    body, separator, _ = body.partition("※ 發信站: 批踢踢實業坊")
    messages = {}
    counts = dict(g=0, b=0, n=0)
    for push in main.select("div.push"):
        fields = [push.find(class_="push-" + name)
                  for name in ("tag", "content", "ipdatetime")]
        if all(fields):
            tag, content, stamp = [field.get_text() for field in fields]
            when = re.search(r"\b\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}\b", stamp)
            counts[{"推": "g", "噓": "b"}.get(tag.strip(), "n")] += 1
            messages[len(messages) + 1] = {
                "狀態": tag, "留言內容": content.removeprefix(":"),
                "留言時間": when.group() if when else ""
            }
        else:
            print(f"Incomplete comment: {url}")
        if not separator:
            push.decompose()
    counts["all"] = len(messages)
    if not separator:
        body = main.get_text().partition(date)[2]
    return {"source_url": url, "source_type": "daily_capture",
            "fetched_at": datetime.now(TAIPEI).isoformat(timespec="seconds"),
            "a_ID": number, "c_標題": title, "d_日期": date,
            "f_內文": body.replace("\n", "  "), "g_推文": messages, "h_推文總數": counts}


def crawl(day, get, max_pages=80):
    end = datetime(day.year, day.month, day.day, 9, tzinfo=TAIPEI)
    start = end - timedelta(days=1)
    seen = set()
    articles = []
    page = INDEX
    for index in range(1, max_pages + 1):
        soup = get(page)
        entries = soup.select(".r-list-container > div")
        if not soup.select_one(".r-ent"):
            raise ValueError(f"Invalid index: {page}")
        pinned = False
        regular_times = []
        for entry in entries:
            if "r-list-sep" in entry.get("class", []):
                pinned = True
            link = entry.select_one(".title a[href]")
            if not link:
                continue
            url = urljoin(INDEX, link["href"])
            # PTT IDs approximate publication time. Keep a margin for clock differences.
            match = re.search(r"/M\.(\d{10})\.", url)
            approx = datetime.fromtimestamp(int(match[1]), TAIPEI) if match else None
            if not pinned:
                regular_times.append(approx)
            if url in seen:
                continue
            seen.add(url)
            if approx and not start - timedelta(hours=1) <= approx < end + timedelta(hours=1):
                continue
            article = get(url)
            if article is None:
                continue
            item = parse_article(article, len(articles) + 1, url, start, end)
            if item:
                articles.append(item)
        print(f"Page {index}: {len(articles)} articles")
        # Only stop after a complete older page. Pinned posts do not count.
        if regular_times and all(t and t < start - timedelta(hours=1) for t in regular_times):
            return articles
        previous = next((a for a in soup.select(".btn.wide[href]") if "上頁" in a.text), None)
        if previous is None:
            raise ValueError(f"Missing previous page: {page}")
        page = urljoin(INDEX, previous["href"])
    raise RuntimeError("Page limit reached before covering the window. Increase --max-pages.")


def main(day, root=ROOT, max_pages=80):
    started = time.perf_counter()
    with requests.Session() as session:
        articles = crawl(day, lambda url: fetch(session, url), max_pages)
    if not articles:
        raise RuntimeError("No articles found. Existing data preserved.")
    path = root / "data" / f"{day:%Y%m%d}.json"
    atomic_write(path, json.dumps(articles, ensure_ascii=False, indent=2))
    print(f"Saved {path} in {time.perf_counter() - started:.2f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-pages", type=int, default=80)
    parser.add_argument("--score", action="store_true")
    args = parser.parse_args()
    day = report_day()
    main(day, max_pages=args.max_pages)
    if args.score:
        import calulate_sentiment_scores
        calulate_sentiment_scores.main(day)


"""Offline, aggregate-only audit of the local PTT archive."""
import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from daily_common import ROOT, atomic_write
from watch_data import parse_date, read_articles


MIN_BODY = 40
MAX_MISSING = 3660
PTT_TIME = re.compile(r"[A-Za-z]{3}\s+[A-Za-z]{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4}")
FOOTER = re.compile(r"※\s*(?:發信站|文章網址|編輯)\s*[:：]")
URL = re.compile(r"https?://[^\s<>]+", re.I)


def _digest(body):
    if not isinstance(body, str):
        return None
    body = body.lstrip()
    if body.startswith("作者"):
        stamp = PTT_TIME.search(body, 0, 1024)
        if stamp and all(label in body[:stamp.start()] for label in ("標題", "時間")):
            body = body[stamp.end():]
    body = FOOTER.split(body, maxsplit=1)[0]
    normalized = "".join(URL.sub("", body).split())
    if len(normalized) >= MIN_BODY:
        try:
            return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        except UnicodeEncodeError:
            # JSON can contain unpaired UTF-16 surrogates.
            return None
    return None


def _read(path):
    issues = []
    try:
        rows = read_articles(path, issues)
        if not issues:
            return rows, None
        if not rows:
            text = path.read_text(encoding="utf-8-sig").strip()
            if not text or re.fullmatch(r"\[\s*\]", text):
                return [], "empty_files"
        return rows, "broken_files"
    except (OSError, ValueError, RecursionError, OverflowError):
        return [], "broken_files"


def _last_run(path):
    """Expose counts only. Stage names and exception text are untrusted."""
    summary = dict(status="invalid", stages=0, failed=0)
    try:
        steps = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        summary["status"] = "missing"
        return summary
    except (OSError, ValueError, RecursionError, OverflowError):
        return summary
    if not isinstance(steps, list) or not steps:
        return summary
    for step in steps:
        if not isinstance(step, dict) or not all(
            isinstance(step.get(field), str) and step[field].strip() for field in ("stage", "result")
        ):
            return summary
    failed = sum(step["result"] != "ok" for step in steps)
    return dict(status="failed" if failed else "ok", stages=len(steps), failed=failed)


def _calendar(days):
    if not days:
        return dict(start=None, end=None, calendar_days=0, missing_count=0, missing_dates=[])
    missing = []
    for left, right in zip(days, days[1:]):
        gap = min(MAX_MISSING - len(missing), (right - left).days - 1)
        missing.extend((left + timedelta(days=i+1)).isoformat() for i in range(gap))
        if len(missing) == MAX_MISSING:
            break
    span = (days[-1] - days[0]).days + 1
    return dict(start=days[0].isoformat(), end=days[-1].isoformat(), calendar_days=span,
                missing_count=span-len(days), missing_dates=missing)


def build_report(root: Path) -> dict:
    """Scan data/YYYYMMDD.json without writing or publishing anything.

    files, start, end, calendar_days and missing_count describe valid file dates
    inclusive of empty/broken files. missing_dates lists at most MAX_MISSING gaps.
    Dates use ISO format. observed_dates comes from article timestamps with the
    Taipei 09:00 cutoff. invalid_filenames, broken_files and empty_files list
    numeric filenames only. articles and comments count recovered raw records
    before date filtering or deduplication. invalid_dates counts article errors.
    duplicate_groups contains only sha256 and count for repeated normalized
    bodies of at least MIN_BODY characters. duplicate_excess excludes each first
    occurrence. last_run summarizes status, stages and failed stage count from
    watch_cache/last_run.json. warnings contains aggregate diagnostic strings.
    """
    days, observed, hashes = [], set(), Counter()
    report = dict(broken_files=[], empty_files=[], invalid_filenames=[])
    articles = comments = invalid_dates = 0
    for path in sorted((Path(root) / "data").glob("[0-9]" * 8 + ".json")):
        if not path.is_file():
            continue
        try:
            days.append(date(int(path.stem[:4]), int(path.stem[4:6]), int(path.stem[6:])))
        except ValueError:
            report["invalid_filenames"].append(path.name)
            continue
        rows, problem = _read(path)
        if problem:
            report[problem].append(path.name)
        articles += len(rows)
        for row in rows:
            try:
                observed.add((parse_date(row.get("d_日期")) + timedelta(hours=15)).date().isoformat())
            except (AttributeError, ValueError, TypeError, OverflowError):
                invalid_dates += 1
            messages = row.get("g_推文")
            if isinstance(messages, dict):
                comments += sum(isinstance(m, dict) for m in messages.values())
            key = _digest(row.get("f_內文"))
            if key:
                hashes[key] += 1

    groups = [dict(sha256=key, count=n) for key, n in hashes.most_common() if n > 1]
    run = _last_run(Path(root) / "watch_cache" / "last_run.json")
    report.update(_calendar(days), files=len(days), observed_dates=sorted(observed),
                  articles=articles, comments=comments, invalid_dates=invalid_dates,
                  duplicate_groups=groups, duplicate_excess=sum(g["count"]-1 for g in groups),
                  last_run=run)
    warnings = []
    if not days:
        warnings.append("沒有有效日期的資料檔。")
    if report["missing_count"]:
        warnings.append(f"日曆區間內有 {report['missing_count']} 天缺檔，無法據此判定缺文。")
    for field, label in (("invalid_filenames", "檔名日期無效"), ("broken_files", "格式異常或讀取失敗"),
                         ("empty_files", "空檔")):
        if report[field]:
            warnings.append(f"{label}共 {len(report[field])} 檔。")
    if invalid_dates:
        warnings.append(f"{invalid_dates} 篇文章日期無效，未計入觀察日。")
    if groups:
        warnings.append(f"正規化正文相同的文章有 {len(groups)} 組，扣除各組首篇共 {report['duplicate_excess']} 篇。")
    if run["status"] != "ok":
        warnings.append({"failed": "上次執行有步驟失敗。", "missing": "找不到上次執行紀錄。",
                         "invalid": "上次執行紀錄格式異常。"}[run["status"]])
    report["warnings"] = warnings
    return report


def markdown(report):
    run = report["last_run"]
    interval = f"{report['start']} 至 {report['end']}" if report["files"] else "無有效檔名"
    lines = [
        "# PTT 資料品質報告", "",
        f"- 檔名範圍 {interval}，共 {report['calendar_days']} 個日曆日、{report['files']} 個檔案。",
        f"- 依台北時間上午 9 時切分，共 {len(report['observed_dates'])} 個有文章的觀察日。",
        f"- 讀得 {report['articles']} 篇文章、{report['comments']} 則留言，含可還原及日期無效的文章，尚未去重。",
        f"- 正文移除 PTT 標頭、頁尾、網址和空白，至少 {MIN_BODY} 字才比對 SHA-256。相同正文共 {len(report['duplicate_groups'])} 組。",
        f"- 上次執行狀態為 {run['status']}，已記錄 {run['stages']} 個步驟，其中 {run['failed']} 個失敗。",
        "", "## 檢查結果", "",
    ]
    lines.extend("- " + message for message in report["warnings"] or ["未發現異常。"])
    for key, heading in (("invalid_filenames", "檔名日期無效"), ("broken_files", "格式異常或讀取失敗"),
                         ("empty_files", "空檔"), ("missing_dates", "缺少檔案的日期")):
        if report[key]:
            lines.extend(["", "## " + heading, "", "、".join(report[key])])
    if report["missing_count"] > len(report["missing_dates"]):
        lines.extend(["", f"缺檔日期僅列出最早的 {MAX_MISSING} 天。"])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    root = parser.parse_args().root
    report = build_report(root)
    cache = root / "watch_cache"
    atomic_write(cache / "quality_report.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    atomic_write(cache / "quality_report.md", markdown(report))
    print(f"Files {report['files']}, articles {report['articles']}, warnings {len(report['warnings'])}")


if __name__ == "__main__":
    main()

"""Paired TAIFEX TXO/TX daily quotes. Offline unless --update is specified."""

import argparse
import csv
from datetime import date, datetime
import hashlib
from io import StringIO
import json
import math
from pathlib import Path
import re
import time

import requests

from crawler_automation import _exclusive
from daily_common import ROOT, TAIPEI, atomic_write
from skew_math import compute_skew
import total_return

FIRST_DAY = '2025-12-08'  # First TAIFEX daily file with planned option expiries.
URLS = {
    'TXO': 'https://www.taifex.com.tw/cht/3/dlOptDataDown',
    'TX': 'https://www.taifex.com.tw/cht/3/dlFutDataDown',
}
OPTION_HEADER = tuple((
    '交易日期,契約,到期月份(週別),履約價,買賣權,開盤價,最高價,最低價,收盤價,成交量,結算價,'
    '未沖銷契約數,最後最佳買價,最後最佳賣價,歷史最高價,歷史最低價,是否因訊息面暫停交易,'
    '交易時段,漲跌價,漲跌%,契約到期日'
).split(','))
FUTURE_HEADER = tuple((
    '交易日期,契約,到期月份(週別),開盤價,最高價,最低價,收盤價,漲跌價,漲跌%,成交量,結算價,'
    '未沖銷契約數,最後最佳買價,最後最佳賣價,歷史最高價,歷史最低價,是否因訊息面暫停交易,'
    '交易時段,價差對單式委託成交量'
).split(','))
FUTURE_FIELDS = {'day', 'month', 'bid', 'ask', 'volume', 'open_interest'}
OPTION_FIELDS = FUTURE_FIELDS | {'kind', 'strike', 'expiry'}
ERRORS = {
    'ConnectionError', 'ConnectTimeout', 'Timeout', 'ReadTimeout', 'SSLError',
    'ProxyError', 'HTTPError', 'RequestException', 'ValueError', 'TypeError',
    'RuntimeError', 'TimeoutError', 'OSError', 'PermissionError', 'FetchError',
}


def _day(day):
    if type(day) is date:
        day = day.isoformat()
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day or day < FIRST_DAY:
        raise ValueError('Invalid TAIFEX trading date')
    return day


def _number(text, *, count=False):
    if text in ('', '-'):
        return None
    pattern = r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)'
    if not re.fullmatch(pattern if count else pattern + r'(?:\.[0-9]+)?', text):
        raise ValueError('Invalid TAIFEX number')
    text = text.replace(',', '')
    return int(text) if count else float(text)


def _check_quotes(rows, day, options):
    """Use identical field, type and cross-row checks for downloads and disk reads."""
    if not isinstance(rows, list) or not rows:
        raise ValueError('Missing monthly quotes')
    fields = OPTION_FIELDS if options else FUTURE_FIELDS
    seen, expiries = set(), {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != fields or row['day'] != day:
            raise ValueError('Invalid quote schema or date')
        month = row['month']
        if (not isinstance(month, str) or not re.fullmatch(r'[0-9]{4}(0[1-9]|1[0-2])', month)
                or month < day[:7].replace('-', '')):
            raise ValueError('Invalid contract month')
        for key in ('bid', 'ask'):
            value = row[key]
            if value is not None and (type(value) is not float or not 0 <= value < math.inf):
                raise ValueError('Invalid quote')
        for key in ('volume', 'open_interest'):
            value = row[key]
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError('Invalid contract count')
        if options:
            expiry, strike = _day(row['expiry']), row['strike']
            if (expiry < day or expiry[:7].replace('-', '') != month
                    or expiries.setdefault(month, expiry) != expiry):
                raise ValueError('Invalid or inconsistent planned expiry')
            if row['kind'] not in ('C', 'P') or type(strike) is not float or not 0 < strike < math.inf:
                raise ValueError('Invalid option type or strike')
        key = (month, row.get('kind'), row.get('strike'))
        if key in seen:
            raise ValueError('Duplicate monthly quote')
        seen.add(key)
    return rows


def _parse(raw, day, product):
    day = _day(day)
    if not isinstance(raw, bytes):
        raise ValueError('Expected a TAIFEX CSV byte string')
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp950')
    options = product == 'TXO'
    fields = OPTION_HEADER if options else FUTURE_HEADER
    width = len(fields)
    rows = []
    try:
        reader = csv.reader(StringIO(text, newline=''), strict=True)
        header = [s.strip() for s in next(reader, [])]
        # TAIFEX may append an empty cell to the header, the data, or both.
        if tuple(header[:width]) != fields or any(header[width:]):
            raise ValueError('Unexpected TAIFEX header')
        for cells in reader:
            cells = [s.strip() for s in cells]
            if not any(cells):
                continue
            if len(cells) < width or any(cells[width:]) or cells[0] != day.replace('-', '/'):
                raise ValueError('Unexpected TAIFEX row width or trading date')
            row = dict(zip(fields, cells[:width], strict=True))
            if row['契約'] != product or row['交易時段'] == '盤後':
                continue
            if row['交易時段'] != '一般':
                raise ValueError('Unrecognized TAIFEX session')
            month = row['到期月份(週別)']
            if re.fullmatch(r'[0-9]{6}(?:[FW][1-5]|/[0-9]{6})', month):
                continue
            # Other malformed month labels must fail validation, not shrink the chain.
            quote = dict(day=day, month=month, bid=_number(row['最後最佳買價']),
                         ask=_number(row['最後最佳賣價']), volume=_number(row['成交量'], count=True),
                         open_interest=_number(row['未沖銷契約數'], count=True))
            if row['是否因訊息面暫停交易'].upper() not in ('', '否', 'N', '0'):
                # Keep the contract for expiry selection, never price it on stale quotes.
                quote['bid'] = quote['ask'] = None
            if options:
                expiry = row['契約到期日']
                if not re.fullmatch(r'[0-9]{8}', expiry):
                    raise ValueError('Missing or invalid planned expiry')
                kind = {'買權': 'C', '賣權': 'P'}.get(row['買賣權'], row['買賣權'])
                quote.update(kind=kind, strike=_number(row['履約價']),
                             expiry=f'{expiry[:4]}-{expiry[4:6]}-{expiry[6:]}')
            rows.append(quote)
    except csv.Error as exc:
        raise ValueError('Malformed TAIFEX CSV') from exc
    return _check_quotes(rows, day, options)


def parse_options(raw, day):
    """Extract regular-session TXO monthly options for one requested trading day."""
    return _parse(raw, day, 'TXO')


def parse_futures(raw, day):
    """Extract regular-session TX monthly futures. The file has no expiry field."""
    return _parse(raw, day, 'TX')


def _fetch(commodity, day):
    query = _day(day).replace('-', '/')
    params = dict(down_type='1', commodity_id=commodity, queryStartDate=query, queryEndDate=query)
    response = requests.get(URLS[commodity], params=params, timeout=(5, 25), allow_redirects=False)
    if response.status_code != 200:
        raise requests.HTTPError('Unexpected TAIFEX status')
    # The exchange also labels valid MS950 CSV responses as text/html.
    return response.content


def _digest(record):
    text = json.dumps(record, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return hashlib.sha256(text.encode()).hexdigest()


def _record(day, fetch, now):
    txo = fetch('TXO', day)
    options = parse_options(txo, day)
    tx = fetch('TX', day)
    futures = parse_futures(tx, day)
    stamp = total_return._clock(now).isoformat(timespec='seconds')
    record = dict(schema_version=1, day=day, fetched_at=stamp, options=options, futures=futures,
                  sha256={'TXO': hashlib.sha256(txo).hexdigest(), 'TX': hashlib.sha256(tx).hexdigest()})
    record['sha256']['record'] = _digest(record)
    return record


def _report(record, day, current):
    if (not isinstance(record, dict)
            or record.keys() != {'schema_version', 'day', 'fetched_at', 'options', 'futures', 'sha256'}
            or type(record['schema_version']) is not int or record['schema_version'] != 1
            or record['day'] != day):
        raise ValueError('Invalid TAIFEX cache schema')
    hashes = record['sha256']
    if (not isinstance(hashes, dict) or hashes.keys() != {'TXO', 'TX', 'record'}
            or not all(isinstance(v, str) and re.fullmatch('[0-9a-f]{64}', v) for v in hashes.values())
            or hashes['record'] != _digest({**record, 'sha256': {k: hashes[k] for k in URLS}})):
        raise ValueError('Invalid TAIFEX cache digest')
    stamp = datetime.fromisoformat(record['fetched_at'])
    if (stamp.tzinfo != TAIPEI or stamp.isoformat(timespec='seconds') != record['fetched_at']
            or stamp > current or day > total_return._cutoff(stamp)):
        raise ValueError('Invalid TAIFEX fetch time')
    options = _check_quotes(record['options'], day, True)
    futures = _check_quotes(record['futures'], day, False)
    # Never ingest cached model outputs. Apply the current model to verified quotes.
    return {**compute_skew(options, futures, day), 'fetched_at': record['fetched_at']}


def _read(root, days, current):
    if type(days) is not int or days < 1:
        raise ValueError('days must be a positive integer')
    raw = total_return.read_price_calendar(root, now=current)
    market = [day for day in raw['prices'] if day >= FIRST_DAY][-days:]
    folder = Path(root) / 'watch_cache' / 'option_skew'
    reports, invalid = {}, set()
    for day in market:
        try:
            record = total_return._json((folder / (day + '.json')).read_bytes())
            reports[day] = _report(record, day, current)
        except FileNotFoundError:
            continue
        except (OSError, TypeError, ValueError, OverflowError, RecursionError):
            invalid.add(day)
    try:
        failures = total_return._json((folder / 'state.json').read_bytes())
        if not isinstance(failures, dict):
            raise ValueError('Invalid TAIFEX failure state')
        for day, error in failures.items():
            _day(day)
            if day>total_return._cutoff(current):
                raise ValueError('Invalid future failure day')
            if not isinstance(error, str) or error not in ERRORS:
                raise ValueError('Invalid error code')
    except FileNotFoundError:
        failures = {}
    except (OSError, ValueError):
        failures = None
    return market, reports, invalid, len(raw['invalid_months']), failures


def _summary(market, reports, invalid, invalid_months, failures):
    failed = {k: v for k, v in (failures or {}).items() if k in market and k not in reports}
    if invalid or invalid_months or failures is None:
        error = 'InvalidCache'
    else:
        error = failed.get(max(failed, default=None))
    coverage = dict(
        market_days=len(market), cached_days=len(reports), missing_days=len(market) - len(reports),
        ok_days=sum(r['status'] == 'ok' for r in reports.values()),
        insufficient_days=sum(r['status'] == 'insufficient' for r in reports.values()),
        invalid_days=len(invalid), failed_days=len(failed), invalid_months=invalid_months,
    )
    if error:
        status = 'error'
    elif not market:
        status = 'empty'
    elif coverage['missing_days']:
        status = 'partial'
    else:
        status = 'ok'
    updated = max((r['fetched_at'] for r in reports.values()), default=None)
    return dict(schema_version=1, days=dict(sorted(reports.items())), coverage=coverage,
                source=dict(status=status, updated_at=updated, error=error))


def load(root=ROOT, *, days=20, now=None):
    """Recompute a recent window of closed, calendar-matched days, strictly offline."""
    return _summary(*_read(root, days, total_return._clock(now)))


def update(root=ROOT, days=20, max_days=2, *, now=None, get=None, sleep=None):
    """Download newest missing daily pairs. Inject get(product, iso_day) -> bytes for tests."""
    if type(max_days) is not int or not 0 <= max_days <= 5:
        raise ValueError('max_days must be an integer between 0 and 5')
    current = total_return._clock(now)
    folder = Path(root) / 'watch_cache' / 'option_skew'
    get = _fetch if get is None else get
    sleep = time.sleep if sleep is None else sleep
    requested = False

    def fetch(product, day):
        nonlocal requested
        if requested:
            sleep(1.1)
        requested = True
        return get(product, day)

    with _exclusive(folder / 'update.lock') as locked:
        if not locked:
            result = load(root, days=days, now=current)
            result['source']['status'] = 'busy'
            return result
        market, reports, invalid, bad_months, failures = _read(root, days, current)
        if bad_months or failures is None:
            return _summary(market, reports, invalid, bad_months, failures)
        due = [d for d in reversed(market) if d not in reports and d not in invalid][:max_days]
        for day in due:
            try:
                record = _record(day, fetch, now)
                report = _report(record, day, total_return._clock(now))
                atomic_write(folder / (day + '.json'), json.dumps(record, allow_nan=False, separators=(',', ':')))
            except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError, OverflowError) as exc:
                name = type(exc).__name__
                failures[day] = name if name in ERRORS else 'FetchError'
            else:
                reports[day] = report
                failures.pop(day, None)
        if due:
            atomic_write(folder / 'state.json', json.dumps(failures, sort_keys=True))
        return _summary(market, reports, invalid, bad_months, failures)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--update', action='store_true', help='Fetch missing TXO/TX daily pairs')
    parser.add_argument('--days', type=int, default=20, help='Number of local trading days')
    parser.add_argument('--max-days', type=int, default=2, help='Attempt at most this many days (0-5)')
    args = parser.parse_args()
    result = update(days=args.days, max_days=args.max_days) if args.update else load(days=args.days)
    print(json.dumps({k: result[k] for k in ('source', 'coverage')}, indent=2))
    raise SystemExit(int(result['source']['status'] in ('error', 'busy')))

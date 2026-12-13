"""TWSE MFI94U daily TAIEX total-return levels, separate from price and volume."""

import argparse
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
import re
import time

import requests

from crawler_automation import _exclusive
from daily_common import ROOT, TAIPEI, atomic_write


URL = 'https://www.twse.com.tw/rwd/zh/TAIEX/MFI94U'
INDEX = '發行量加權股價報酬指數'
MONTH_FILES = '[0-9]' * 6 + '.json'
ERRORS = {
    'ConnectionError', 'ConnectTimeout', 'Timeout', 'ReadTimeout', 'SSLError',
    'ProxyError', 'HTTPError', 'RequestException', 'JSONDecodeError', 'ValueError',
    'RuntimeError', 'TypeError', 'TimeoutError', 'OSError', 'PermissionError',
    'FetchError', 'InvalidCache',
}


def _first(month):
    if not isinstance(month, str) or not re.fullmatch('[0-9]{6}', month):
        raise ValueError('Invalid month')
    return date(int(month[:4]), int(month[4:]), 1)


def _compact(text):
    return ''.join(text.split()) if isinstance(text, str) else ''


def _level(value):
    if type(value) not in (int, float) or not 0 < value < math.inf:
        raise ValueError('Invalid index level')
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError('Invalid index level') from exc


def _json(raw):
    # The default JSON decoder silently replaces repeated keys, including dates.
    def unique(pairs):
        obj = dict(pairs)
        if len(pairs) != len(obj):
            raise ValueError('Duplicate JSON key')
        return obj

    try:
        return json.loads(raw, object_pairs_hook=unique)
    except RecursionError as exc:
        raise ValueError('Invalid nested data') from exc


def parse_month(payload, month):
    """Require the official index, month, columns and a complete, unique row set."""
    first = _first(month)
    if (not isinstance(payload, dict) or payload.get('stat') != 'OK'
            or payload.get('date') != month + '01'):
        raise ValueError('Unexpected MFI94U response')
    year = first.year - 1911
    titles = {f'{year}年{m}月{INDEX}' for m in (str(first.month), month[4:])}
    fields = payload.get('fields')
    if (_compact(payload.get('title')) not in titles or not isinstance(fields, list)
            or [_compact(field) for field in fields] != ['日期', INDEX]):
        raise ValueError('Unexpected MFI94U title or columns')
    rows = payload.get('data')
    if (not isinstance(rows, list) or not rows or type(payload.get('total')) is not int
            or len(rows) != payload['total']):
        raise ValueError('Incomplete MFI94U response')

    series = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], str):
            raise ValueError('Unexpected MFI94U row')
        match = re.fullmatch(r'([0-9]{2,3})/([0-9]{2})/([0-9]{2})', row[0].strip())
        if not match:
            raise ValueError('Invalid ROC date')
        y, m, d = map(int, match.groups())
        day = date(y + 1911, m, d).isoformat()
        if (y, m) != (year, first.month) or day in series:
            raise ValueError('Unexpected or duplicate MFI94U date')
        value = row[1]
        if isinstance(value, str):
            if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?', value.strip()):
                raise ValueError('Malformed MFI94U index level')
            value = float(value.replace(',', ''))
        series[day] = _level(value)
    return dict(sorted(series.items()))


def _fetch(month):
    response = requests.get(URL, params={'date': month + '01', 'response': 'json'},
                            timeout=(5, 15), allow_redirects=False)
    if response.status_code != 200:
        raise requests.HTTPError('Unexpected MFI94U status')
    return _json(response.content)


def _clock(now):
    if now is None:
        return datetime.now(TAIPEI)
    return now.replace(tzinfo=TAIPEI) if now.tzinfo is None else now.astimezone(TAIPEI)


def _cutoff(now):
    return (now.date() - timedelta(days=int(now.hour < 16))).isoformat()


def _day(key, month):
    if (not isinstance(key, str) or date.fromisoformat(key).isoformat() != key
            or key[:7].replace('-', '') != month):
        raise ValueError('Invalid calendar day')
    return key


def _price_calendar(cache, cutoff):
    prices, invalid = {}, set()
    for path in cache.glob(MONTH_FILES):
        month = path.stem
        try:
            if _first(month).isoformat() > cutoff:
                continue
            rows = _json(path.read_bytes())
            if not isinstance(rows, dict) or not rows:
                raise ValueError('Invalid market data')
            closed = {}
            for day, row in rows.items():
                if _day(day, month) > cutoff:
                    continue
                if (not isinstance(row, list) or len(row) != 3
                        or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0
                               for v in row[1:])):
                    raise ValueError('Invalid market row')
                closed[day] = [_level(row[0]), row[1], row[2]]
            prices.update(closed)
        except (OSError, ValueError, OverflowError):
            invalid.add(month)
    return {'prices': dict(sorted(prices.items())), 'invalid_months': sorted(invalid)}


def read_price_calendar(root=ROOT, now=None):
    """Read complete, validated raw months. Research must check invalid_months first."""
    return _price_calendar(Path(root) / 'watch_cache', _cutoff(_clock(now)))


def _calendar(cache, cutoff):
    raw = _price_calendar(cache, cutoff)
    calendar = {}
    for day in raw['prices']:
        calendar.setdefault(day[:7].replace('-', ''), set()).add(day)
    return calendar, set(raw['invalid_months'])


def _read_month(path, now):
    data = _json(path.read_bytes())
    if (not isinstance(data, dict)
            or set(data) != {'schema_version', 'month', 'series', 'fetched_at'}
            or type(data['schema_version']) is not int or data['schema_version'] != 1
            or data['month'] != path.stem
            or not isinstance(data['series'], dict) or not data['series']):
        raise ValueError('Invalid MFI94U cache')
    stamp = datetime.fromisoformat(data['fetched_at'])
    if stamp.tzinfo is None or stamp > now:
        raise ValueError('Invalid MFI94U cache timestamp')
    stamp = stamp.astimezone(TAIPEI)
    series = {_day(day, path.stem): _level(value) for day, value in data['series'].items()}
    if max(series) > _cutoff(stamp):
        raise ValueError('Unclosed MFI94U date')
    return series, stamp


def _read(cache, now):
    calendar, invalid = _calendar(cache, _cutoff(now))
    folder = cache / 'total_return'
    months, failures = {}, {}
    for path in folder.glob(MONTH_FILES):
        if path.stem > now.strftime('%Y%m'):
            continue
        try:
            months[path.stem] = _read_month(path, now)
        except (OSError, TypeError, ValueError, OverflowError):
            invalid.add(path.stem)
    invalid_state = False
    try:
        state = _json((folder / 'state.json').read_bytes())
        if not isinstance(state, dict):
            raise ValueError('Invalid MFI94U state')
        for month, error in state.items():
            _first(month)
            if not isinstance(error, str) or error not in ERRORS:
                raise ValueError('Invalid MFI94U error')
        failures = {m: e for m, e in state.items() if m in calendar}
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        invalid_state = True
    return calendar, months, invalid, failures, invalid_state


def _summary(calendar, months, invalid, failures, invalid_state=False):
    series = {day: level for m in sorted(months) for day, level in sorted(months[m][0].items())}
    market = set().union(*calendar.values())
    pending = sum(not days.issubset(series) for days in calendar.values())
    coverage = dict(market_days=len(market), matched_days=len(market.intersection(series)),
                    missing_days=len(market - series.keys()), extra_days=len(series.keys() - market),
                    market_months=len(calendar), cached_months=len(months), pending_months=pending,
                    invalid_months=len(invalid), failed_months=len(failures))
    updated = max((stamp for _, stamp in months.values()), default=None)
    error = 'InvalidCache' if invalid or invalid_state else failures.get(max(failures, default=None))
    if error:
        status = 'error'
    elif not market:
        status = 'empty'
    elif pending or coverage['extra_days']:
        status = 'partial'
    else:
        status = 'ok'
    source = dict(status=status, updated_at=updated.isoformat(timespec='seconds') if updated else None,
                  error=error)
    return dict(schema_version=1, series=series, source=source, coverage=coverage)


def load(root=ROOT, *, now=None):
    """Read only validated levels and recompute coverage against the local TAIEX calendar."""
    return _summary(*_read(Path(root) / 'watch_cache', _clock(now)))


def update(root=ROOT, max_months=4, *, now=None, get=None, sleep=None):
    """Refresh eligible monthly reports under a single writer lock."""
    if type(max_months) is not int or not 0 <= max_months <= 36:
        raise ValueError('max_months must be an integer between 0 and 36')
    current = _clock(now)
    cutoff = _cutoff(current)
    previous = (current.date().replace(day=1) - timedelta(days=1)).strftime('%Y%m')
    cache = Path(root) / 'watch_cache'
    folder = cache / 'total_return'
    get = get if get is not None else _fetch
    sleep = sleep if sleep is not None else time.sleep
    with _exclusive(folder / 'update.lock') as locked:
        if not locked:
            result = load(root, now=current)
            result['source']['status'] = 'busy'
            return result
        calendar, months, invalid, failures, invalid_state = _read(cache, current)
        if invalid_state:
            # A corrupt file might contain pending failures. Don't erase their evidence.
            return _summary(calendar, months, invalid, failures, invalid_state)
        due = []
        for month in sorted(calendar, reverse=True):
            prior, stamp = months.get(month, ({}, None))
            if (month in failures or not calendar[month].issubset(prior)
                    or (month >= previous and stamp.date() != current.date())):
                due.append(month)
        for i, month in enumerate(due[:max_months]):
            if i:
                sleep(1.1)
            try:
                rows = parse_month(get(month), month)
                fresh = {day: value for day, value in rows.items() if day <= cutoff}
                if (not calendar[month].intersection(fresh)
                        or (month in months and not months[month][0].keys() <= fresh.keys())):
                    raise ValueError('Missing previously observed or requested MFI94U dates')
                stamp = _clock(now).replace(microsecond=0)
                record = dict(schema_version=1, month=month, series=fresh, fetched_at=stamp.isoformat())
                atomic_write(folder / (month + '.json'), json.dumps(record, allow_nan=False))
            except (requests.RequestException, OSError, ValueError, TypeError, RuntimeError) as exc:
                name = type(exc).__name__
                failures[month] = name if name in ERRORS else 'FetchError'
            else:
                months[month] = fresh, stamp
                invalid.discard(month)
                failures.pop(month, None)
        if due and max_months:
            atomic_write(folder / 'state.json', json.dumps(failures, sort_keys=True))
        return _summary(calendar, months, invalid, failures)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--update', action='store_true', help='Fetch missing monthly reports')
    parser.add_argument('--max-months', type=int, default=4)
    args = parser.parse_args()
    result = update(max_months=args.max_months) if args.update else load()
    print(json.dumps({key: result[key] for key in ('source', 'coverage')}, indent=2))
    raise SystemExit(int(result['source']['status'] in ('error', 'busy')))

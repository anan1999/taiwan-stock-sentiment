"""TAIFEX TX foreign institutional open interest, in contracts."""
import argparse
import csv
import json
import re
import time
from datetime import date, datetime, timedelta

import requests

from daily_common import TAIPEI, atomic_write
from market_watch import CACHE

PATH = CACHE / 'futures.json'
URL = 'https://www.taifex.com.tw/cht/3/futContractsDateDown'
COLUMNS = ('日期', '商品名稱', '身份別', '多方未平倉口數', '空方未平倉口數', '多空未平倉口數淨額')


def _contracts(value):
    if not re.fullmatch(r'[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', value):
        raise ValueError('Invalid TX contract count')
    return int(value.replace(',', ''))


def _parse_range(raw, first, last):
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp950')
    rows = csv.reader(text.splitlines())
    header = [v.strip() for v in next(rows, [])]
    if any(header.count(name) != 1 for name in COLUMNS):
        raise ValueError('Unexpected TAIFEX futures CSV header')
    indices = [header.index(name) for name in COLUMNS]
    result = {}
    for row in rows:
        if not row:
            continue
        if len(row) != len(header):
            raise ValueError('Incomplete TAIFEX futures CSV row')
        stamp, product, identity, long, short, net = (row[i].strip() for i in indices)
        if (product, identity) != ('臺股期貨', '外資及陸資'):
            continue
        day = datetime.strptime(stamp, '%Y/%m/%d').date()
        if not first <= day <= last or day in result:
            raise ValueError('Unexpected or duplicate TX date ' + stamp)
        long, short, net = map(_contracts, (long, short, net))
        if min(long, short) < 0 or long - short != net:
            raise ValueError('Invalid TX open interest ' + stamp)
        result[day] = {'long': long, 'short': short, 'net': net}
    if not result:
        raise ValueError('Missing TX foreign open interest')
    return result


def parse_futures(raw: bytes, day: date) -> dict:
    """Validate the single-day official CSV and return the TX foreign row."""
    return _parse_range(raw, day, day)[day]


def trading_days():
    now = datetime.now(TAIPEI)
    cutoff = now.date() - timedelta(days=int(now.hour < 16))
    days = {date.fromisoformat(key) for path in CACHE.glob('[0-9]' * 6 + '.json')
            for key in json.loads(path.read_bytes())}
    dates = sorted(day for day in days if day <= cutoff)
    if not dates:
        raise ValueError('Missing TWSE trading calendar')
    return dates


def _missing_batches(dates, cache):
    pending = []
    for day in reversed(dates):
        cached = day.isoformat() in cache
        if pending and (cached or (pending[0] - day).days >= 30):
            yield pending
            pending = []
        if not cached:
            pending.append(day)
    if pending:
        yield pending


def update(days=None):
    """Fill missing dates, defaulting to the latest 20 local TWSE sessions."""
    dates = trading_days()[-20:] if days is None else sorted(set(days))
    cache = json.loads(PATH.read_bytes()) if PATH.exists() else {}
    failures = 0
    for i, batch in enumerate(_missing_batches(dates, cache)):
        if i:
            time.sleep(1)
        first, last = batch[-1], batch[0]
        try:
            response = requests.get(URL, params={
                'queryStartDate': first.strftime('%Y/%m/%d'),
                'queryEndDate': last.strftime('%Y/%m/%d'),
                'commodityId': 'TXF',
            }, timeout=(5, 15))
            response.raise_for_status()
            rows = _parse_range(response.content, first, last)
            fresh = {day.isoformat(): rows[day] for day in batch if day in rows}
            if not fresh:
                raise ValueError('No requested TX dates in response')
            cache.update(fresh)
            atomic_write(PATH, json.dumps(cache, sort_keys=True, allow_nan=False))
            failures = 0
        except (requests.RequestException, ValueError, csv.Error) as exc:
            print('TX update failed:', first, last, exc)
            failures += 1
            if failures >= 3:
                break
    print('TX coverage', sum(day.isoformat() in cache for day in dates), '/', len(dates))
    return cache


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', action='store_true', help='Fill all local TWSE sessions')
    args = parser.parse_args()
    update(trading_days() if args.history else None)

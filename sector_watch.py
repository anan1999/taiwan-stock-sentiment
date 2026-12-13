"""Cache daily exchange-reported sector turnover for each market."""

import hashlib
import json
import re
import time
from datetime import date, datetime, time as clock_time
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path

import requests

from crawler_automation import _exclusive
from daily_common import ROOT, TAIPEI, atomic_write
from market_lens import INDUSTRIES


TWSE_URL = 'https://www.twse.com.tw/exchangeReport/MI_INDEX'
TPEX_URL = 'https://www.tpex.org.tw/www/zh-tw/afterTrading/sectRatio'
MARKETS = ('twse', 'tpex')
SECTORS = frozenset(INDUSTRIES.values())
TWSE_FIELDS = ('證券代號', '成交金額', '成交股數')
TPEX_FIELDS = ('類股名稱', '成交金額(元)', '成交比重(%)', '成交股數', '成交比重(%)')
TPEX_ALIASES = {'生技醫療': '生技醫療業', '農業科技': '農業科技業', '金融業': '金融保險'}
TPEX_CLASSIFICATION = 'tpex-sectRatio-v1'
TWSE_COVERAGE = (
    'matched_codes', 'issuer_codes', 'unmatched_securities', 'unmatched_amount',
    'unmatched_shares', 'raw_amount', 'raw_shares',
)
ERROR_TYPES = frozenset({
    'ConnectionError', 'ConnectTimeout', 'HTTPError', 'InvalidIssuerSnapshot',
    'JSONDecodeError', 'MissingTradingCalendar', 'OSError', 'ReadTimeout',
    'RequestException', 'SSLError', 'Timeout', 'ValueError',
})


def _now():
    return datetime.now(TAIPEI)


def get(url, **params):
    response = requests.get(url, params=params, timeout=(5, 25), allow_redirects=False)
    if response.is_redirect:
        raise requests.HTTPError('Unexpected exchange redirect')
    response.raise_for_status()
    return response.json()


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ValueError('Expected YYYY-MM-DD')
    return date.fromisoformat(value)


def _integer(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', value.strip()):
        return int(value.replace(',', ''))
    raise ValueError('Invalid turnover value')


def _fields(table):
    values = table.get('fields') if isinstance(table, dict) else None
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ValueError('Unexpected exchange fields')
    return tuple(value.strip() for value in values)


def _tables(payload, day, stat):
    expected_date = _day(day).strftime('%Y%m%d')
    if (not isinstance(payload, dict) or payload.get('stat') != stat
            or payload.get('date') != expected_date or not isinstance(payload.get('tables'), list)):
        raise ValueError('Unexpected exchange response or date')
    return payload['tables']


def _rows(table, field_count):
    rows = table.get('data')
    if (not isinstance(rows, list) or not rows
            or any(not isinstance(row, list) or len(row) != field_count for row in rows)):
        raise ValueError('Unexpected exchange rows')
    for key in ('total', 'totalCount'):
        if key in table and (type(table[key]) is not int or table[key] != len(rows)):
            raise ValueError('Unexpected exchange row count')
    return rows


def _record(day, sectors, coverage, classification_id):
    return {
        'day': day,
        'sectors': sectors,
        'total_amount': sum(row['amount'] for row in sectors.values()),
        'total_shares': sum(row['shares'] for row in sectors.values()),
        'coverage': coverage,
        'classification_id': classification_id,
    }


def _issuer_id(issuer_map):
    serialized = json.dumps(issuer_map, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    return 'twse:' + hashlib.sha256(serialized.encode('utf-8')).hexdigest()


def parse_twse(payload, day, issuer_map):
    """Aggregate the daily securities table using a current listed issuer snapshot."""
    if (not isinstance(issuer_map, dict) or not issuer_map
            or any(not isinstance(code, str) or not re.fullmatch(r'[0-9A-Z]+', code)
                   or not isinstance(sector, str) or sector not in SECTORS
                   for code, sector in issuer_map.items())):
        raise ValueError('Invalid TWSE issuer classifications')

    tables = []
    for table in _tables(payload, day, 'OK'):
        if table == {}:
            continue
        fields = _fields(table)
        if set(TWSE_FIELDS).issubset(fields):
            tables.append((table, fields))
    if len(tables) != 1:
        raise ValueError('Missing or duplicated TWSE security table')
    table, fields = tables[0]
    if any(fields.count(field) != 1 for field in TWSE_FIELDS):
        raise ValueError('Duplicated TWSE security field')
    code_at, amount_at, shares_at = (fields.index(field) for field in TWSE_FIELDS)

    coverage = dict.fromkeys(TWSE_COVERAGE, 0)
    coverage['issuer_codes'] = len(issuer_map)
    seen = set()
    sectors = {}
    for row in _rows(table, len(fields)):
        code = row[code_at].strip() if isinstance(row[code_at], str) else ''
        if not re.fullmatch(r'[0-9A-Z]+', code) or code in seen:
            raise ValueError('Invalid or duplicated TWSE security code')
        seen.add(code)
        amount = _integer(row[amount_at])
        shares = _integer(row[shares_at])
        coverage['raw_amount'] += amount
        coverage['raw_shares'] += shares
        if code not in issuer_map:
            coverage['unmatched_securities'] += 1
            coverage['unmatched_amount'] += amount
            coverage['unmatched_shares'] += shares
            continue
        sector = sectors.setdefault(issuer_map[code], {'amount': 0, 'shares': 0, 'stocks': 0})
        sector['amount'] += amount
        sector['shares'] += shares
        sector['stocks'] += 1
        coverage['matched_codes'] += 1
    if not sectors:
        raise ValueError('No matching TWSE listed issuers')
    return _record(day, sectors, coverage, _issuer_id(issuer_map))


def parse_tpex(payload, day):
    """Read the official TPEx sector table and verify the turnover percentages."""
    tables = _tables(payload, day, 'ok')
    if len(tables) != 1 or _fields(tables[0]) != TPEX_FIELDS:
        raise ValueError('Unexpected TPEx sector table')
    table = tables[0]
    trading_day = _day(day)
    roc_day = f'{trading_day.year - 1911}/{trading_day:%m/%d}'
    if 'date' in table and table['date'] != roc_day:
        raise ValueError('Unexpected TPEx sector table date')

    sectors = {}
    percentages = {}
    for name, amount, pct, shares, _ in _rows(table, len(TPEX_FIELDS)):
        name = name.strip() if isinstance(name, str) else ''
        name = TPEX_ALIASES.get(name, name)
        if name not in SECTORS or name in sectors:
            raise ValueError('Unknown or duplicated TPEx sector name')
        if type(pct) not in (int, float, str) or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', str(pct).strip()):
            raise ValueError('Invalid TPEx turnover percentage')
        percentages[name] = Decimal(str(pct).strip())
        if percentages[name] > 100:
            raise ValueError('Invalid TPEx turnover percentage')
        sectors[name] = {'amount': _integer(amount), 'shares': _integer(shares), 'stocks': None}

    record = _record(day, sectors, {'reported_sectors': len(sectors)}, TPEX_CLASSIFICATION)
    total = record['total_amount']
    for name, pct in percentages.items():
        expected = Decimal(sectors[name]['amount'] * 100) / total if total else 0
        if abs(pct - expected) > Decimal('0.1'):
            raise ValueError('TPEx turnover percentage does not match amounts')
    return record


def _read(path):
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(TAIPEI).isoformat(timespec='seconds')
    except (ValueError, OverflowError):
        pass
    return None


def _nonnegative(value):
    return type(value) is int and value >= 0


def _load_record(value, day, market):
    if not isinstance(value, dict) or value.get('day') != day:
        raise ValueError('Unexpected cached sector record')
    classification = value.get('classification_id')
    as_of = value.get('classification_as_of')
    if market == 'twse':
        if not isinstance(classification, str) or not re.fullmatch(r'twse:[a-f0-9]{64}', classification):
            raise ValueError('Unexpected cached TWSE classification')
        _day(as_of)
    elif classification != TPEX_CLASSIFICATION or as_of is not None:
        raise ValueError('Unexpected cached TPEx classification')
    fetched_at = _timestamp(value.get('fetched_at'))
    if fetched_at is None:
        raise ValueError('Invalid sector record timestamp')

    sectors = {}
    raw_sectors = value.get('sectors')
    if not isinstance(raw_sectors, dict) or not raw_sectors:
        raise ValueError('Missing cached sector rows')
    for name, row in raw_sectors.items():
        if name not in SECTORS or not isinstance(row, dict):
            raise ValueError('Unexpected cached sector label')
        amount, shares, stocks = (row.get(key) for key in ('amount', 'shares', 'stocks'))
        if not _nonnegative(amount) or not _nonnegative(shares):
            raise ValueError('Invalid cached turnover values')
        if (market == 'twse' and (not _nonnegative(stocks) or not stocks)) or (market == 'tpex' and stocks is not None):
            raise ValueError('Invalid cached sector count')
        sectors[name] = {'amount': amount, 'shares': shares, 'stocks': stocks}

    raw_coverage = value.get('coverage')
    if not isinstance(raw_coverage, dict):
        raise ValueError('Missing cached sector coverage')
    keys = TWSE_COVERAGE if market == 'twse' else ('reported_sectors',)
    coverage = {key: raw_coverage.get(key) for key in keys}
    if not all(_nonnegative(metric) for metric in coverage.values()):
        raise ValueError('Invalid cached sector coverage')
    record = _record(day, sectors, coverage, classification)
    for key in ('total_amount', 'total_shares'):
        if not _nonnegative(value.get(key)) or record[key] != value[key]:
            raise ValueError('Mismatched cached turnover totals')
    if market == 'twse':
        if (coverage['matched_codes'] != sum(row['stocks'] for row in sectors.values())
                or coverage['matched_codes'] > coverage['issuer_codes']
                or coverage['raw_amount'] != record['total_amount'] + coverage['unmatched_amount']
                or coverage['raw_shares'] != record['total_shares'] + coverage['unmatched_shares']
                or (not coverage['unmatched_securities'] and (coverage['unmatched_shares'] or coverage['unmatched_amount']))):
            raise ValueError('Mismatched cached TWSE coverage')
    elif coverage['reported_sectors'] != len(sectors):
        raise ValueError('Mismatched cached TPEx coverage')
    return dict(record, fetched_at=fetched_at, classification_as_of=as_of)


def load(root=ROOT):
    """Load only validated aggregate fields for the dashboard, independently by market and day."""
    saved = _read(Path(root) / 'watch_cache' / 'sectors.json')
    if type(saved.get('schema_version')) is not int or saved['schema_version'] != 1:
        saved = {}
    result = {'schema_version': 1, 'days': {}, 'sources': {}}
    days = saved.get('days')
    if isinstance(days, dict):
        for day, markets in days.items():
            if not isinstance(markets, dict):
                continue
            for market in MARKETS:
                if market not in markets:
                    continue
                try:
                    _day(day)
                    record = _load_record(markets[market], day, market)
                except ValueError:
                    continue
                result['days'].setdefault(day, {})[market] = record

    sources = saved.get('sources')
    for market in MARKETS:
        source = sources.get(market) if isinstance(sources, dict) else None
        source = source if isinstance(source, dict) else {}
        has_records = any(market in markets for markets in result['days'].values())
        status = source.get('status')
        error = source.get('error')
        result['sources'][market] = {
            'status': (status if status in ('ok', 'partial') else 'partial') if has_records else 'unavailable',
            'updated_at': _timestamp(source.get('updated_at')) if has_records else None,
            'error': error if isinstance(error, str) and error in ERROR_TYPES else None,
        }
    return result


def _issuer_snapshot(cache):
    snapshot = _read(cache / 'lens' / 'twse.json')
    codes, dates = snapshot.get('codes'), snapshot.get('source_dates')
    if (not isinstance(codes, dict) or not codes or not isinstance(dates, list) or not dates
            or any(not isinstance(code, str) or not re.fullmatch(r'[0-9A-Z]+', code)
                   or not isinstance(industry, str) or industry not in INDUSTRIES
                   for code, industry in codes.items())):
        raise ValueError('Invalid TWSE issuer snapshot')
    parsed = []
    for value in dates:
        if not isinstance(value, str) or not re.fullmatch(r'[0-9]{7,8}', value):
            raise ValueError('Invalid TWSE issuer snapshot date')
        year = int(value[:-4]) + (1911 if len(value) == 7 else 0)
        parsed.append(date(year, int(value[-4:-2]), int(value[-2:])))
    return {code: INDUSTRIES[industry] for code, industry in codes.items()}, max(parsed).isoformat()


def _trading_days(cache, now, limit):
    today = now.date()
    days = []
    for path in sorted(cache.glob('[0-9]' * 6 + '.json'), reverse=True):
        month_days = []
        for day, values in _read(path).items():
            try:
                trading_day = _day(day)
            except ValueError:
                continue
            if (trading_day.strftime('%Y%m') == path.stem and trading_day <= today
                    and (trading_day != today or now.time() >= clock_time(16))
                    and isinstance(values, list) and len(values) == 3
                    and type(values[0]) in (float, int) and 0 < values[0] < float('inf')
                    and all(_nonnegative(value) and value > 0 for value in values[1:])):
                month_days.append(day)
        days.extend(sorted(month_days, reverse=True))
        if len(days) >= limit:
            break
    return days[:limit]


def _source_error(exc):
    name = type(exc).__name__
    if name in ERROR_TYPES:
        return name
    return 'RequestException' if isinstance(exc, requests.RequestException) else 'OSError'


def update(root=ROOT, days=20, max_new_days=6):
    """Refresh bounded recent trade dates and keep each source's last valid records."""
    if type(days) is not int or type(max_new_days) is not int or min(days, max_new_days) < 1:
        raise ValueError('Expected positive sector refresh limits')
    cache = Path(root) / 'watch_cache'
    with _exclusive(cache / 'sectors.lock') as acquired:
        data = load(root)
        if not acquired:
            return data
        return _refresh(cache, data, days, max_new_days)


def _refresh(cache, data, days, max_new_days):
    trading_days = _trading_days(cache, _now().astimezone(TAIPEI), days)
    try:
        issuer_map, as_of = _issuer_snapshot(cache)
    except ValueError:
        issuer_map, as_of = {}, None
    classification = _issuer_id(issuer_map) if issuer_map else None
    sources = data['sources']
    records = data['days']
    for source in sources.values():
        if not trading_days:
            source['error'] = 'MissingTradingCalendar'
    if trading_days and not issuer_map:
        sources['twse']['error'] = 'InvalidIssuerSnapshot'

    def needs(day, market):
        existing = records.get(day, {}).get(market)
        if market == 'twse':
            return bool(issuer_map) and (existing is None or existing['classification_id'] != classification)
        return existing is None

    market_order = sorted(MARKETS, key=lambda market: sources[market]['error'] is not None)
    pending_by_market = [[day for day in trading_days if needs(day, market)] for market in market_order]
    if any(source['error'] for source in sources.values()):
        # A source's failed newer dates must leave room for the other source to backfill.
        pending = dict.fromkeys(day for same_rank in zip_longest(*pending_by_market)
                                for day in same_rank if day is not None)
        scheduled = sorted(list(pending)[:max_new_days], reverse=True)
    else:
        scheduled = sorted(set().union(*pending_by_market), reverse=True)[:max_new_days]
    attempted = set()
    failures = {}
    for day in scheduled:
        for market in MARKETS:
            if not needs(day, market):
                continue
            attempted.add(market)
            time.sleep(1.1)
            try:
                if market == 'twse':
                    payload = get(TWSE_URL, date=day.replace('-', ''), type='ALLBUT0999', response='json')
                    record = parse_twse(payload, day, issuer_map)
                else:
                    payload = get(TPEX_URL, date=day.replace('-', '/'), response='json')
                    record = parse_tpex(payload, day)
            except (requests.RequestException, OSError, ValueError) as exc:
                failures.setdefault(market, _source_error(exc))
                print('Sector turnover unavailable', market, day, _source_error(exc))
                continue
            fetched_at = _now().astimezone(TAIPEI).isoformat(timespec='seconds')
            record.update(fetched_at=fetched_at, classification_as_of=as_of if market == 'twse' else None)
            records.setdefault(day, {})[market] = record
            sources[market]['updated_at'] = fetched_at

    for market, source in sources.items():
        if market in attempted:
            source['error'] = failures.get(market)
        elif trading_days and (market == 'tpex' or issuer_map) and not any(needs(day, market) for day in trading_days):
            source['error'] = None
        has_records = any(market in markets for markets in records.values())
        complete = bool(trading_days) and not source['error'] and all(
            market in records.get(day, {}) and not needs(day, market) for day in trading_days
        )
        source['status'] = 'ok' if complete else 'partial' if has_records else 'unavailable'
    atomic_write(cache / 'sectors.json', json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
    return data


if __name__ == '__main__':
    update()

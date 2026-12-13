"""Explicitly refreshed TWSE/TPEx historical reports. No network in load()."""

import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import time

import requests

from daily_common import ROOT, TAIPEI, atomic_write
from health_notifications import _exclusive
from market_lens import INDUSTRIES


TWSE = 'https://www.twse.com.tw/rwd/zh/'
TPEX = 'https://www.tpex.org.tw/www/zh-tw/bulletin/'
REPORTS = {
    'twse_dividends': TWSE + 'exRight/TWT49U',
    'tpex_dividends': TPEX + 'exDailyQ',
    'twse_reduction': TWSE + 'reducation/TWTAUU',
    'tpex_reduction': TPEX + 'revivt',
    'twse_par_value': TWSE + 'change/TWTB8U',
    'tpex_par_value': TPEX + 'pvChgRslt',
    'twse_etf_split': TWSE + 'split/TWTCAU',
    'tpex_etf_split': TPEX + 'etfSplitRslt',
    'tpex_etf_reverse': TPEX + 'etfRvsRslt',
}
DETAILS = {
    'twse_detail': TWSE + 'exRight/TWT49UDetail',
    'twse_reduction_detail': TWSE + 'reducation/TWTAVUDetail',
}
_TPEX_SPECIAL = ['恢復買賣日期', '證券代號', '證券名稱', '最後交易日之收盤價格',
                 '恢復買賣開始參考價', '漲停價格', '跌停價格', '開始交易基準價', '詳細資料']
FIELDS = {
    'twse_dividends': [
        '資料日期', '股票代號', '股票名稱', '除權息前收盤價', '除權息參考價', '權值+息值',
        '權/息', '漲停價格', '跌停價格', '開盤競價基準', '減除股利參考價', '詳細資料',
        '最近一次申報資料 季別/日期', '最近一次申報每股 (單位)淨值', '最近一次申報每股 (單位)盈餘'],
    'twse_detail': [
        '股票代號', '股票名稱', '(每股配發現金股利)除息', '(增資配股) 除權',
        'A. 按普通股股東持股比例每千股無償配股', 'B. 員工紅利轉增資', 'C. (有償) 現金增資',
        '每股認購金額', 'a. 公開承銷', 'b. 員工認購', ' c. 原股東認購', '按股東持股比例每千股認購'],
    'tpex_dividends': [
        '除權息日期', '代號', '名稱', '除權息前收盤價', '除權息參考價', '權值', '息值',
        '權值+息值', '權/息', '漲停價', '跌停價', '開始交易基準價', '減除股利參考價',
        '現金股利', '每仟股無償配股', '現金增資股數', '現金增資認購價', '公開承銷股數',
        '員工認購股數', '原股東認購股數', '按持股比例仟股認購'],
    'twse_reduction': [
        '恢復買賣日期', '股票代號', '名稱', '停止買賣前收盤價格', '恢復買賣參考價',
        '漲停價格', '跌停價格', '開盤競價基準', '除權參考價', '減資原因', '詳細資料'],
    'twse_reduction_detail': [
        '股票代號：', '股票名稱：', '停止買賣日期：', '每壹仟股換發新股票：', '每股退還股款：',
        '原股每股配發現金股利：', '減資並(有償)現金增資：', '每股認購金額：', 'a. 公開承銷：',
        'b. 員工認購：', 'c. 原股東認購：', '按股東持股比例每千股認購：'],
    'tpex_reduction': [
        '恢復買賣日期', '股票代號', '名稱', '最後交易日之收盤價格', '減資恢復買賣開始日參考價格',
        '漲停價格', '跌停價格', '開始交易基準價', '除權參考價', '減資原因', '詳細資料'],
    'twse_par_value': [
        '恢復買賣日期', '股票代號', '名稱', '停止買賣前收盤價格', '恢復買賣參考價',
        '漲停價格', '跌停價格', '開盤競價基準', '詳細資料'],
    'twse_etf_split': [
        '恢復買賣日期', 'ETF代號', '名稱', '分割(反分割)', '停止買賣前收盤價格',
        '恢復買賣參考價', '漲停價格', '跌停價格', '開盤競價基準'],
    'tpex_par_value': _TPEX_SPECIAL,
    'tpex_etf_split': _TPEX_SPECIAL,
    'tpex_etf_reverse': _TPEX_SPECIAL,
}
FIRST_DAY = '2024-01-01'  # TWSE ETF split report starts in 2024.
MAX_BYTES = 8_000_000
VERSION = 1
CODE = re.compile(r'[0-9]{4,6}')
ISSUER_INDUSTRIES = frozenset(INDUSTRIES) | frozenset(INDUSTRIES.values())


class _FutureCache(ValueError):
    """A later snapshot cannot be read or replaced by an earlier observation."""


def _require(condition):
    if not condition:
        raise ValueError('Invalid corporate action data')


def _decode(raw):
    def unique(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs))
        return result

    _require(isinstance(raw, (bytes, str)) and len(raw) <= MAX_BYTES)
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: _require(False))
    except RecursionError as exc:
        raise ValueError('Invalid corporate action JSON') from exc


def _iso(value):
    _require(isinstance(value, str) and date.fromisoformat(value).isoformat() == value)
    return value


def _roc(value, form='slash'):
    pattern = {'slash': r'([0-9]{3})/([0-9]{2})/([0-9]{2})',
               'compact': r'([0-9]{3})([0-9]{2})([0-9]{2})',
               'chinese': r'([0-9]{3})年([0-9]{2})月([0-9]{2})日'}[form]
    match = re.fullmatch(pattern, value.strip())
    _require(match)
    y, m, d = map(int, match.groups())
    return date(1911 + y, m, d).isoformat()


def _number(value, unit='', signed=False):
    text = value.strip()
    if unit:
        _require(text.endswith(unit))
        text = text[:-len(unit)].strip()
    prefix = '-?' if signed else ''
    _require(re.fullmatch(prefix + r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?', text))
    n = float(text.replace(',', ''))
    _require(math.isfinite(n))
    return n


def _rows(feed, table):
    _require(isinstance(table, dict) and table.get('fields') == FIELDS[feed])
    rows = table.get('data')
    _require(isinstance(rows, list))
    for count in ('total', 'totalCount'):
        if count in table or (count == 'totalCount' and feed.startswith('tpex_')):
            _require(type(table.get(count)) is int and table[count] == len(rows))
    for row in rows:
        _require(isinstance(row, list) and len(row) == len(FIELDS[feed])
                 and all(isinstance(cell, str) for cell in row))
    return rows


def _report_rows(feed, payload, start, end):
    a, b = start.replace('-', ''), end.replace('-', '')
    _require(isinstance(payload, dict) and feed in REPORTS)
    if feed.startswith('tpex_'):
        tables = payload.get('tables')
        _require(payload.get('stat') == 'ok' and payload.get('date') == a + '~' + b
                 and isinstance(tables, list) and len(tables) == 1)
        table = tables[0]
        rows = _rows(feed, table)
        for key, expected in [('startDate', start), ('endDate', end)]:
            if key in table:
                _require(isinstance(table[key], str) and _roc(table[key]) == expected)
        return rows

    _require(payload.get('stat') == 'OK')
    echo = payload.get('params') if feed == 'twse_par_value' else payload
    begin = 'strDate' if feed in ('twse_dividends', 'twse_reduction') else 'startDate'
    _require(isinstance(echo, dict) and echo.get(begin) == a and echo.get('endDate') == b)
    return _rows(feed, payload)


def _blocked(event, reason):
    return dict(event, cash=None, shares=None, unsupported_reason=reason)


def _confirmed(event, cash, shares):
    # Published reference prices are displayed to a cent, sometimes truncated.
    _require(0 <= cash < event['pre_close'] and 0 < shares < math.inf)
    theoretical = (event['pre_close'] - cash) / shares
    _require(abs(theoretical - event['reference']) <= 0.0100001)
    return dict(event, cash=cash, shares=shares, unsupported_reason=None)


def _dividends(event, flag, cash, bonus, rights, employee=0):
    if any(rights):
        return _blocked(event, 'paid_rights')
    if employee:
        return _blocked(event, 'employee_capitalization')
    _require(('息' in flag) == (cash > 0) and ('權' in flag) == (bonus > 0))
    return _confirmed(event, cash, 1 + bonus / 1000)


def _ordinary(event, row):
    twse = event['board'] == 'twse'
    flag = row[6] if twse else row[8]
    _require(flag in (('權', '息', '權息') if twse else ('除權', '除息', '除權息')))
    total = _number(row[5 if twse else 7], signed=True)
    _require(abs(event['pre_close'] - event['reference'] - total) <= 0.0100001)
    if twse:
        _require(row[11] == event['code'] + ',' + event['day'].replace('-', ''))
        return _blocked(dict(event, _flag=flag, _value=total), 'detail_required')
    cash, bonus, *rights = map(_number, row[13:])
    interest = _number(row[6])
    _require(abs(_number(row[5], signed=True) + interest - total) <= 0.000002
             and abs(interest - cash) <= 0.000002)
    return _dividends(event, flag, cash, bonus, rights)


def _tpex_special(event, row):
    # Inline popup data is only read as a fixed table. No HTML reaches the UI.
    if event['kind'] == 'etf_split':
        return _blocked(event, 'ratio_unverified')
    reduction = event['kind'] == 'reduction'
    labels = (['股票代號/股票名稱', '停止買賣日期', '恢復買賣日期', '每壹仟股換發新股票',
               '每股退還股款', '現金增資總股數', '現金增資認購價', '現金增資配股率']
              if reduction else ['證券代號/證券名稱', '停止買賣日期', '恢復買賣日期',
                                 '變更股票面額換股率', '變更前股票面額', '變更後股票面額'])
    pattern = '<table>' + ''.join('<tr><th>' + label + ':</th><td>([^<>]*)</td></tr>'
                                   for label in labels) + '</table>'
    match = re.fullmatch(pattern, row[-1])
    if not match:
        return _blocked(event, 'detail_unverified')
    key, stopped, resumed, rate, *data = [v.replace('&nbsp;', ' ').replace('&nbsp', ' ').strip()
                                         for v in match.groups()]
    _require(key.partition('/')[0].strip() == event['code']
             and _roc(stopped) < event['day'] == _roc(resumed))
    if not reduction:
        shares = _number(rate)
        old, new = map(_number, data)
        _require(new > 0 and abs(old / new - shares) <= 0.00000001)
        return _confirmed(event, 0, shares)
    if data[1:] != ['NA'] * 3 or row[8] != '0.00':
        return _blocked(event, 'paid_rights')
    if row[9] not in ('現金減資', '彌補虧損'):
        return _blocked(event, 'complex_reduction')
    shares, cash = _number(rate, '股') / 1000, _number(data[0], '元/股')
    _require(shares < 1 and (cash > 0) == (row[9] == '現金減資'))
    # The TPEx popup has no separate simultaneous cash-dividend field.
    if abs(event['pre_close'] - cash - shares * event['reference']) > shares * 0.0100001:
        return _blocked(event, 'complex_reduction')
    return _confirmed(event, cash, shares)


def _twse_special(event, row):
    if event['kind'] == 'etf_split':
        # TWTCAU also publishes rows with a blank direction (2026-03-31).
        _require(row[3] in ('分割', '反分割', ''))
        return _blocked(event, 'ratio_unverified')
    keys = row[-1].split(',')
    _require(len(keys) in (2, 3) and keys[0].strip() == event['code']
             and re.fullmatch('[0-9]{8}', keys[1])
             and date.fromisoformat(keys[1]).isoformat() < event['day'])
    if event['kind'] == 'par_value':
        _require(len(keys) == 3 and keys[2] == event['day'].replace('-', ''))
        return _blocked(event, 'ratio_unverified')
    _require(len(keys) == 2)
    if row[8] != '--' or row[9] not in ('退還股款', '彌補虧損'):
        return _blocked(event, 'complex_reduction')
    return _blocked(dict(event, _flag=row[9], _file_date=keys[1]), 'detail_required')


def parse_report(feed, payload, start, end):
    """Parse a range-echoed report. TWSE detail joins are still pending."""
    _require(_iso(start) <= _iso(end))
    rows = _report_rows(feed, payload, start, end)
    board, kind = feed.split('_', 1)
    if kind == 'etf_reverse':
        kind = 'etf_split'
    form = ('chinese' if feed == 'twse_dividends' else
            'compact' if board == 'tpex' and kind != 'dividends' else 'slash')
    offset = 4 if feed == 'twse_etf_split' else 3
    events, seen = [], set()
    for row in rows:
        day, code = _roc(row[0], form), row[1].strip()
        _require(start <= day <= end and re.fullmatch('[A-Z0-9]{4,8}', code)
                 and (code, day) not in seen and row[2].strip())
        seen.add((code, day))
        pre, reference = map(_number, row[offset:offset + 2])
        _require(pre > 0 and reference > 0)
        event = dict(day=day, code=code, board=board, kind=kind, pre_close=pre,
                     reference=reference, source=feed)
        parse = (_ordinary if kind == 'dividends' else
                 _twse_special if board == 'twse' else _tpex_special)
        events.append(parse(event, row))
    return sorted(events, key=lambda item: (item['day'], item['code']))


def _detail_query(event):
    if event['kind'] == 'dividends':
        return 'twse_detail', dict(STK_NO=event['code'], T1=event['day'].replace('-', ''),
                                   response='json')
    return 'twse_reduction_detail', dict(STK_NO=event['code'], FILE_DATE=event['_file_date'],
                                         response='json')


def parse_detail(event, payload):
    """Resolve a TWSE event from the report's code and date-specific detail query."""
    _require(isinstance(event, dict) and event.get('unsupported_reason') == 'detail_required'
             and event.get('source') in ('twse_dividends', 'twse_reduction'))
    feed, params = _detail_query(event)
    regular = feed == 'twse_detail'
    _require(isinstance(payload, dict) and payload.get('stat') == ('ok' if regular else 'OK'))
    for context in (payload, payload.get('params', {})):
        _require(isinstance(context, dict) and all(context.get(k, v) == v for k, v in params.items()))
    rows = _rows(feed, payload)
    _require(len(rows) == 1 and rows[0][0].strip() == event['code'] and rows[0][1].strip())
    row = rows[0]
    start = 5 if regular else 6
    amounts = [_number(row[i], ('元／股' if regular else '元/股') if i == 7 else '股')
               for i in range(start, 12)]
    if regular:
        _require(not row[3].strip())
        cash, bonus = _number(row[2], '元／股'), _number(row[4], '股')
        result = _dividends(event, event['_flag'], cash, bonus, amounts[1:], amounts[0])
        if result['shares'] is not None:
            value = event['pre_close'] - (event['pre_close'] - cash) / result['shares']
            # TWSE can display a rounded free-share rate (e.g. 2024-09-02).
            _require(abs(event['_value'] - value) <= (0.0100001 if bonus else 0.00002))
        return result
    _require(date.fromisoformat(event['_file_date']).isoformat() <= _roc(row[2]) < event['day'])
    if any(amounts):
        return _blocked(event, 'paid_rights')
    shares, returned = _number(row[3], '股') / 1000, _number(row[4], '元/股')
    cash = _number(row[5], '元/股')
    _require(shares < 1 and (returned > 0) == (event['_flag'] == '退還股款'))
    if event['_flag'] == '彌補虧損' and cash:
        return _blocked(event, 'complex_reduction')
    return _confirmed(event, returned + cash, shares)


def _clock(now):
    if now is None:
        return datetime.now(TAIPEI)
    return now.astimezone(TAIPEI) if now.tzinfo else now.replace(tzinfo=TAIPEI)


def _closed(now):
    return (now.date() - timedelta(days=int(now.hour < 16))).isoformat()


def _period(day, monthly):
    first = date.fromisoformat(day).replace(day=1)
    if not monthly:
        first = first.replace(month=1)
    last = ((first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
            if monthly else first.replace(month=12, day=31))
    return first.isoformat(), last.isoformat()


def _previous(start, monthly):
    return _period((date.fromisoformat(start) - timedelta(days=1)).isoformat(), monthly)[0]


def _params(feed, start, end, event):
    if event is not None:
        return _detail_query(event)[1]
    sep = '/' if feed.startswith('tpex_') else ''
    return dict(startDate=start.replace('-', sep), endDate=end.replace('-', sep), response='json')


def _read(path):
    _require(path.stat().st_size <= MAX_BYTES)
    data = _decode(path.read_bytes())
    _require(isinstance(data, dict))
    return data


def _serialize(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':'))


def _digest(data):
    return hashlib.sha256(_serialize(data).encode('utf-8')).hexdigest()


def _fetch(url, params):
    _require(url in REPORTS.values() or url in DETAILS.values())
    response = requests.get(url, params=params, timeout=(5, 15), allow_redirects=False, stream=True)
    try:
        if response.status_code != 200:
            raise requests.HTTPError('Unexpected report status')
        raw = bytearray()
        for chunk in response.iter_content(65536):
            raw.extend(chunk)
            _require(len(raw) <= MAX_BYTES)
        return bytes(raw)
    finally:
        response.close()


def _parse(feed, payload, start, end, query_start, event):
    if event is not None:
        return parse_detail(event, payload)
    events = parse_report(feed, payload, query_start, end)
    if query_start != start:
        _require(any(row['day'] < start for row in events))
        events = [row for row in events if row['day'] >= start]
    return events


def _cached(path, now, feed, start, limit, event):
    packet = _read(path)
    _require(packet.keys() == {'version', 'feed', 'start', 'end', 'query_start', 'params',
                               'checked_at', 'payload', 'sha256'})
    digest = packet.pop('sha256')
    _require(digest == _digest(packet) and type(packet['version']) is int
             and packet['version'] == VERSION and packet['feed'] == feed
             and packet['start'] == start)
    saved = datetime.fromisoformat(packet['checked_at'])
    _require(saved.tzinfo is not None)
    if saved > now:
        raise _FutureCache
    end = _iso(packet['end'])
    _require(start <= end <= min(limit, _closed(saved.astimezone(TAIPEI))))
    query_start = packet['query_start']
    if query_start != start:
        _require(feed in ('twse_dividends', 'twse_reduction')
                 and query_start == _previous(start, feed.endswith('dividends')))
    _require(packet['params'] == _params(feed, query_start, end, event))
    return end, _parse(feed, packet['payload'], start, end, query_start, event)


def _archive_invalid(path):
    """Keep an exact copy before a validated refresh replaces a corrupt packet."""
    _require(not path.is_symlink() and path.stat().st_size <= MAX_BYTES)
    raw = path.read_bytes()
    folder = path.parent / 'invalid'
    folder.mkdir(exist_ok=True)
    archive = folder / (hashlib.sha256(raw).hexdigest() + '.json')
    if not archive.exists():
        with archive.open('xb') as target:
            target.write(raw)
    _require(not archive.is_symlink() and archive.stat().st_size == len(raw)
             and archive.read_bytes() == raw == path.read_bytes())


class _Reports:
    def __init__(self, root, now, budget=0, fetcher=None, sleep=None):
        self.folder = Path(root) / 'watch_cache' / 'corporate_actions'
        self.now = _clock(now)
        self.cutoff = _closed(self.now)
        self.budget = budget
        self.fetcher = fetcher or _fetch
        self.sleep = sleep or time.sleep
        self.count = 0
        self.errors = []
        self.repairs = []

    def _request(self, feed, start, end, event):
        url = DETAILS[feed] if event is not None else REPORTS[feed]
        params = _params(feed, start, end, event)
        if self.count:
            self.sleep(1.1)
        self.count += 1
        raw = self.fetcher(url, params.copy())
        return raw if isinstance(raw, dict) else _decode(raw)

    def read(self, feed, start, needed, event=None):
        """Return (verified_through, data, key), retaining verified partial periods."""
        monthly = feed.endswith('dividends')
        if event is None:
            period = start.replace('-', '')[:6 if monthly else 4]
            limit = min(_period(start, monthly)[1], self.cutoff)
        else:
            period = event['code'] + '_' + start.replace('-', '')
            limit = start
        key = feed + '_' + period
        path = self.folder / (key + '.json')
        failure = path.with_suffix('.failure')
        old_end, old = '', None
        repair = False
        try:
            if path.exists():
                old_end, old = _cached(path, self.now, feed, start, limit, event)
            if old_end >= needed:
                return old_end, old, key
        except _FutureCache:
            self.errors.append('future_cache:' + key)
            return '', None, key
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            if self.count >= self.budget:
                self.errors.append('invalid_cache:' + key)
                return '', None, key
            repair = True
        try:
            if failure.exists():
                last = _iso(failure.read_text(encoding='utf-8'))
                if last > self.cutoff:
                    self.errors.append('future_cache:' + key)
                    return old_end, old, key
                if last == self.cutoff:
                    self.errors.append('retry_later:' + key)
                    return old_end, old, key
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            self.errors.append('invalid_cache:' + key)
            return '', None, key
        if self.count >= self.budget:
            return old_end, old, key

        error = 'fetch_failed'
        try:
            query_start = start
            payload = self._request(feed, start, limit, event)
            # A status-only reply cannot certify absence. Try one larger,
            # independently validated range with at least one earlier record.
            if (feed in ('twse_dividends', 'twse_reduction') and self.count < self.budget
                    and payload == {'stat': '很抱歉，沒有符合條件的資料!'}):
                query_start = _previous(start, monthly)
                payload = self._request(feed, query_start, limit, event)
            error = 'invalid_response'
            result = _parse(feed, payload, start, limit, query_start, event)
            if old is not None:
                # Do not silently replace any previously verified event.
                _require([e for e in result if e['day'] <= old_end] == old)
            packet = dict(version=VERSION, feed=feed, start=start, end=limit,
                          query_start=query_start, params=_params(feed, query_start, limit, event),
                          checked_at=self.now.isoformat(), payload=payload)
            packet['sha256'] = _digest(packet)
            text = _serialize(packet)
            _require(len(text.encode('utf-8')) <= MAX_BYTES)
            error = 'write_failed'
            if repair:
                _archive_invalid(path)
            atomic_write(path, text)
            if repair:
                self.repairs.append(key)
        except Exception:
            # Network exceptions can carry URLs or server text. Publish fixed tags only.
            self.errors.append(error + ':' + key)
            try:
                atomic_write(failure, self.cutoff)
            except OSError:
                self.errors.append('write_failed:' + key)
            return old_end, old, key
        return limit, result, key


def _market_sources(cache):
    memberships = {}
    try:
        path = cache / 'price_sources.json'
        entries = _read(path) if path.exists() else {}
    except (OSError, ValueError):
        return {}, {}
    try:
        for board in ('twse', 'tpex'):
            path = cache / 'lens' / (board + '.json')
            membership = _read(path)['codes'] if path.exists() else {}
            _require(isinstance(membership, dict))
            memberships[board] = membership
    except (OSError, ValueError, KeyError):
        return entries, {}
    return entries, memberships


def _board(code, entries, memberships):
    if code in entries:
        meta = entries[code]
        if (isinstance(meta, dict) and meta.get('market') in ('twse', 'tpex')
                and meta.get('adjusted') is False):
            return meta['market']
        return None
    matches = [board for board, members in memberships.items() if code in members]
    if len(code) != 4 or len(matches) != 1:
        return None
    board = matches[0]
    industry = memberships[board][code]
    return board if isinstance(industry, str) and industry in ISSUER_INDUSTRIES else None


def _price_window(path, cutoff):
    rows = _read(path)
    dates = []
    for day, values in rows.items():
        if _iso(day) > cutoff:
            continue
        _require(isinstance(values, list) and len(values) == 3
                 and type(values[0]) in (int, float) and 0 < values[0] < math.inf)
        dates.append(day)
    return (min(dates), max(dates)) if dates else (None, None)


def _schedule(repo, codes):
    cache = repo.folder.parent
    folder = cache / 'prices'
    if codes is None:
        codes = [p.stem for p in folder.glob('*.json') if CODE.fullmatch(p.stem)]
    codes = [codes] if isinstance(codes, str) else list(codes)
    _require(all(isinstance(code, str) and CODE.fullmatch(code) for code in codes))
    markets = _market_sources(cache)
    summaries, tasks = {}, {}
    for code in sorted(set(codes)):
        board = _board(code, *markets)
        missing = [] if board else ['unknown_board']
        try:
            start, end = _price_window(folder / (code + '.json'), repo.cutoff)
            if not start:
                missing.append('missing_prices')
            elif start < FIRST_DAY:
                missing.append('outside_history')
        except (OSError, ValueError):
            start, end = None, None
            missing.append('invalid_prices')
        summaries[code] = dict(board=board, start=start, end=end, events=[],
                               missing=missing, complete=False)
        if missing:
            continue
        # Current membership does not establish the venue on a past ex-date.
        for feed in REPORTS:
            cursor = start
            while cursor <= end:
                first, last = _period(cursor, feed.endswith('dividends'))
                tasks.setdefault((feed, first), {})[code] = min(last, end)
                if end <= last:
                    break
                cursor = (date.fromisoformat(last) + timedelta(days=1)).isoformat()
    return summaries, tasks


def _collect(repo, codes):
    summaries, tasks = _schedule(repo, codes)
    for feed, start in sorted(tasks, key=lambda pair: pair[1], reverse=True):
        required = tasks[feed, start]
        through, rows, key = repo.read(feed, start, max(required.values()))
        for code, needed in required.items():
            if through < needed:
                summaries[code]['missing'].append(key)
        for event in rows or []:
            code, day = event['code'], event['day']
            if code not in required or not summaries[code]['start'] <= day <= required[code]:
                continue
            summary = summaries[code]
            if event['unsupported_reason'] == 'detail_required' and day > summary['start']:
                detail_feed, _ = _detail_query(event)
                _, detail, detail_key = repo.read(detail_feed, day, day, event)
                if detail is None:
                    summary['missing'].append(detail_key)
                else:
                    event = detail
            summary['events'].append({k: v for k, v in event.items() if not k.startswith('_')})
    for summary in summaries.values():
        events = summary['events']
        events.sort(key=lambda e: (e['day'], e['source']))
        days = [e['day'] for e in events if e['day'] > summary['start']]
        if len(set(days)) != len(days):
            summary['missing'].append('conflicting_events')
        summary['complete'] = not summary['missing']
    return dict(as_of=repo.cutoff, codes=summaries, requests=repo.count, errors=repo.errors,
                repairs=repo.repairs)


def load(root=ROOT, now=None, codes=None):
    """Offline read. Missing or invalid reports never become a no-event assertion."""
    return _collect(_Reports(root, now), codes)


def refresh(root=ROOT, codes=None, max_requests=8, now=None, fetcher=None, sleep=None):
    """Bounded refresh. The injectable fetcher takes (url, params) and returns bytes or dict."""
    _require(type(max_requests) is int and 0 <= max_requests <= 400)
    if not max_requests:
        return load(root, now, codes)
    repo = _Reports(root, now, max_requests, fetcher, sleep)
    try:
        repo.folder.mkdir(exist_ok=True, parents=True)
        with _exclusive(repo.folder / 'update.lock') as acquired:
            if not acquired:
                repo.errors.append('locked')
                repo.budget = 0
            return _collect(repo, codes)
    except OSError:
        repo.errors.append('cache_unavailable')
        repo.budget = 0
        return _collect(repo, codes)


def main(argv=None):
    parser = argparse.ArgumentParser(description='TWSE/TPEx corporate actions')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--update', action='store_true', help='allow bounded HTTPS refresh')
    mode.add_argument('--status', action='store_true', help='offline cache check (default)')
    parser.add_argument('--max-requests', type=int, default=8)
    parser.add_argument('--codes', nargs='+')
    args = parser.parse_args(argv)
    if not 0 <= args.max_requests <= 400 or any(not CODE.fullmatch(c) for c in args.codes or []):
        parser.error('Use 4-6 digit codes and a request budget of 0-400')
    out = (refresh(codes=args.codes, max_requests=args.max_requests)
           if args.update else load(codes=args.codes))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return int(bool(out['errors']) or not out['codes']
               or not all(value['complete'] for value in out['codes'].values()))


if __name__ == '__main__':
    raise SystemExit(main())

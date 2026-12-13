"""Fixed, model-free adapters for collect_data. Imports never collect data."""
import argparse
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
import re
import runpy
import time

from daily_common import ROOT, TAIPEI, atomic_write, report_day


def _meta(description, interval=21600, timeout=1800):
    return dict(description=description, interval_seconds=interval, timeout_seconds=timeout)


SOURCES = {
    'ptt_snapshot': _meta('PTT Stock bounded live snapshot', 3600),
    'ptt_daily': _meta('PTT Stock completed 09:00 window', 86400),
    'market': _meta('TWSE monthly index, turnover and issuer names'),
    'issuers': _meta('TWSE/TPEx issuer industry membership', 86400),
    'stocks': _meta('Cached watchlist TWSE/TPEx unadjusted closes'),
    'events': _meta('TWSE/TPEx announcements and CNA finance RSS', 3600),
    'futures': _meta('TAIFEX foreign TX position, latest 20 market dates'),
    'flows': _meta('TWSE institutional trades and margin, latest 20 dates'),
    'derivatives': _meta('TAIFEX put/call, open interest and VIX'),
    'sector': _meta('TWSE/TPEx industry turnover, at most 6 new dates'),
    'total_return': _meta('TWSE market total return, at most 4 months'),
    'option_skew': _meta('TAIFEX TX/TXO inputs, at most 2 new dates'),
    'corporate_actions': _meta('TWSE/TPEx corporate actions, at most 12 requests'),
    'ptt_backfill': _meta('PTT Stock missing history, at most 2 dates with retry ledger', 3600),
    'bluesky': _meta('Selected public-author keyword sample and depth-one replies', 21600, 300),
    'youtube': {**_meta('Recent Taiwan finance video discovery by views and public comments', 21600, 300),
                'default_enabled': False, 'configuration': 'Requires YOUTUBE_API_KEY; select --sources youtube explicitly.'},
}
BLOCKED = {
    'threads': 'API access and credentials have not been configured.',
    'mobile01': 'Direct public-list request returned HTTP 403; source is not enabled.',
    'dcard': 'A permitted source has not been configured.',
    'cmoney': 'A permitted source has not been configured.',
    'google_trends': 'A verified access method has not been configured.',
}
ERRORS = {'AdapterError', 'InvalidCache', 'IncompleteCoverage', 'MissingPrerequisite',
          'SourceUnavailable', 'Busy', 'NoReceipt', 'InvalidReceipt', 'ChildFailed',
          'TimeoutExpired', 'Interrupted', 'OSError'}
COUNT_KEYS = {'records', 'requested', 'missing', 'errors', 'sources', 'stocks', 'days', 'requests'}


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate key')
        result[key] = value
    return result


def _read(path):
    raw = Path(path).read_bytes()
    if len(raw) > 64 * 1024 * 1024:
        raise ValueError('Oversized cache')
    return json.loads(raw, object_pairs_hook=_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite')))


def _receipt(status='ok', error=None, **counts):
    if status not in ('ok', 'partial', 'error') or (error is not None and error not in ERRORS):
        raise ValueError('Invalid adapter result')
    if not counts.keys() <= COUNT_KEYS or any(type(v) is not int or not 0 <= v <= 10**9 for v in counts.values()):
        raise ValueError('Invalid adapter counts')
    if (status == 'ok') != (error is None):
        raise ValueError('Inconsistent adapter result')
    return dict(status=status, error=error, counts=counts)


def _coverage(requested, present, **counts):
    missing = len(set(requested) - set(present))
    return _receipt('partial' if missing or not requested else 'ok',
                    'IncompleteCoverage' if missing or not requested else None,
                    requested=len(requested), missing=missing, records=len(present), **counts)


def _calendar(root):
    cutoff = datetime.now(TAIPEI).date() - timedelta(days=int(datetime.now(TAIPEI).hour < 16))
    days = set()
    for path in (root / 'watch_cache').glob('[0-9]' * 6 + '.json'):
        rows = _read(path)
        if not isinstance(rows, dict):
            raise ValueError('Invalid calendar')
        for key in rows:
            day = date.fromisoformat(key)
            if day.isoformat() != key or key.replace('-', '')[:6] != path.stem:
                raise ValueError('Invalid calendar day')
            if day <= cutoff:
                days.add(key)
    if not days:
        raise FileNotFoundError('Calendar prerequisite')
    return sorted(days)


def _price_rows(path):
    rows = _read(path)
    if not isinstance(rows, dict) or not rows:
        raise ValueError('Invalid prices')
    for key, row in rows.items():
        if date.fromisoformat(key).isoformat() != key or not isinstance(row, list) or len(row) != 3:
            raise ValueError('Invalid quote')
        if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in row) or row[0] <= 0:
            raise ValueError('Invalid quote number')
    return rows


def collect(source, root=ROOT):
    """Update just one fixed source. No scoring, inference, dashboard or notifications."""
    root = Path(root).resolve()
    cache = root / 'watch_cache'
    if source not in SOURCES:
        raise ValueError('Unknown source')
    # Legacy adapters use module-level ROOT/CACHE. Never silently write elsewhere.
    if root != Path(ROOT).resolve():
        raise ValueError('Worker root must equal script root')
    if source in ('bluesky', 'youtube'):
        module = __import__(source + '_collect')
        return module.update(root=root)
    if source == 'ptt_snapshot':
        import snapshot_capture
        result = snapshot_capture.capture(root=root, pages=2, execute=True)
        ok = result['status'] == 'complete' and result['articles'] > 0
        return _receipt('ok' if ok else 'partial', None if ok else 'IncompleteCoverage',
                        records=result['articles'], errors=len(result['errors']))
    if source == 'ptt_daily':
        day = report_day()
        dest = root / 'data' / f'{day:%Y%m%d}.json'
        if not dest.exists():
            crawler = runpy.run_path(str(root / 'pttcrawler(daytime).py'))
            crawler['main'](day, root=root, max_pages=80)
        rows = _read(dest)
        if (not isinstance(rows, list) or not rows or not all(isinstance(r, dict)
                and all(isinstance(r.get(k), str) for k in ('c_標題', 'd_日期', 'f_內文'))
                and isinstance(r.get('g_推文'), (dict, list)) and isinstance(r.get('h_推文總數'), dict) for r in rows)):
            return _receipt('error', 'InvalidCache')
        end = datetime(day.year, day.month, day.day, 9, tzinfo=TAIPEI)
        start = end - timedelta(days=1)
        for row in rows:
            parts = row['d_日期'].split()
            if len(parts) != 5:
                return _receipt('error', 'InvalidCache')
            _, month, number, clock, year = parts
            try:
                h, m, second = map(int, clock.split(':'))
                posted = datetime(int(year), 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split().index(month) + 1, int(number), h, m, second, tzinfo=TAIPEI)
            except (ValueError, TypeError):
                return _receipt('error', 'InvalidCache')
            if not start <= posted < end:
                return _receipt('error', 'InvalidCache')
        return _receipt(records=len(rows), days=1)
    if source == 'ptt_backfill':
        from crawler_automation import _backfill_start
        import history_backfill
        end = datetime.now(TAIPEI).date() - timedelta(days=1)
        start = _backfill_start(root, end)
        if start is None:
            return _receipt(days=0)
        result = history_backfill.run(start, end, root=root, limit_days=2, execute=True, retry_aware=True)
        failed = sum(r['status'] != 'success' for r in result['results'])
        remaining = len(result['missing']) - sum(r['status'] == 'success' for r in result['results'])
        return _receipt('partial' if failed or remaining else 'ok',
                        'IncompleteCoverage' if failed or remaining else None,
                        requested=len(result['selected']), days=len(result['results']),
                        records=sum(r['articles'] for r in result['results']),
                        missing=remaining, errors=failed)
    if source == 'market':
        import market_watch
        if not any((root / 'data').glob('[0-9]' * 8 + '.json')):
            return _receipt('error', 'MissingPrerequisite')
        month = report_day().strftime('%Y%m')
        targets = [cache / 'names.json', cache / (month + '.json')]
        before = [p.stat().st_mtime_ns if p.exists() else None for p in targets]
        market_watch.refresh()
        days = _calendar(root)
        first = min(p.stem for p in (root / 'data').glob('[0-9]' * 8 + '.json'))
        first = min(first, (report_day() - timedelta(days=60)).strftime('%Y%m%d'))
        months = [f'{year:04}{number:02}' for year in range(int(first[:4]), report_day().year + 1)
                  for number in range(1, 13) if first[:6] <= f'{year:04}{number:02}' <= month]
        missing = 0
        for key in months:
            path = cache / (key + '.json')
            if not path.exists():
                missing += 1
            else:
                rows = _price_rows(path)
                if any(day.replace('-', '')[:6] != key for day in rows):
                    raise ValueError('Mismatched month')
        names = _read(targets[0])
        ok = (not missing and isinstance(names, dict) and len(names) > 1000
              and all(isinstance(k, str) and re.fullmatch(r'[0-9]{4,6}', k) and isinstance(v, str) and v.strip() for k, v in names.items())) and all(p.exists() and p.stat().st_mtime_ns != stamp for p, stamp in zip(targets, before))
        return _receipt('ok' if ok else 'partial', None if ok else 'SourceUnavailable', days=len(days), requested=len(months), missing=missing)
    if source == 'issuers':
        # Read only source metadata, without importing sentiment/lexicon modules.
        import market_watch
        specifications = (
            ('twse', market_watch.LISTED, '公司代號', '產業別', '出表日期'),
            ('tpex', market_watch.OTC, 'SecuritiesCompanyCode', 'SecuritiesIndustryCode', 'Date'),
        )
        failed = records = 0
        for i, (board, url, code_key, sector_key, day_key) in enumerate(specifications):
            if i:
                time.sleep(1.1)
            try:
                rows = market_watch.get(url)
                if not isinstance(rows, list) or not rows:
                    raise ValueError('Invalid issuer response')
                codes = {str(r[code_key]).strip(): str(r[sector_key]).strip() for r in rows if r[sector_key] and r[code_key]}
                allowed_industries = {'01', '02', '03', '04', '05', '06', '08', '09', '10', '11', '12', '14', '15', '16', '17', '18', '19', '20', '21', '22', '23', '24', '25', '26', '27', '28', '29', '30', '31', '32', '33', '35', '36', '37', '38', '91'}
                if len(codes) != len(rows) or not codes or not all(re.fullmatch(r'[0-9]{4,6}', k) and v in allowed_industries for k, v in codes.items()):
                    raise ValueError('Invalid issuer codes')
                source_dates = sorted({str(r[day_key]) for r in rows if r.get(day_key)})
                if not source_dates:
                    raise ValueError('Missing issuer source date')
                for stamp in source_dates:
                    if not re.fullmatch(r'[0-9]{7,8}', stamp):
                        raise ValueError('Invalid issuer source date')
                    year = int(stamp[:-4]) + (1911 if len(stamp) == 7 else 0)
                    parsed = date(year, int(stamp[-4:-2]), int(stamp[-2:]))
                    if parsed > datetime.now(TAIPEI).date():
                        raise ValueError('Future issuer source date')
                atomic_write(cache / 'lens' / (board + '.json'), json.dumps(dict(source_dates=source_dates, codes=codes), ensure_ascii=False))
                records += len(codes)
            except Exception:
                failed += 1
        return _receipt('partial' if failed else 'ok', 'SourceUnavailable' if failed else None, sources=2, errors=failed, records=records)
    if source == 'stocks':
        from stock_watch import refresh_stock
        requested = _calendar(root)
        codes = sorted({'2330', *(p.stem for p in (cache / 'prices').glob('*.json') if re.fullmatch(r'[0-9]{4,6}', p.stem))})
        missing = records = failed = 0
        for code in codes:
            try:
                refresh_stock(code)
                rows = _price_rows(cache / 'prices' / (code + '.json'))
                missing += int(requested[-1] not in rows)
                records += len(rows)
            except Exception:
                failed += 1
        return _receipt('partial' if missing or failed else 'ok', 'IncompleteCoverage' if missing or failed else None,
                        stocks=len(codes), records=records, missing=missing, errors=failed)
    if source == 'events':
        import event_sources
        result = event_sources.update(root=root)
        failed = sum(result['sources'].get(s, {}).get('status') != 'ok'
                     or type(result['sources'].get(s, {}).get('count')) is not int
                     or result['sources'][s]['count'] <= 0 for s in event_sources.URLS)
        return _receipt('partial' if failed else 'ok', 'SourceUnavailable' if failed else None,
                        sources=len(event_sources.URLS), records=len(result['items']), errors=failed)
    if source == 'futures':
        import futures_watch
        requested = futures_watch.trading_days()[-20:]
        rows = futures_watch.update(requested)
        valid = {k for k, r in rows.items() if isinstance(r, dict)
                 and all(type(r.get(x)) is int for x in ('long', 'short', 'net'))
                 and min(r['long'], r['short']) >= 0 and r['long'] - r['short'] == r['net']}
        return _coverage([d.isoformat() for d in requested], valid)
    if source == 'flows':
        import flows
        requested = _calendar(root)[-20:]
        flows.update(history=False)
        rows = _read(cache / 'flows.json')
        valid = {k for k, r in rows.items() if isinstance(r, list) and len(r) == 7 and all(type(v) is int for v in r)}
        return _coverage(requested, valid)
    if source == 'derivatives':
        import derivatives
        requested = _calendar(root)
        rows = derivatives.update()
        valid = {k for k, r in rows.items() if isinstance(r, dict)
                 and all(type(r.get(x)) in (int, float) and math.isfinite(r[x]) and r[x] >= 0 for x in ('pc', 'oi', 'vix'))}
        return _coverage(requested, valid)
    if source == 'sector':
        import sector_watch
        result = sector_watch.update(root=root, max_new_days=6)
        failed = sum(result['sources'].get(s, {}).get('status') != 'ok' for s in ('twse', 'tpex'))
        return _receipt('partial' if failed else 'ok', 'IncompleteCoverage' if failed else None, sources=2, errors=failed)
    if source in ('total_return', 'option_skew'):
        module = __import__(source)
        result = module.update(root=root)
        state = result['source']['status']
        coverage = result['coverage']
        requested = coverage['market_days']
        missing = coverage['missing_days']
        error = ('Busy' if state == 'busy' else 'SourceUnavailable' if state == 'error' else 'IncompleteCoverage')
        return _receipt('ok' if state == 'ok' else 'partial', None if state == 'ok' else error,
                        requested=requested, missing=missing, records=requested - missing)
    if source == 'corporate_actions':
        import corporate_actions
        result = corporate_actions.refresh(root=root, max_requests=12)
        failed = sum(not row['complete'] for row in result['codes'].values())
        ok = bool(result['codes']) and not failed and not result['errors']
        return _receipt('ok' if ok else 'partial', None if ok else 'IncompleteCoverage',
                        stocks=len(result['codes']), errors=len(result['errors']), missing=failed, requests=result['requests'])
    raise ValueError('No adapter')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, choices=tuple(SOURCES))
    parser.add_argument('--result', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = collect(args.source)
    except FileNotFoundError:
        result = _receipt('error', 'MissingPrerequisite')
    except (ValueError, TypeError, KeyError, OverflowError):
        result = _receipt('error', 'InvalidCache')
    except Exception:
        result = _receipt('error', 'AdapterError')
    atomic_write(args.result, json.dumps(result, allow_nan=False) + '\n')
    return int(result['status'] != 'ok')


if __name__ == '__main__':
    raise SystemExit(main())

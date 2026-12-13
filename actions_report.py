"""Offline consumer of verified corporate-action reports and original close prices."""
import argparse
from datetime import datetime, time, timedelta
import json
from pathlib import Path
import re

from daily_common import ROOT, TAIPEI, atomic_write
from total_return import _json
from actions_math import compute, _number, _clock


def build(root=ROOT, now=None):
    root = Path(root)
    current = _clock(now)
    result = {'schema_version': 1, 'as_of': current.isoformat(), 'status': 'unchecked', 'codes': {},
              'basis': 'theoretical_exdate_close_reinvested', 'source_error_count': 0}
    try:
        import corporate_actions
        source = corporate_actions.load(root=root, now=current)
        if not isinstance(source.get('codes'), dict) or not isinstance(source.get('errors'), list):
            raise ValueError('Invalid source projection')
        result['source_error_count'] = len(source['errors'])
        for code, item in source['codes'].items():
            if (not isinstance(code, str) or not re.fullmatch(r'[0-9]{4,6}', code)
                    or not isinstance(item, dict) or type(item.get('complete')) is not bool
                    or not isinstance(item.get('missing'), list) or not isinstance(item.get('events'), list)
                    or (item['complete'] and item['missing'])):
                raise ValueError('Invalid source coverage')
            raw = _json((root / 'watch_cache/prices' / (code + '.json')).read_bytes())
            board = item.get('board')
            from walkforward import _day
            cutoff = current.date() - timedelta(days=int(current.time() < time(16)))
            if not isinstance(raw, dict):
                raise ValueError('Expected a closing-price map')
            eligible = sorted(day for day in raw if _day(day) <= cutoff)
            checked_start, checked_end = item.get('start'), item.get('end')
            if checked_start is not None:
                _day(checked_start)
            if checked_end is not None:
                _day(checked_end)
            window_matches = (bool(eligible) and checked_start == eligible[0] and checked_end == eligible[-1])
            coverage = item['complete'] and window_matches
            calculated = compute(raw, item['events'], coverage_complete=coverage,
                                 code=code, board=board if board in ('twse', 'tpex') else None, as_of=current)
            if item['complete'] and not window_matches:
                calculated.update(status='insufficient', reason='price_window_changed', series={}, ledger=[])
            if board not in ('twse', 'tpex'):
                calculated.update(status='insufficient', reason='unknown_board', series={}, ledger=[])
            events = []
            for event in item['events']:
                # Only known scalar fields enter the report, never source HTML.
                if not isinstance(event, dict) or event.get('code') != code:
                    raise ValueError('Invalid source event')
                day = event['day']
                _day(day)
                if day > current.date().isoformat():
                    continue
                values = {}
                for key in ('pre_close', 'reference', 'cash', 'shares'):
                    value = event.get(key)
                    values[key] = None if value is None else _number(value, positive=key in ('pre_close', 'reference', 'shares'))
                kind = event.get('kind')
                if kind not in ('dividends', 'reduction', 'par_value', 'etf_split'):
                    kind = 'other'
                events.append({'day': day, 'kind': kind, **values,
                               'unsupported': event.get('unsupported_reason') is not None or kind == 'other'})
            result['codes'][code] = {**calculated, 'board': board if board in ('twse', 'tpex') else None,
                                     'source_complete': coverage and board in ('twse', 'tpex'),
                                     'missing_count': len(item['missing']) + int(item['complete'] and not window_matches) + int(board not in ('twse', 'tpex') and 'unknown_board' not in item['missing']),
                                     'events': sorted(events, key=lambda row: row['day'])}
        values = list(result['codes'].values())
        available = sum(row['status'] == 'available' for row in values)
        result['status'] = ('available' if available == len(values) else 'partial' if available else 'insufficient') if values else 'unchecked'
        return result
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, AttributeError):
        return {**result, 'status': 'invalid', 'codes': {}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    report = build(args.root)
    atomic_write(args.root / 'watch_cache/stock_action_report.json', json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n')
    print(json.dumps({'status': report['status'], 'codes': {key: {'status': row['status'], 'events': len(row['events']), 'missing': row['missing_count']} for key, row in report['codes'].items()}}))
    return int(report['status'] == 'invalid')


if __name__ == '__main__':
    raise SystemExit(main())

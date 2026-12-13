"""Reproducible synthetic comparison with an independent share-and-cash ledger."""
import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
from random import Random

from actions_math import compute
from daily_common import ROOT, atomic_write


def sample(seed):
    rng = Random(seed)
    days = []
    cursor = date(2024, 1, 2)
    while len(days) < 25:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    prices, events, expected = {days[0]: [100.0]}, [], {days[0]: 100.0}
    with localcontext() as ctx:
        ctx.prec = 80
        holdings = Decimal(1)
        previous = Decimal(100)
        for i, day in enumerate(days[1:], 1):
            kind, ratio, percent = rng.choice([
                ('dividends', 1, .04), ('dividends', 1.2, .02), ('dividends', 1.05, 0),
                ('reduction', .8, .08), ('reduction', .95, 0), ('par_value', 2, 0),
                ('etf_split', .5, 0), ('etf_split', 4, 0)])
            cash = float(previous) * percent
            reference = (float(previous) - cash) / ratio
            close = reference * (1 + rng.choice([-.02, 0, 0, .01, .03]))
            prices[day] = [close, 1000 + i, close * (1000 + i)]
            events.append({'day': day, 'code': '9876', 'board': 'twse' if i % 2 else 'tpex',
                           'kind': kind, 'pre_close': float(previous), 'reference': reference,
                           'cash': cash, 'shares': ratio, 'unsupported_reason': None, 'source': 'synthetic'})
            # Independent accounting: pay the old-holder entitlement, change
            # share count, then reinvest the cash at the observed close.
            dividend = holdings * Decimal.from_float(cash)
            holdings *= Decimal.from_float(float(ratio))
            wealth = holdings * Decimal.from_float(close) + dividend
            expected[day] = float(wealth)
            holdings += dividend / Decimal.from_float(close)
            previous = Decimal.from_float(close)
    result = compute(prices, events, coverage_complete=True, code='9876', board='twse',
                     as_of=datetime.fromisoformat(days[-1] + 'T17:00:00+08:00'))
    if result['status'] != 'available' or len(result['ledger']) != len(days):
        raise ValueError('Synthetic calculation unavailable')
    before = max(abs(result['price_series'][day] - expected[day]) for day in days)
    after = max(abs(result['series'][day] - expected[day]) for day in days)
    if after > 1e-9:
        raise ValueError('Independent holdings ledger mismatch')
    encoded = json.dumps([prices, events], sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return {'seed': seed, 'input_sha256': hashlib.sha256(encoded).hexdigest(),
            'levels': len(days), 'events': len(events), 'before_error': before, 'after_error': after}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--holdout-seed', type=int, required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'watch_cache/actions_math_replay.json')
    args = parser.parse_args()
    if abs(args.holdout_seed) in (193051, 283927):
        raise ValueError('Holdout must be independent')
    paired = [sample(seed) for seed in (193051, 283927)]
    holdout = sample(args.holdout_seed)
    def group(rows, key):
        return {'samples': [r['input_sha256'] for r in rows],
                'metrics': {'max_wealth_error': max(r[key] for r in rows)}}
    report = {'targets': {'max_wealth_error': ['max', 1e-9]},
              'before': group(paired, 'before_error'), 'after': group(paired, 'after_error'),
              'holdout': group([holdout], 'after_error'), 'cases': [*paired, holdout],
              'basis': 'Before: original price only. After: theoretical entitlement wealth.',
              'source': 'synthetic', 'scope': 'Numerical accounting only; not model accuracy or investment efficacy.',
              'source_sha256': hashlib.sha256(Path(__file__).with_name('actions_math.py').read_bytes()).hexdigest()}
    atomic_write(args.output, json.dumps(report, indent=2, allow_nan=False) + '\n')
    print(json.dumps({'paired_max_error': report['after']['metrics'], 'holdout_max_error': report['holdout']['metrics']}))


if __name__ == '__main__':
    main()

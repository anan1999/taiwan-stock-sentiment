"""Theoretical close-reinvested shareholder wealth from explicit corporate actions."""
from datetime import datetime, time, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
import math
import re

from daily_common import TAIPEI
from walkforward import _day

KINDS = {'dividends', 'reduction', 'par_value', 'etf_split'}


def _clock(value):
    if value is None:
        return datetime.now(TAIPEI)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('Expected an aware action cutoff')
    return value.astimezone(TAIPEI)


def _number(value, *, positive=False):
    if type(value) not in (int, float):
        raise ValueError('Expected finite numeric action data')
    try:
        value = float(value)
    except (OverflowError, ValueError):
        raise ValueError('Expected finite numeric action data') from None
    if not math.isfinite(value) or (value <= 0 if positive else value < 0):
        raise ValueError('Expected nonnegative finite action data')
    return value


def _decimal(value):
    return Decimal.from_float(value)


def _float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError('Wealth outside representable positive range')
    return number


def compute(prices, events, *, coverage_complete=False, code=None, board=None, as_of=None):
    """Return a separate base-100 series; never modify original prices or volumes.

    Cash and post-event shares are per pre-event share. Cash is hypothetically
    reinvested at the ex-date close; payment dates, taxes and trading frictions
    are not represented. A known unsupported action blocks the entire window.
    """
    result = {'status': 'invalid', 'reason': None, 'series': {}, 'price_series': {},
              'ledger': [], 'problems': [], 'event_count': 0}
    try:
        if (not isinstance(code, str) or not re.fullmatch(r'[0-9]{4,6}', code)
                or (board is not None and board not in ('twse', 'tpex'))
                or type(coverage_complete) is not bool
                or not isinstance(prices, dict) or not isinstance(events, list)):
            raise ValueError('Invalid action computation input')
        current = _clock(as_of)
        cutoff = current.date() - timedelta(days=int(current.time() < time(16)))
        closes = {}
        for day, row in prices.items():
            parsed = _day(day)
            if isinstance(row, (list, tuple)):
                if not row:
                    raise ValueError('Invalid closing-price row')
                row = row[0]
            close = _number(row, positive=True)
            if parsed <= cutoff:
                closes[day] = close
        closes = dict(sorted(closes.items()))
        with localcontext() as ctx:
            ctx.prec = 80
            if closes:
                anchor = _decimal(next(iter(closes.values())))
                result['price_series'] = {day: _float(100 * _decimal(value) / anchor) for day, value in closes.items()}
        if not coverage_complete:
            result.update(status='insufficient', reason='incomplete_action_coverage')
            return result
        if board not in ('twse', 'tpex'):
            result.update(status='insufficient', reason='unknown_board')
            return result
        if len(closes) < 2:
            result.update(status='insufficient', reason='insufficient_prices')
            return result
        first, last = next(iter(closes)), next(reversed(closes))
        relevant = {}
        for event in events:
            if not isinstance(event, dict) or not isinstance(event.get('code'), str):
                raise ValueError('Invalid action identity')
            # Other securities can occur in the same market-wide source file.
            if event['code'] != code:
                continue
            day = event.get('day')
            _day(day)
            if not first < day <= last:
                continue
            if day in relevant:
                raise ValueError('Duplicate corporate-action date')
            relevant[day] = event
        result['event_count'] = len(relevant)
        problems = []
        for day, event in sorted(relevant.items()):
            if event.get('unsupported_reason') is not None or event.get('kind') not in KINDS:
                problems.append({'day': day, 'reason': 'unsupported_action'})
            elif day not in closes:
                problems.append({'day': day, 'reason': 'missing_action_close'})
        if problems:
            unsupported = any(p['reason'] == 'unsupported_action' for p in problems)
            result.update(status='unsupported' if unsupported else 'insufficient',
                          reason=problems[0]['reason'], problems=problems)
            return result
        levels, ledger = {}, []
        with localcontext() as ctx:
            ctx.prec = 80
            level = Decimal(100)
            previous = None
            for day, close in closes.items():
                cash, shares, kind = 0.0, 1.0, None
                factor = Decimal(1)
                if previous is not None:
                    event = relevant.get(day)
                    if event:
                        if event.get('board') not in ('twse', 'tpex'):
                            raise ValueError('Invalid event market')
                        pre = _number(event.get('pre_close'), positive=True)
                        reference = _number(event.get('reference'), positive=True)
                        cash = _number(event.get('cash'))
                        shares = _number(event.get('shares'), positive=True)
                        if not math.isclose(pre, previous, rel_tol=1e-10, abs_tol=1e-8):
                            result.update(status='insufficient', reason='pre_close_mismatch',
                                          problems=[{'day': day, 'reason': 'pre_close_mismatch'}])
                            return result
                        expected = (Fraction(pre) - Fraction(cash)) / Fraction(shares)
                        # Official displayed references can be truncated to cents;
                        # opening tick prices are deliberately not used here.
                        if expected <= 0 or abs(expected - Fraction(reference)) > Fraction(11, 1000):
                            raise ValueError('Action cash/shares disagree with official reference')
                        kind = event['kind']
                    factor = (_decimal(close) * _decimal(shares) + _decimal(cash)) / _decimal(previous)
                    level *= factor
                levels[day] = _float(level)
                ledger.append({'day': day, 'close': close, 'cash': cash, 'shares': shares,
                               'factor': _float(factor), 'level': levels[day], 'event_kind': kind})
                previous = close
        result.update(status='available', series=levels, ledger=ledger)
        return result
    except (ValueError, TypeError, OverflowError, ArithmeticError, KeyError):
        # A partially built curve must never be published as an adjusted return.
        result.update(status='invalid', reason='invalid_input', series={}, ledger=[])
        return result

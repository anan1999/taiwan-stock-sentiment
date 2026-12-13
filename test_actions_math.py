"""Offline checks for unadjusted price and theoretical shareholder returns."""

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from random import Random
from unittest import TestCase

from actions_math import compute


CODE = '9876'
BOARD = 'twse'
FIRST = '2025-02-06'
SECOND = '2025-02-07'
THIRD = '2025-02-10'
FOURTH = '2025-02-11'
TAIPEI = timezone(timedelta(hours=8))
AS_OF = datetime(2025, 2, 11, 17, tzinfo=TAIPEI)


def action(**changes):
    return {
        'day': SECOND,
        'code': CODE,
        'board': BOARD,
        'kind': 'dividends',
        'pre_close': 100.0,
        'reference': 90.0,
        'cash': 10.0,
        'shares': 1.0,
        'unsupported_reason': None,
        'source': 'twse_dividends',
        **changes,
    }


def calculate(prices, events, *, complete=True, as_of=AS_OF, board=BOARD):
    return compute(prices, events, coverage_complete=complete, code=CODE, board=board,
                   as_of=as_of)


class CorporateActionMathTests(TestCase):
    def assertLevel(self, result, day, wealth, price):
        self.assertEqual(result['status'], 'available')
        self.assertAlmostEqual(result['series'][day], wealth)
        self.assertAlmostEqual(result['price_series'][day], price)

    def assertUnavailable(self, result):
        self.assertNotEqual(result['status'], 'available')
        self.assertEqual(result['series'], {})

    def test_cash_dividend_counts_the_actual_close_and_one_cash_entitlement(self):
        # A shareholder enters at 100. The stock goes ex-dividend for 10 and closes
        # above the exchange reference at 95. Reinvesting at 95 gives wealth 105.
        result = calculate({FIRST: 100, SECOND: 95, THIRD: 114}, [action()])
        self.assertLevel(result, FIRST, 100, 100)
        self.assertLevel(result, SECOND, 105, 95)
        self.assertLevel(result, THIRD, 126, 114)
        self.assertLevel(calculate({FIRST: 100, SECOND: 90}, [action()]), SECOND, 100, 90)
        self.assertEqual(result['event_count'], 1)
        self.assertEqual([entry['day'] for entry in result['ledger']], [FIRST, SECOND, THIRD])
        entry = result['ledger'][1]
        expected = {'day': SECOND, 'close': 95, 'cash': 10, 'shares': 1,
                    'factor': 1.05, 'level': 105, 'event_kind': 'dividends'}
        self.assertEqual(entry.keys(), expected.keys())
        for key, value in expected.items():
            if isinstance(value, (float, int)):
                self.assertAlmostEqual(entry[key], value)
            else:
                self.assertEqual(entry[key], value)

    def test_bonus_shares_cash_reduction_and_split_conserve_wealth_at_reference(self):
        cases = (
            ('dividends', 80, 4, 1.2),
            ('reduction', 110, 12, 0.8),
            ('par_value', 50, 0, 2),
            ('etf_split', 200, 0, 0.5),
        )
        for kind, close, cash, shares in cases:
            with self.subTest(kind=kind):
                event = action(kind=kind, reference=close, cash=cash, shares=shares,
                               source='twse_' + kind)
                self.assertLevel(calculate({FIRST: 100, SECOND: close}, [event]),
                                 SECOND, 100, close)

    def test_same_exchange_reference_different_entitlements(self):
        # Both actions have a reference of 80. The actual close is 88. The cash
        # stays fixed at 20 for the first action, while 1.25 shares all move to 88.
        prices = {FIRST: 100, SECOND: 88}
        cash = action(reference=80, cash=20)
        bonus = action(reference=80, cash=0, shares=1.25)
        self.assertLevel(calculate(prices, [cash]), SECOND, 108, 88)
        self.assertLevel(calculate(prices, [bonus]), SECOND, 110, 88)

    def test_compounds_actions_in_trading_order_on_unmodified_input(self):
        prices = {THIRD: 110, FIRST: 100, FOURTH: 121, SECOND: 80}
        events = [
            action(day=THIRD, kind='reduction', pre_close=80, reference=95,
                   cash=4, shares=0.8, source='twse_reduction'),
            action(reference=80, cash=4, shares=1.2),
        ]
        original_prices, original_events = deepcopy((prices, events))
        result = calculate(prices, events)
        self.assertLevel(result, SECOND, 100, 80)
        self.assertLevel(result, THIRD, 115, 110)
        self.assertLevel(result, FOURTH, 126.5, 121)
        self.assertEqual(prices, original_prices)
        self.assertEqual(events, original_events)

    def test_verified_zero_action_window_matches_normalized_price(self):
        prices = {FIRST: 50, SECOND: 55, THIRD: 52}
        result = calculate(prices, [])
        self.assertLevel(result, FIRST, 100, 100)
        self.assertLevel(result, SECOND, 110, 110)
        self.assertLevel(result, THIRD, 104, 104)

    def test_watch_cache_close_rows_and_prior_venue_events_are_supported(self):
        prices = {FIRST: [100, 45, 14000], SECOND: [90, 3, 9000]}
        result = calculate(prices, [action(board='tpex', source='tpex_dividends')])
        self.assertLevel(result, SECOND, 100, 90)

    def test_close_time_excludes_today_and_future_until_the_eligible_close(self):
        prices = {FIRST: 100, SECOND: 99, THIRD: 89, FOURTH: 85}
        events = [
            action(day=THIRD, pre_close=99, reference=89),
            action(day=FOURTH, pre_close=89, unsupported_reason='spinoff'),
        ]
        before = calculate(prices, events, as_of=datetime(2025, 2, 10, 7, 59, tzinfo=timezone.utc))
        self.assertLevel(before, SECOND, 99, 99)
        self.assertEqual(list(before['series']), [FIRST, SECOND])
        self.assertEqual(before['event_count'], 0)
        after = calculate(prices, events, as_of=datetime(2025, 2, 10, 8, tzinfo=timezone.utc))
        self.assertLevel(after, THIRD, 99, 89)
        self.assertNotIn(FOURTH, after['series'])
        self.assertEqual(after['event_count'], 1)

    def test_one_close_can_display_price_but_cannot_measure_performance(self):
        result = calculate({FIRST: 90}, [])
        self.assertEqual(result['status'], 'insufficient')
        self.assertUnavailable(result)
        self.assertEqual(result['price_series'], {FIRST: 100})

    def test_missing_history_never_becomes_a_zero_action_window(self):
        prices = {FIRST: 100, SECOND: 90}
        for events in ([], [action()]):
            with self.subTest(event_count=len(events)):
                result = calculate(prices, events, complete=False)
                self.assertEqual(result['status'], 'insufficient')
                self.assertUnavailable(result)
                self.assertAlmostEqual(result['price_series'][SECOND], 90)
        self.assertUnavailable(calculate(prices, [], complete=1))

    def test_unknown_listing_venue_does_not_produce_theory_even_with_coverage(self):
        prices = {FIRST: 100, SECOND: 90}
        result = calculate(prices, [action()], board=None)
        self.assertEqual(result['status'], 'insufficient')
        self.assertEqual(result['reason'], 'unknown_board')
        self.assertUnavailable(result)
        self.assertEqual(result['price_series'], {FIRST: 100, SECOND: 90})
        incomplete = calculate(prices, [action()], complete=False, board=None)
        self.assertEqual(incomplete['status'], 'insufficient')
        self.assertUnavailable(incomplete)

    def test_entry_on_ex_date_does_not_grant_prior_shareholder_cash(self):
        prices = {FIRST: 90, SECOND: 99}
        result = calculate(prices, [action(day=FIRST)])
        self.assertLevel(result, FIRST, 100, 100)
        self.assertLevel(result, SECOND, 110, 110)

    def test_excludes_actions_outside_the_window_or_for_another_code(self):
        prices = {FIRST: 100, SECOND: 95}
        result = calculate(prices, [
            action(day='2025-02-05', unsupported_reason='spinoff'),
            action(day=THIRD, unsupported_reason='cash_rights'),
            action(code='9877', day='invalid', cash=float('nan')),
            action(),
        ])
        self.assertLevel(result, SECOND, 105, 95)

    def test_unmatched_ex_date_and_prior_close_make_theory_unavailable(self):
        cases = (
            ({FIRST: 100, THIRD: 90}, action()),
            ({FIRST: 99, SECOND: 90}, action()),
        )
        for prices, event in cases:
            with self.subTest(prices=prices):
                self.assertUnavailable(calculate(prices, [event]))

    def test_documented_unsupported_action_blocks_theory_for_the_window(self):
        prices = {FIRST: 100, SECOND: 90, THIRD: 95}
        for reason in ('cash_rights', 'employee_allocation', 'spinoff'):
            with self.subTest(reason=reason):
                result = calculate(prices, [action(unsupported_reason=reason)])
                self.assertEqual(result['status'], 'unsupported')
                self.assertUnavailable(result)
                self.assertAlmostEqual(result['price_series'][THIRD], 95)

    def test_same_code_and_ex_date_cannot_be_counted_twice(self):
        prices = {FIRST: 100, SECOND: 90}
        for second in (action(), action(cash=1, source='tpex_dividends')):
            with self.subTest(second=second):
                self.assertUnavailable(calculate(prices, [action(), second]))

    def test_invalid_relevant_event_and_invalid_price_are_rejected(self):
        prices = {FIRST: 100, SECOND: 90}
        for changes in (
            {'day': '2025-02-29'}, {'day': '20250207'}, {'day': '2025-02-07T00:00:00'},
            {'cash': -0.01}, {'cash': True}, {'cash': float('nan')},
            {'shares': 0}, {'shares': -0.1}, {'shares': True}, {'shares': float('inf')},
            {'pre_close': True}, {'pre_close': 0}, {'reference': float('nan')},
        ):
            with self.subTest(changes=changes):
                self.assertUnavailable(calculate(prices, [action(**changes)]))
        for close in (0, -1, True, float('nan'), float('inf')):
            with self.subTest(close=close):
                self.assertUnavailable(calculate({FIRST: 100, SECOND: close}, []))

    def test_overflow_cannot_emit_a_finite_looking_partial_index(self):
        prices = {FIRST: 100, SECOND: 90, THIRD: 1e308}
        event = action(day=THIRD, pre_close=90, reference=45, cash=0, shares=2)
        self.assertUnavailable(calculate(prices, [event]))

    def test_intermediate_entitlement_overflow_does_not_hide_a_finite_index(self):
        prices = {FIRST: 1e308, SECOND: 1e308}
        event = action(pre_close=1e308, reference=5e307, cash=0, shares=2)
        self.assertLevel(calculate(prices, [event]), SECOND, 200, 100)

    def test_reference_rounding_is_allowed_but_unit_errors_block_theory(self):
        prices = {FIRST: 40.15, SECOND: 43.00}
        reduction = action(kind='reduction', pre_close=40.15, reference=41.73,
                           cash=0.50, shares=0.95, source='twse_reduction')
        self.assertLevel(calculate(prices, [reduction]), SECOND,
                         (43 * 0.95 + 0.5) * 100 / 40.15, 43 * 100 / 40.15)
        wrong_units = {**reduction, 'cash': 0, 'shares': 0.095}
        self.assertUnavailable(calculate(prices, [wrong_units]))

    def test_seeded_mixed_actions_match_an_independent_holdings_ledger(self):
        rng = Random(592071)
        first = date(2025, 1, 2)
        days = [first + timedelta(days=offset) for offset in range(30)]
        days = [day.isoformat() for day in days if day.weekday() < 5]
        starting_price = Decimal('81.25')
        prices = {days[0]: float(starting_price)}
        wealth = {days[0]: Decimal(100)}
        events = []
        held_shares = Decimal(1)
        previous = starting_price
        with localcontext() as ctx:
            ctx.prec = 60
            kinds = ['dividends', 'reduction', 'par_value', 'etf_split']
            for index, day in enumerate(days[1:]):
                kind = kinds[index] if index < len(kinds) else rng.choice(('', '', *kinds))
                cash = Decimal(0)
                multiplier = Decimal(1)
                if kind == 'dividends':
                    cash = Decimal(rng.randint(20, 525)) / 100
                    multiplier += Decimal(rng.randint(0, 150)) / 1000
                if kind == 'reduction':
                    cash = Decimal(rng.randint(275, 525)) / 100
                    multiplier = Decimal('0.8')
                if kind in ('par_value', 'etf_split'):
                    multiplier = rng.choice((Decimal(2), Decimal('0.5')))
                reference = max(Decimal(1), (previous - cash) / multiplier)
                close = (reference * Decimal(rng.randint(91, 109)) / 100).quantize(Decimal('.01'))
                prices[day] = float(close)
                if kind:
                    events.append(action(day=day, kind=kind, pre_close=float(previous),
                                         reference=float(reference), cash=float(cash),
                                         shares=float(multiplier), source='twse_' + kind))
                    delivered_shares = held_shares * multiplier
                    cash_received = held_shares * cash
                    held_shares = delivered_shares + cash_received / close
                wealth[day] = held_shares * close * 100 / starting_price
                previous = close
        self.assertEqual({event['kind'] for event in events},
                         {'dividends', 'reduction', 'par_value', 'etf_split'})
        result = calculate(prices, list(reversed(events)))
        self.assertEqual(result['event_count'], len(events))
        for day, level in wealth.items():
            with self.subTest(day=day):
                price_level = float(Decimal(str(prices[day])) * 100 / starting_price)
                self.assertLevel(result, day, float(level), price_level)

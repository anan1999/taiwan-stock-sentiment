"""Synthetic regressions for 25-delta TXO Black–76 skew."""
import math
from copy import deepcopy
from datetime import date, datetime, time
from statistics import NormalDist
from unittest import TestCase

from skew_math import black76_delta, black76_price, compute_skew, implied_vol


DAY = date(2025, 2, 6)
EXPIRY = date(2025, 2, 19)
FORWARD = 20000.0
NORMAL = NormalDist()


def time_to_expiry(day, expiry):
    valuation = datetime.combine(day, time(13, 45))
    settlement = datetime.combine(expiry, time(13, 30))
    return (settlement - valuation).total_seconds() / (365 * 24 * 3600)


def option(kind, absolute_delta, volatility, *, day=DAY, expiry=EXPIRY, rate=0.0):
    years = time_to_expiry(day, expiry)
    scaled_vol = volatility * math.sqrt(years)
    probability = absolute_delta if kind == 'C' else 1 - absolute_delta
    d1 = NORMAL.inv_cdf(probability)
    d2 = d1 - scaled_vol
    strike = FORWARD * math.exp(-scaled_vol * (d1 - scaled_vol / 2))
    if kind == 'C':
        undiscounted = FORWARD * NORMAL.cdf(d1) - strike * NORMAL.cdf(d2)
    else:
        undiscounted = strike * NORMAL.cdf(-d2) - FORWARD * NORMAL.cdf(-d1)
    premium = undiscounted * math.exp(-rate * years)
    return {
        'day': day.isoformat(), 'month': expiry.strftime('%Y%m'), 'expiry': expiry.isoformat(),
        'kind': kind, 'strike': strike, 'bid': premium * 0.99, 'ask': premium * 1.01,
        'volume': 10, 'open_interest': 100,
    }


def smile(*, day=DAY, expiry=EXPIRY, call=0.20, put=0.20, rate=0.0):
    return [
        option(kind, delta, iv, day=day, expiry=expiry, rate=rate)
        for kind, iv in (('C', call), ('P', put))
        for delta in (0.18, 0.29)
    ]


def future(*, day=DAY, expiry=EXPIRY):
    return {
        'day': day.isoformat(), 'month': expiry.strftime('%Y%m'),
        'bid': FORWARD - 2, 'ask': FORWARD + 2, 'volume': 99, 'open_interest': 1000,
    }


class Black76Test(TestCase):
    def test_known_at_the_money_and_discounted_put_call_parity(self):
        self.assertAlmostEqual(black76_price(100, 100, 1, 0.2, 'C'), 7.9655674554058)
        self.assertAlmostEqual(black76_delta(100, 100, 1, 0.2, 'C'), 0.539827837277)
        self.assertAlmostEqual(black76_delta(100, 100, 1, 0.2, 'P'), -0.460172162723)

        call = black76_price(110, 100, 0.75, 0.32, 'C', rate=0.04)
        put = black76_price(110, 100, 0.75, 0.32, 'P', rate=0.04)
        self.assertAlmostEqual(call - put, math.exp(-0.04 * 0.75) * 10)
        for kind, premium in (('C', call), ('P', put)):
            with self.subTest(kind=kind):
                self.assertAlmostEqual(implied_vol(premium, 110, 100, 0.75, kind, rate=0.04), 0.32)

    def test_rejects_premiums_outside_strict_no_arbitrage_bounds(self):
        cases = (
            (0, 100, 110, 'C'), (10, 100, 90, 'C'), (9, 100, 90, 'C'),
            (100, 100, 90, 'C'), (90, 100, 90, 'P'), (10, 100, 110, 'P'),
        )
        for premium, fwd, strike, kind in cases:
            with self.subTest(premium=premium, kind=kind, strike=strike):
                self.assertIsNone(implied_vol(premium, fwd, strike, 1, kind))

    def test_recovers_iv_for_a_premium_smaller_than_absolute_price_tolerance(self):
        # Scale the independently known 100-point ATM price by 1e-11.
        premium = 7.9655674554058e-11
        self.assertAlmostEqual(implied_vol(premium, 1e-9, 1e-9, 1, 'C'), 0.2, places=8)

    def test_rejects_invalid_model_inputs(self):
        for args in (
            (0, 100, 1, 0.2, 'C'), (100, -1, 1, 0.2, 'C'), (100, 100, 0, 0.2, 'C'),
            (100, 100, 1, math.nan, 'C'), (100, 100, 1, 0.2, 'X'),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    black76_price(*args)
                with self.assertRaises(ValueError):
                    black76_delta(*args)
        with self.assertRaises(ValueError):
            implied_vol(5, math.inf, 100, 1, 'C')


class ComputeSkewTest(TestCase):
    def test_flat_and_asymmetric_smile_using_futures_mid_and_exact_time(self):
        for put_vol, expected in ((0.20, 0), (0.30, 10), (0.15, -5)):
            with self.subTest(put_vol=put_vol):
                rows = smile(put=put_vol, rate=0.03)
                futures = [future()]
                before = deepcopy((rows, futures))
                report = compute_skew(rows, futures, DAY.isoformat(), rate=0.03)
                self.assertEqual(report['status'], 'ok')
                self.assertEqual(report['day'], DAY.isoformat())
                self.assertEqual(report['contract'], '202502')
                self.assertEqual(report['expiry'], EXPIRY.isoformat())
                self.assertEqual(report['forward'], FORWARD)
                self.assertAlmostEqual(report['t_years'], time_to_expiry(DAY, EXPIRY), places=12)
                self.assertAlmostEqual(report['call_iv25'], 0.2, places=6)
                self.assertAlmostEqual(report['put_iv25'], put_vol, places=6)
                self.assertAlmostEqual(report['skew_pp'], expected, places=5)
                self.assertEqual((rows, futures), before)

    def test_interpolates_in_absolute_delta_order(self):
        rows = [
            option('C', 0.19, 0.17), option('C', 0.28, 0.23),
            option('P', 0.14, 0.39), option('P', 0.28, 0.25),
        ]
        report = compute_skew(rows[::-1], [future()], DAY)

        self.assertEqual(report['status'], 'ok')
        self.assertAlmostEqual(report['call_iv25'], 0.21, places=6)
        self.assertAlmostEqual(report['put_iv25'], 0.28, places=6)
        self.assertAlmostEqual(report['skew_pp'], 7, places=5)

    def test_rejects_a_missing_bracket_or_wide_delta_gap(self):
        for put_deltas in ((0.15, 0.24), (0.26, 0.30), (0.10, 0.33)):
            with self.subTest(put_deltas=put_deltas):
                rows = smile()[:2] + [option('P', d, 0.25) for d in put_deltas]
                report = compute_skew(rows, [future()], DAY.isoformat())

                self.assertEqual(report['status'], 'insufficient')
                self.assertIsNone(report['put_iv25'])
                self.assertIsNone(report['skew_pp'])

    def test_missing_or_invalid_option_quote_never_contributes_to_skew(self):
        for changes in (
            {'bid': None}, {'bid': 0}, {'bid': 1, 'ask': 2}, {'bid': 3, 'ask': 2},
            {'volume': 0}, {'open_interest': 0}, {'open_interest': None},
            {'bid': FORWARD * 1.1, 'ask': FORWARD * 1.2},
        ):
            with self.subTest(changes=changes):
                rows = smile()
                rows[-1].update(changes)
                report = compute_skew(rows, [future()], DAY.isoformat())

                self.assertEqual(report['status'], 'insufficient')
                self.assertIsNone(report['skew_pp'])

    def test_future_quotes_require_liquidity_and_tight_spread(self):
        for changes in (
            {'bid': None}, {'ask': 0}, {'bid': FORWARD + 3},
            {'bid': FORWARD - 20, 'ask': FORWARD + 20},
            {'volume': 0}, {'open_interest': 0},
        ):
            with self.subTest(changes=changes):
                report = compute_skew(smile(), [future() | changes], DAY.isoformat())
                self.assertEqual(report['status'], 'insufficient')
                self.assertIsNone(report['skew_pp'])

    def test_filters_weeklies_and_rolls_when_front_month_expires_next_day(self):
        day = date(2025, 2, 18)
        march = date(2025, 3, 19)
        weekly = [row | {'month': '202502W4'} for row in smile(day=day, expiry=date(2025, 2, 26))]
        rows = smile(day=day) + weekly + smile(day=day, expiry=march)
        futures = [future(day=day), future(day=day, expiry=march)]
        report = compute_skew(rows, futures, day.isoformat())

        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['contract'], '202503')
        self.assertEqual(report['expiry'], march.isoformat())

    def test_keeps_front_month_even_if_quality_filters_leave_later_month_more_liquid(self):
        march = date(2025, 3, 19)
        rows = smile()[:2] + smile(expiry=march)
        report = compute_skew(rows, [future(), future(expiry=march)], DAY.isoformat())

        self.assertEqual(report['status'], 'insufficient')
        self.assertEqual(report['contract'], '202502')
        self.assertIsNone(report['skew_pp'])

    def test_missing_matching_future_advances_to_earliest_paired_month(self):
        march = date(2025, 3, 19)
        report = compute_skew(smile() + smile(expiry=march), [future(expiry=march)], DAY.isoformat())

        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['contract'], '202503')

    def test_wrong_day_rejected_for_both_data_sources(self):
        earlier = date(2025, 2, 5)
        self.assertRaises(ValueError, compute_skew, smile(day=earlier), [future()], DAY.isoformat())
        self.assertRaises(ValueError, compute_skew, smile(), [future(day=earlier)], DAY.isoformat())

    def test_inconsistent_expiration_cannot_form_a_valid_same_maturity_pair(self):
        for futures in (
            [future() | {'expiry': '2025-02-26'}],
            [future() | {'expiry': '2025-03-19'}],
        ):
            with self.subTest(futures=futures):
                report = compute_skew(smile(), futures, DAY.isoformat())
                self.assertEqual(report['status'], 'insufficient')
                self.assertEqual(report['reason'], 'expiry_mismatch')
                self.assertIsNone(report['skew_pp'])

    def test_accepts_locked_positive_bid_ask_and_matches_explicit_expiry(self):
        rows = smile()
        for row in rows:
            row['bid'] = row['ask'] = (row['bid'] + row['ask']) / 2
        futures = [future() | {'bid': FORWARD, 'ask': FORWARD, 'expiry': EXPIRY.isoformat()}]
        report = compute_skew(rows, futures, DAY)

        self.assertEqual(report['status'], 'ok')
        self.assertAlmostEqual(report['skew_pp'], 0, places=5)

    def test_at_the_money_call_brackets_target_near_half_delta(self):
        sigma = 0.2
        scaled_vol = sigma * math.sqrt(time_to_expiry(DAY, EXPIRY))
        atm_delta = NORMAL.cdf(scaled_vol / 2)
        atm_call = option('C', atm_delta, sigma) | {'strike': FORWARD}
        rows = [
            option('C', 0.43, sigma), atm_call,
            option('P', 0.485, sigma), option('P', 0.492, sigma),
        ]

        report = compute_skew(rows, [future()], DAY, target_delta=0.49)

        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['call_nodes'][-1]['strike'], FORWARD)
        self.assertGreater(report['call_nodes'][-1]['delta'], 0.5)
        self.assertAlmostEqual(report['skew_pp'], 0, places=6)

    def test_rejects_duplicate_quotes_and_inconsistent_option_expiry(self):
        rows = smile()
        for invalid_options, invalid_futures in (
            (rows + [rows[0]], [future()]),
            (rows, [future(), future()]),
            (rows[:3] + [rows[3] | {'expiry': '2025-02-26'}], [future()]),
        ):
            with self.subTest(options=len(invalid_options), futures=len(invalid_futures)):
                with self.assertRaises(ValueError):
                    compute_skew(invalid_options, invalid_futures, DAY)

"""Offline synthetic checks for daily equity and research inference."""

import math
import statistics
import unittest

from research_risk import benjamini_hochberg, block_bootstrap, equity_curve, risk_summary
from walkforward import evaluate


DAYS = (
    "2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09",
    "2025-01-10", "2025-01-13", "2025-01-14", "2025-01-15",
)
PRICES = {day: [close] for day, close in zip(DAYS, (90, 100, 50, 100, 200, 80, 120, 10))}
ZERO_COSTS = dict(fee_bps=0, tax_bps=0, slippage_bps=0)
WALKFORWARD_COSTS = dict(fee_bps=14.25, tax_bps=30, slippage_bps=5)


def trade(entry, exit, cost_factor=1.0):
    entry_price = PRICES[DAYS[entry]][0]
    exit_price = PRICES[DAYS[exit]][0]
    ratio = exit_price / entry_price
    return dict(
        entry_date=DAYS[entry], exit_date=DAYS[exit],
        entry_price=entry_price, exit_price=exit_price,
        gross=ratio - 1, net=ratio * cost_factor - 1,
    )


class EquityCurveTests(unittest.TestCase):
    def test_mark_to_market_drawdown_survives_full_recovery(self):
        curve = equity_curve([trade(1, 3)], PRICES, **ZERO_COSTS)

        self.assertEqual([row["date"] for row in curve], list(DAYS))
        self.assertEqual([row["equity"] for row in curve],
                         [1.0, 1.0, 0.5, 1.0, 1.0, 1.0, 1.0, 1.0])
        returns = [0.0, 0.0, -0.5, 1.0, 0.0, 0.0, 0.0, 0.0]
        self.assertEqual([row["return"] for row in curve], returns)

        summary = risk_summary(curve)
        self.assertEqual(summary["n_days"], len(DAYS))
        self.assertAlmostEqual(summary["total_return"], 0.0)
        self.assertAlmostEqual(summary["max_drawdown"], -0.5)
        self.assertAlmostEqual(summary["annualized_volatility"],
                               statistics.stdev(returns) * math.sqrt(252))

    def test_costs_and_compounding_across_cash_days(self):
        buy_cost = 1.001925
        sell_proceeds = 0.995075
        roundtrip_factor = sell_proceeds / buy_cost
        first_trade = trade(1, 3, roundtrip_factor)
        second_trade = trade(5, 6, roundtrip_factor)
        curve = equity_curve(
            [first_trade, second_trade], PRICES,
            start=DAYS[1], end=DAYS[6], **WALKFORWARD_COSTS,
        )

        self.assertEqual([row["date"] for row in curve], list(DAYS[1:7]))
        expected_equities = [
            1 / buy_cost,
            0.5 / buy_cost,
            roundtrip_factor,
            roundtrip_factor,
            roundtrip_factor / buy_cost,
            1.5 * roundtrip_factor ** 2,
        ]
        for row, expected in zip(curve, expected_equities):
            with self.subTest(date=row["date"]):
                self.assertAlmostEqual(row["equity"], expected)
        self.assertAlmostEqual(curve[0]["return"], 1 / buy_cost - 1)
        self.assertAlmostEqual(curve[3]["return"], 0.0)
        walkforward_terminal = (1 + first_trade["net"]) * (1 + second_trade["net"])
        self.assertAlmostEqual(curve[-1]["equity"], walkforward_terminal)
        self.assertAlmostEqual(math.prod(1 + row["return"] for row in curve),
                               walkforward_terminal)

    def test_terminal_equity_matches_walkforward_for_strategy_and_benchmark(self):
        training_days = ("2024-12-31", "2025-01-01", "2025-01-02", "2025-01-03")
        prices = {**dict.fromkeys(training_days, [100]), **PRICES}
        signals = [
            {"date": training_days[0], "value": -10},
            {"date": DAYS[0], "value": -10},
            {"date": DAYS[4], "value": 10},
        ]
        evaluation = evaluate(
            signals, prices, train_size=1, test_size=2, horizon=2,
            thresholds=(0,), min_train_trades=1, **WALKFORWARD_COSTS,
        )

        self.assertEqual(len(evaluation["trades"]), 1)
        self.assertEqual(len(evaluation["benchmark_trades"]), 2)
        for trade_key, result_key in (("trades", "net"), ("benchmark_trades", "benchmark")):
            with self.subTest(ledger=trade_key):
                curve = equity_curve(
                    evaluation[trade_key], prices,
                    start=DAYS[0], end=DAYS[-1], **WALKFORWARD_COSTS,
                )
                self.assertAlmostEqual(risk_summary(curve)["total_return"], evaluation[result_key])

    def test_cash_only_and_short_windows(self):
        curve = equity_curve([], PRICES, start=DAYS[3], end=DAYS[3], **ZERO_COSTS)
        self.assertEqual(curve, [{"date": DAYS[3], "equity": 1.0, "return": 0.0}])
        self.assertEqual(risk_summary(curve), dict(
            total_return=0.0, max_drawdown=0.0, annualized_volatility=None, n_days=1,
        ))
        self.assertEqual(risk_summary([]), dict(
            total_return=None, max_drawdown=None, annualized_volatility=None, n_days=0,
        ))

    def test_rejects_overlapping_or_out_of_window_trade(self):
        for second_trade in (trade(2, 5), trade(3, 5)):
            with self.subTest(entry=second_trade["entry_date"]):
                with self.assertRaises(ValueError):
                    equity_curve([trade(1, 3), second_trade], PRICES, **ZERO_COSTS)

        with self.assertRaises(ValueError):
            equity_curve([trade(1, 3)], PRICES, start=DAYS[2], **ZERO_COSTS)

    def test_rejects_missing_or_invalid_prices_during_holding(self):
        for day in DAYS[1:4]:
            with self.subTest(missing=day):
                prices = {key: value for key, value in PRICES.items() if key != day}
                with self.assertRaises(ValueError):
                    equity_curve([trade(1, 3)], prices, **ZERO_COSTS)

        for invalid in ([], [0], [float("nan")]):
            with self.subTest(invalid=invalid):
                prices = {**PRICES, DAYS[2]: invalid}
                with self.assertRaises(ValueError):
                    equity_curve([trade(1, 3)], prices, **ZERO_COSTS)

    def test_rejects_invalid_costs_dates_and_recorded_returns(self):
        invalid_costs = (
            dict(fee_bps=-1),
            dict(tax_bps=float("inf")),
            dict(slippage_bps=True),
            dict(fee_bps=9999, tax_bps=1),
        )
        for costs in invalid_costs:
            with self.subTest(costs=costs):
                with self.assertRaises(ValueError):
                    equity_curve([], PRICES, **{**ZERO_COSTS, **costs})

        with self.assertRaises(ValueError):
            equity_curve([], PRICES, start=DAYS[5], end=DAYS[2], **ZERO_COSTS)
        with self.assertRaises(ValueError):
            equity_curve([dict(trade(1, 3), net=0.1)], PRICES, **ZERO_COSTS)


class InferenceTests(unittest.TestCase):
    def test_block_bootstrap_is_seeded_and_preserves_observed_mean(self):
        returns = [0.01, 0.02, -0.01, 0.03, 0.0, -0.02, 0.04, 0.05]
        params = dict(block_size=2, samples=200, seed=19)
        result = block_bootstrap(returns, **params)

        self.assertEqual(result, block_bootstrap(returns, **params))
        self.assertEqual(result["n"], len(returns))
        self.assertAlmostEqual(result["mean"], statistics.mean(returns))
        self.assertLess(result["ci_low"], result["ci_high"])
        self.assertGreater(result["p_value"], 0.0)
        self.assertLessEqual(result["p_value"], 1.0)

    def test_block_bootstrap_underpowered_and_constant_series(self):
        result = block_bootstrap([0.01, 0.02, 0.03], block_size=2, samples=100)
        self.assertEqual(result["n"], 3)
        self.assertAlmostEqual(result["mean"], 0.02)
        for field in ("ci_low", "ci_high", "p_value"):
            self.assertIsNone(result[field])

        result = block_bootstrap([0.0] * 4, block_size=2, samples=100)
        self.assertEqual(result, dict(n=4, mean=0.0, ci_low=0.0, ci_high=0.0, p_value=1.0))

    def test_block_bootstrap_rejects_nonfinite_values_and_bad_parameters(self):
        for value in (float("nan"), float("inf"), float("-inf"), True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    block_bootstrap([0.0, value])

        for params in (dict(block_size=0), dict(samples=0), dict(seed=1.5)):
            with self.subTest(params=params):
                with self.assertRaises(ValueError):
                    block_bootstrap([0.0] * 10, **params)

    def test_benjamini_hochberg_restores_original_order_and_keeps_missing(self):
        adjusted = benjamini_hochberg([0.06, None, 0.01, 0.04, 0.9, 0.04])
        expected = [0.075, None, 0.05, 0.04 * 5 / 3, 0.9, 0.04 * 5 / 3]
        self.assertEqual(len(adjusted), len(expected))
        for index, expected_value in enumerate(expected):
            if expected_value is None:
                self.assertIsNone(adjusted[index])
            else:
                self.assertAlmostEqual(adjusted[index], expected_value)
        self.assertEqual(benjamini_hochberg([None, None]), [None, None])

    def test_benjamini_hochberg_rejects_invalid_p_values(self):
        for invalid in (-0.001, 1.001, float("nan"), float("inf"), True):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    benjamini_hochberg([0.01, None, invalid])


class BootstrapTieTest(unittest.TestCase):
    def test_theoretical_ties_are_counted(self):
        result=block_bootstrap([-0.3,0.1,0.2,0.1],block_size=1,samples=1,seed=22)
        self.assertEqual(result["p_value"],1.0)

if __name__ == "__main__":
    unittest.main()

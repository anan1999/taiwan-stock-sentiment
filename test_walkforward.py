"""Synthetic, offline checks for walk-forward threshold selection and trades."""

from datetime import date, timedelta
import unittest

from walkforward import evaluate


def market(size, closes=None):
    days = []
    day = date(2025, 1, 6)
    while len(days) < size:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    closes = closes or {}
    return days, {day: [closes.get(index, 100.0)] for index, day in enumerate(days)}


def signal_rows(days, values):
    return [{"date": day, "value": values.get(index, 100.0)} for index, day in enumerate(days)]


class WalkForwardTest(unittest.TestCase):
    def test_future_prices_and_signals_do_not_retune_first_fold(self):
        days, prices = market(16, {4: 120.0, 8: 110.0})
        values = {0: -30.0, 2: -10.0, 6: -10.0}
        settings = dict(
            train_size=6, test_size=4, horizon=1,
            thresholds=(-20, 0), min_train_trades=1,
        )
        prefix = evaluate(signal_rows(days[:10], values), prices, **settings)
        changed_prices = {**prices, days[8]: [50.0], days[12]: [500.0]}
        extended = evaluate(
            signal_rows(days[:14], {**values, 10: -30.0, 12: -10.0}),
            changed_prices,
            **settings,
        )

        self.assertEqual(len(prefix["folds"]), 1)
        self.assertEqual(len(extended["folds"]), 2)
        for result in (prefix, extended):
            fold = result["folds"][0]
            self.assertEqual(fold["threshold"], 0)
            self.assertEqual(fold["train_trades"], 2)
            self.assertEqual(fold["train_last_exit"], days[5])
            self.assertEqual(result["trades"][0]["signal_date"], days[6])
        self.assertAlmostEqual(prefix["trades"][0]["gross"], 0.10)
        self.assertAlmostEqual(extended["trades"][0]["gross"], -0.50)

    def test_training_exit_on_test_start_is_purged(self):
        days, prices = market(20, {4: 110.0, 10: 200.0})
        rows = signal_rows(days[:18], {1: -30.0, 7: -10.0, 10: -30.0})
        settings = dict(
            train_size=10, test_size=8, horizon=2,
            thresholds=(-20, 0), min_train_trades=1,
        )
        result = evaluate(rows, prices, **settings)
        fold = result["folds"][0]

        self.assertEqual(fold["train_end"], days[9])
        self.assertEqual(fold["test_start"], days[10])
        self.assertEqual(fold["train_last_exit"], days[9])
        self.assertEqual(fold["train_eligible"], 7)
        self.assertEqual(fold["train_trades"], 1)
        self.assertEqual(fold["threshold"], -20)
        shifted = evaluate(rows, prices, **{**settings, "train_size": 11})
        self.assertEqual(shifted["folds"][0]["train_last_exit"], days[10])
        self.assertEqual(shifted["folds"][0]["train_trades"], 2)
        self.assertEqual(shifted["folds"][0]["threshold"], 0)

    def test_weekend_signals_that_share_an_entry_trade_once(self):
        days, prices = market(14)
        friday = date.fromisoformat(days[4])
        weekend = [(friday + timedelta(days=offset)).isoformat() for offset in (1, 2)]
        rows = signal_rows(days[:9], {0: -30.0, 4: -30.0})
        rows.extend({"date": day, "value": -30.0} for day in weekend)
        result = evaluate(
            rows, prices, train_size=4, test_size=7, horizon=2,
            thresholds=(0,), min_train_trades=1,
        )

        self.assertEqual(len(result["trades"]), 1)
        trade = result["trades"][0]
        self.assertEqual(trade["signal_date"], days[4])
        self.assertEqual(trade["entry_date"], days[5])
        self.assertEqual(trade["exit_date"], days[7])

    def test_holdings_do_not_overlap_across_folds(self):
        days, prices = market(16)
        result = evaluate(
            signal_rows(days[:12], dict.fromkeys(range(12), -30.0)),
            prices, train_size=4, test_size=4, horizon=2,
            thresholds=(0,), min_train_trades=1,
        )

        self.assertEqual([fold["threshold"] for fold in result["folds"]], [0, 0])
        self.assertEqual([trade["signal_date"] for trade in result["trades"]],
                         [days[4], days[7], days[10]])
        for trades in (result["trades"], result["benchmark_trades"]):
            for previous, current in zip(trades, trades[1:]):
                self.assertGreater(current["entry_date"], previous["exit_date"])

    def test_costs_apply_to_both_sides_and_returns_compound(self):
        days, prices = market(13, {7: 110.0, 8: 125.0})
        result = evaluate(
            signal_rows(days[:10], {0: -30.0, 4: -30.0, 7: -30.0}),
            prices, train_size=4, test_size=6, horizon=2,
            thresholds=(0,), min_train_trades=1,
            fee_bps=14.25, tax_bps=30, slippage_bps=5,
        )

        self.assertEqual(len(result["trades"]), 2)
        first, second = result["trades"]
        self.assertEqual((first["entry_price"], first["exit_price"]), (100.0, 110.0))
        self.assertEqual((second["entry_price"], second["exit_price"]), (125.0, 100.0))
        buy_cost = 1.001925
        sell_proceeds = 0.995075
        first_net_factor = 1.10 * sell_proceeds / buy_cost
        second_net_factor = 0.80 * sell_proceeds / buy_cost
        self.assertAlmostEqual(first["gross"], 0.10)
        self.assertAlmostEqual(second["gross"], -0.20)
        self.assertAlmostEqual(first["net"], first_net_factor - 1)
        self.assertAlmostEqual(second["net"], second_net_factor - 1)
        self.assertAlmostEqual(result["gross"], -0.12)
        self.assertAlmostEqual(result["net"], first_net_factor * second_net_factor - 1)
        self.assertAlmostEqual(result["benchmark"], result["net"])

    def test_missing_prices_do_not_shift_entry_or_exit_forward(self):
        days, prices = market(13)
        rows = signal_rows(days[:9], {0: -30.0, 4: -30.0})
        settings = dict(
            train_size=4, test_size=5, horizon=2,
            thresholds=(0,), min_train_trades=1,
        )
        complete = evaluate(rows, prices, **settings)
        self.assertEqual(complete["trades"][0]["exit_date"], days[7])

        cases = [
            ("missing entry", {day: row for day, row in prices.items() if day != days[5]}),
            ("missing day during holding", {day: row for day, row in prices.items() if day != days[6]}),
            ("zero entry", {**prices, days[5]: [0.0]}),
            ("nonfinite exit", {**prices, days[7]: [float("nan")]}),
        ]
        for name, incomplete in cases:
            with self.subTest(case=name):
                result = evaluate(rows, incomplete, **settings)
                self.assertEqual(result["folds"][0]["threshold"], 0)
                self.assertEqual(result["trades"], [])
                self.assertIsNone(result["net"])

    def test_no_sample_and_insufficient_training_returns_are_unavailable(self):
        days, prices = market(13)
        settings = dict(
            train_size=4, test_size=5, horizon=2,
            thresholds=(0,), min_train_trades=2,
        )
        no_signals = evaluate([], prices, **settings)
        insufficient = evaluate(
            signal_rows(days[:9], {0: -30.0, 4: -30.0}), prices, **settings,
        )

        self.assertEqual(no_signals["folds"], [])
        self.assertEqual(len(insufficient["folds"]), 1)
        self.assertIsNone(insufficient["folds"][0]["threshold"])
        for result in (no_signals, insufficient):
            self.assertEqual(result["trades"], [])
            self.assertEqual(result["benchmark_trades"], [])
            for field in ("gross", "net", "benchmark"):
                self.assertIsNone(result[field])


if __name__ == "__main__":
    unittest.main()

"""Offline checks for like-for-like price and total-return research."""

from datetime import date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from daily_common import TAIPEI
from research_report import attach_risk
from total_return_research import align_series, build_report, compare_dataset


def market():
    days = []
    day = date(2025, 1, 6)
    while len(days) < 12:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    raw = {day: [100.0, 99999, 987654321] for day in days}
    levels = {day: 100.0 + index for index, day in enumerate(days)}
    return days, raw, levels


SETTINGS = dict(
    train_size=6, test_size=4, horizon=1, thresholds=(-20, 0), min_train_trades=1,
    fee_bps=0, tax_bps=0, slippage_bps=0,
)


def dataset(days):
    values = {0: -30, 2: -10, 4: -10, 6: -30, 8: -30}
    return {
        "mode": "point_in_time",
        "private": "synthetic private text for comparison",
        "signals": [{"date": day, "value": values.get(index, 100)}
                    for index, day in enumerate(days[:10])],
    }


class TotalReturnAlignmentTests(TestCase):
    def test_close_only_on_same_calendar_ignores_total_return_outside_raw_window(self):
        days, raw, levels = market()
        levels.update({"2025-01-03": 99.0, "2025-01-22": 112.0})
        aligned = align_series(raw, levels)
        self.assertEqual(aligned["status"], "aligned")
        self.assertEqual(aligned["price"], {day: [100.0] for day in days})
        self.assertEqual(aligned["total_return"], {day: [levels[day]] for day in days})
        coverage = aligned["coverage"]
        self.assertEqual(coverage["matched_days"], len(days))
        self.assertEqual(coverage["extra_total_return_dates"], ["2025-01-03", "2025-01-22"])

    def test_union_retains_holes_from_either_series(self):
        days, raw, levels = market()
        missing_price, missing_level = days[4:6]
        del raw[missing_price]
        del levels[missing_level]
        result = align_series(raw, levels)
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(sorted(result["price"]), days)
        self.assertEqual(sorted(result["total_return"]), days)
        self.assertEqual(result["price"][missing_price], [None])
        self.assertEqual(result["total_return"][missing_price], [levels[missing_price]])
        self.assertEqual(result["price"][missing_level], [100.0])
        self.assertEqual(result["total_return"][missing_level], [None])
        coverage = result["coverage"]
        self.assertEqual(coverage["calendar_days"], len(days))
        self.assertEqual(coverage["matched_days"], len(days) - 2)
        self.assertEqual(coverage["missing_price_dates"], [missing_price])
        self.assertEqual(coverage["missing_total_return_dates"], [missing_level])


class TotalReturnComparisonTests(TestCase):
    def test_costs_and_calendar_shared_but_threshold_and_marking_use_each_basis(self):
        days, raw, levels = market()
        costs = dict(fee_bps=14.25, tax_bps=30, slippage_bps=5)
        result = compare_dataset(dataset(days), raw, levels, **{**SETTINGS, **costs})
        self.assertEqual(result["status"], "compared")
        self.assertEqual(set(result["bases"]), {"price", "total_return"})
        price = result["bases"]["price"]
        total = result["bases"]["total_return"]
        price_ev, total_ev = price["evaluation"], total["evaluation"]
        self.assertEqual(price_ev["params"], total_ev["params"])
        self.assertEqual({key: price_ev["params"][key] for key in costs}, costs)
        self.assertEqual(len(price_ev["folds"]), 1)
        self.assertEqual(len(total_ev["folds"]), 1)
        price_fold = price_ev["folds"][0]
        total_fold = total_ev["folds"][0]
        self.assertEqual(price_fold["threshold"], -20)
        self.assertEqual(total_fold["threshold"], 0)
        for fold in (price_fold, total_fold):
            self.assertEqual(fold["train_start"], days[0])
            self.assertEqual(fold["train_end"], days[5])
            self.assertEqual(fold["test_start"], days[6])
            self.assertEqual(fold["test_end"], days[9])
            self.assertEqual(fold["train_last_exit"], days[5])
            self.assertEqual(fold["train_eligible"], 4)
        round_trip = (1 - 0.004925) / (1 + 0.001925)
        total_gross = (108.0 / 107.0) * (110.0 / 109.0)
        self.assertAlmostEqual(price_ev["gross"], 0.0)
        self.assertAlmostEqual(price_ev["net"], round_trip ** 2 - 1)
        self.assertAlmostEqual(total_ev["gross"], total_gross - 1)
        self.assertAlmostEqual(total_ev["net"], total_gross * round_trip ** 2 - 1)
        expected_trades = [(days[6], days[7], days[8]), (days[8], days[9], days[10])]
        for basis in (price, total):
            evaluation = basis["evaluation"]
            risk = basis["risk"]
            trades = [(row["signal_date"], row["entry_date"], row["exit_date"])
                      for row in evaluation["trades"]]
            self.assertEqual(trades, expected_trades)
            for curve_key, ledger, expected in (
                ("strategy_curve", "strategy", evaluation["net"]),
                ("benchmark_curve", "benchmark", evaluation["benchmark"]),
            ):
                self.assertEqual([row["date"] for row in risk[curve_key]], days[6:11])
                self.assertAlmostEqual(risk[ledger]["total_return"], expected)
        self.assertNotIn("synthetic private text", json.dumps(result, allow_nan=False))

    def test_common_risk_calendar_extends_to_the_later_basis_exit(self):
        days, raw, levels = market()
        data = dataset(days)
        data["signals"] = data["signals"][:8]
        # The looser threshold takes the first signal and skips the overlapping second.
        data["signals"][6]["value"] = -10
        data["signals"][7]["value"] = -30

        result = compare_dataset(data, raw, levels, **SETTINGS)
        self.assertEqual(result["risk_window_end"], days[9])
        price = result["bases"]["price"]
        total = result["bases"]["total_return"]
        self.assertEqual([trade["exit_date"] for trade in price["evaluation"]["trades"]], [days[9]])
        self.assertEqual([trade["exit_date"] for trade in total["evaluation"]["trades"]], [days[8]])
        for basis in (price, total):
            for ledger in ("strategy", "benchmark"):
                curve = basis["risk"][f"{ledger}_curve"]
                self.assertEqual([row["date"] for row in curve], days[6:10])
        self.assertEqual(total["risk"]["strategy_curve"][-1]["return"], 0.0)
        self.assertAlmostEqual(total["risk"]["strategy"]["total_return"], 108.0 / 107.0 - 1)

    def test_risk_window_extension_adds_cash_days_and_rejects_truncation(self):
        days, raw, levels = market()
        result = compare_dataset(dataset(days), raw, levels, **SETTINGS)
        evaluated = result["bases"]["total_return"]["evaluation"]
        prices = {day: [level] for day, level in levels.items()}
        natural = attach_risk(evaluated, prices)
        extended = attach_risk(evaluated, prices, window_end=days[11])
        for ledger in ("strategy", "benchmark"):
            curve_key = f"{ledger}_curve"
            self.assertEqual(natural[curve_key][-1]["date"], days[10])
            self.assertEqual(extended[curve_key][:-1], natural[curve_key])
            self.assertEqual(extended[curve_key][-1], {
                "date": days[11], "equity": natural[curve_key][-1]["equity"], "return": 0.0,
            })
            self.assertEqual(extended[ledger]["total_return"], natural[ledger]["total_return"])
        with self.assertRaisesRegex(ValueError, "cannot truncate"):
            attach_risk(evaluated, prices, window_end=days[9])

    def test_gaps_and_invalid_prices_skip_backtest_and_risk(self):
        days, raw, levels = market()
        bad_day = days[8]
        cases = (
            ("missing total return", raw, {key: value for key, value in levels.items() if key != bad_day}),
            ("missing price", {key: row for key, row in raw.items() if key != bad_day}, levels),
            ("invalid price", {**raw, bad_day: [float("nan"), 10, 100]}, levels),
            ("invalid total return", raw, {**levels, bad_day: float("inf")}),
            ("overflowing total return", raw, {**levels, bad_day: 10 ** 1000}),
            ("nonpositive index", raw, {**levels, bad_day: 0}),
            ("no total return", raw, {}),
        )
        for label, prices, index in cases:
            with (
                self.subTest(case=label),
                patch("total_return_research.evaluate") as evaluate,
                patch("total_return_research.attach_risk") as attach_risk,
            ):
                result = compare_dataset(dataset(days), prices, index, **SETTINGS)
                self.assertEqual(result["status"], "insufficient")
                self.assertEqual(result["bases"], {})
                evaluate.assert_not_called()
                attach_risk.assert_not_called()

    def test_empty_strict_signals_have_unavailable_metrics_for_both_bases(self):
        _, raw, levels = market()
        result = compare_dataset({"mode": "point_in_time", "signals": []}, raw, levels, **SETTINGS)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(set(result["bases"]), {"price", "total_return"})
        for basis in result["bases"].values():
            evaluation = basis["evaluation"]
            self.assertEqual(evaluation["folds"], [])
            self.assertEqual(evaluation["trades"], [])
            for field in ("gross", "net", "benchmark"):
                self.assertIsNone(evaluation[field])
            for ledger in ("strategy", "benchmark"):
                metrics = basis["risk"][ledger]
                self.assertEqual(metrics["n_days"], 0)
                for field in ("total_return", "max_drawdown", "annualized_volatility"):
                    self.assertIsNone(metrics[field])


class TotalReturnReportTests(TestCase):
    def test_read_only_report_applies_taipei_cutoff_to_both_bases_and_datasets(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "watch_cache"
            index = cache / "total_return"
            index.mkdir(parents=True)
            first_day, current_day, future = "2025-02-06", "2025-02-07", "2025-02-10"
            (cache / "202502.json").write_text(
                json.dumps({day: [100.0, 1, 100] for day in (first_day, current_day, future)}),
                encoding="utf-8",
            )
            (index / "202502.json").write_text(json.dumps({
                "schema_version": 1,
                "month": "202502",
                "series": {first_day: 47001.26},
                "fetched_at": "2025-02-06T16:00:00+08:00",
            }), encoding="utf-8")

            early = datetime(2025, 2, 7, 15, 59, tzinfo=TAIPEI)
            closed = datetime(2025, 2, 7, 16, tzinfo=TAIPEI)
            with (
                patch("total_return_research.build", return_value={"signals": []}) as build,
                patch("total_return.requests.get") as request,
            ):
                before = build_report(root, now=early)
                after = build_report(root, now=closed)
            request.assert_not_called()
            self.assertEqual(build.call_args_list, [
                call(root=root, exploratory=False, as_of=early),
                call(root=root, exploratory=True, as_of=early),
                call(root=root, exploratory=False, as_of=closed),
                call(root=root, exploratory=True, as_of=closed),
            ])
            self.assertEqual(before["source_coverage"]["matched_days"], 1)
            self.assertEqual(after["source_coverage"]["missing_days"], 1)
            for mode in ("point_in_time", "exploratory"):
                self.assertEqual(before["modes"][mode]["status"], "compared")
                self.assertEqual(before["modes"][mode]["coverage"]["end"], first_day)
                self.assertEqual(after["modes"][mode]["status"], "insufficient")
                self.assertEqual(after["modes"][mode]["coverage"]["end"], current_day)
                self.assertEqual(after["modes"][mode]["bases"], {})

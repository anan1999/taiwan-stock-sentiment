"""Independent, offline checks for the frozen hypothesis family."""

from copy import deepcopy
from datetime import date, timedelta
from itertools import product
import math
import unittest
from unittest.mock import patch

from research_family import (
    adjust_family, block_bootstrap, default_plan, evaluate_family, plan_sha256, validate_plan,
)
from research_risk import block_bootstrap as reference_bootstrap


SIGNALS = ("a", "c", "ai", "stance", "center", "aspect", "vix", "pc", "oi")
MODES = ("point_in_time", "exploratory")
BASES = ("price", "total_return")
HORIZONS = (1, 5, 20)
RULES = ("fixed_m20", "fixed_0", "fixed_20", "walkforward")
FAMILY_SIZE = 432


def market(size, changes=None):
    current = date(2025, 1, 6)
    days = []
    while len(days) < size:
        if current.weekday() < 5:
            days.append(current.isoformat())
        current += timedelta(days=1)
    changes = changes or {}
    raw = {day: [changes.get(i, 100)] for i, day in enumerate(days)}
    total = {day: values[0] * 2 for day, values in raw.items()}
    return days, raw, total


def rows(days, values):
    return [{"date": day, "value": values.get(i, 50)} for i, day in enumerate(days)]


def identify(report, signal="a", mode="exploratory", basis="price", horizon=1,
             rule="walkforward"):
    return next(item for item in report["members"] if (
        item["signal"], item["mode"], item["basis"], item["horizon"], item["rule"],
    ) == (signal, mode, basis, horizon, rule))


def synthetic_bootstrap(values, *, block_size, samples, seed):
    return {"n": len(values), "mean": math.fsum(values) / len(values),
            "ci_low": -0.01, "ci_high": 0.01, "p_value": 1 / (samples + 1)}


class FamilyAdjustmentTests(unittest.TestCase):
    def test_manual_holm_and_by_with_ties_missing_and_unsorted_input(self):
        raw = [0.015, None, 0.006, 0.008, 0.7, 0.008]
        holm, by = adjust_family(raw)
        expected_holm = [0.045, None, 0.036, 0.04, 1, 0.04]
        # H_6 = 2.45. The ranked .008 tie at rank 3 determines the
        # step-up minimum for ranks 1 through 3, including the smaller .006.
        expected_by = [0.055125, None, 0.0392, 0.0392, 1, 0.0392]
        for actual, expected in ((holm, expected_holm), (by, expected_by)):
            self.assertEqual(len(actual), len(raw))
            for adjusted, target in zip(actual, expected, strict=True):
                if target is None:
                    self.assertIsNone(adjusted)
                else:
                    self.assertAlmostEqual(adjusted, target)

    def test_one_testable_member_still_uses_entire_family(self):
        p = 1 / 65_536
        raw = [None] * FAMILY_SIZE
        raw[237] = p
        holm, by = adjust_family(raw)
        self.assertAlmostEqual(holm[237], p * FAMILY_SIZE)
        self.assertAlmostEqual(by[237], p * FAMILY_SIZE * sum(
            1 / rank for rank in range(1, FAMILY_SIZE + 1)))
        self.assertLess(by[237], 0.05)
        self.assertEqual(sum(value is not None for value in holm), 1)
        self.assertEqual(sum(value is not None for value in by), 1)
        self.assertEqual(adjust_family([None, None]), ([None, None], [None, None]))

    def test_rejects_invalid_probabilities(self):
        for invalid in (False, True, "0.1", -1e-6, 1.000001, float("nan"), float("inf")):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    adjust_family([0.01, None, invalid])


class FamilyBootstrapTests(unittest.TestCase):
    def test_optimized_draws_preserve_seeded_reference_with_tails_and_ties(self):
        fixtures = (
            ([-0.3, 0.1, 0.2, 0.1], 1, 22),
            ([0.04, 0.0, -0.01, 0.1, -0.05, -0.04, 0.03, 0.02, 0.0, 0.13, -0.2], 5, 771),
            ([0.0] * 12, 4, 581),
            ([0.01] * 9, 5, 443),
        )
        for values, length, seed in fixtures:
            with self.subTest(length=length, seed=seed):
                params = dict(block_size=length, samples=1000, seed=seed)
                expected = reference_bootstrap(values, **params)
                actual = block_bootstrap(values, **params)
                self.assertEqual(actual.keys(), expected.keys())
                self.assertEqual(actual["n"], expected["n"])
                self.assertEqual(actual["p_value"], expected["p_value"])
                for key in ("mean", "ci_low", "ci_high"):
                    if expected[key] is None:
                        self.assertIsNone(actual[key])
                    else:
                        self.assertAlmostEqual(actual[key], expected[key], places=12)


class FrozenFamilyTests(unittest.TestCase):
    def test_all_432_members_remain_in_report_with_no_data(self):
        expected = list(product(SIGNALS, MODES, BASES, HORIZONS, RULES))
        plan = default_plan()
        report = evaluate_family({}, {}, {})
        self.assertEqual(len(expected), FAMILY_SIZE)
        self.assertEqual(report["plan_sha256"], plan_sha256(plan))
        self.assertEqual(report["plan"], plan)
        self.assertEqual(report["summary"]["planned"], FAMILY_SIZE)
        self.assertEqual(report["summary"]["tested"], 0)
        self.assertEqual(report["summary"]["untestable"], FAMILY_SIZE)
        self.assertEqual(report["summary"]["holm_rejections"], 0)
        self.assertEqual(report["summary"]["by_rejections"], 0)
        self.assertGreaterEqual(plan["bootstrap"]["samples"], 65_535)
        self.assertTrue(report["summary"]["holm_resolution_sufficient"])
        self.assertAlmostEqual(report["summary"]["min_raw_p"], 1 / (plan["bootstrap"]["samples"] + 1))
        self.assertLess(report["summary"]["min_by_rank_one"], plan["alpha"])
        self.assertEqual(sum(report["summary"]["reasons"].values()), FAMILY_SIZE)
        self.assertEqual(len({item["id"] for item in report["members"]}), FAMILY_SIZE)
        actual = [(item["signal"], item["mode"], item["basis"], item["horizon"], item["rule"])
                  for item in report["members"]]
        self.assertEqual(actual, expected)
        for item in report["members"]:
            self.assertEqual(item["status"], "untestable")
            self.assertTrue(all(item[k] is None for k in ("raw_p", "holm_p", "by_q")))

    def test_plan_validation_rejects_axis_changes_and_type_aliases(self):
        plan = default_plan()
        self.assertEqual(validate_plan(deepcopy(plan)), plan)
        self.assertEqual(len(plan_sha256(plan)), 64)
        self.assertEqual(plan_sha256(dict(reversed(list(plan.items())))), plan_sha256(plan))

        for key, value in (("signal", "made_up"), ("mode", "other"), ("basis", "other"),
                           ("horizon", True), ("rule", "other")):
            with self.subTest(axis=key, value=value):
                altered = deepcopy(plan)
                altered["members"][0][key] = value
                with self.assertRaises(ValueError):
                    validate_plan(altered)
        omitted = deepcopy(plan)
        omitted["members"].pop()
        duplicated = deepcopy(plan)
        duplicated["members"][-1] = deepcopy(duplicated["members"][0])
        for altered in (omitted, duplicated, {**plan, "schema_version": True}):
            with self.assertRaises(ValueError):
                evaluate_family({}, {}, {}, plan=altered)

    def test_rejects_bad_signal_rows_before_any_family_evaluation(self):
        days, raw, total = market(4)
        row = {"date": days[1], "value": 0}
        for invalid in (True, False, "0", float("nan"), float("inf")):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    evaluate_family({"exploratory": {"a": [{**row, "value": invalid}]}}, raw, total)
        invalid_sets = (
            {"made_up": {"a": [row]}},
            {"exploratory": {"made_up": [row]}},
            {"exploratory": {"a": [row, {**row, "value": None}]}},
            {"exploratory": {"a": [{**row, "date": "20250106"}]}},
        )
        for invalid in invalid_sets:
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    evaluate_family(invalid, raw, total)

    def test_missing_raw_session_is_not_dropped_from_pairing(self):
        days, raw, total = market(90)
        del raw[days[65]]
        total["2025-01-03"] = 100
        signals = {"exploratory": {"a": rows(days[:80], dict.fromkeys(range(80), -30))}}
        report = evaluate_family(signals, raw, total)

        self.assertEqual(report["coverage"]["calendar_days"], 90)
        self.assertEqual(report["coverage"]["matched_days"], 89)
        self.assertEqual(report["coverage"]["missing_price_dates"], [days[65]])
        self.assertEqual(report["coverage"]["extra_total_return_dates"], ["2025-01-03"])
        self.assertEqual(report["summary"]["planned"], FAMILY_SIZE)
        for basis in BASES:
            item = identify(report, basis=basis)
            self.assertEqual((item["status"], item["reason"]), ("untestable", "insufficient_prices"))
            self.assertIsNone(item["raw_p"])

    def test_none_observations_preserve_family_and_untestable_audit(self):
        days, raw, total = market(105)
        no_trades = rows(days[:85], dict.fromkeys(range(60), -30))
        all_long = [{"date": day, "value": -30} for day in days[:85]]
        signals = {"exploratory": {"a": None, "c": no_trades, "ai": all_long,
                                   "oi": [{"date": day, "value": None} for day in days[:85]]}}
        with patch("research_family.block_bootstrap") as bootstrap:
            report = evaluate_family(signals, raw, total)
            bootstrap.assert_not_called()

        self.assertEqual(report["summary"]["untestable"], FAMILY_SIZE)
        self.assertEqual(identify(report)["reason"], "unavailable_signal")
        self.assertEqual(identify(report, signal="oi")["reason"], "no_eligible_data")
        for signal in ("c", "ai"):
            item = identify(report, signal=signal, rule="fixed_m20")
            self.assertEqual(item["reason"], "insufficient_effective_data")
            self.assertTrue(all(item[k] is None for k in ("raw_p", "holm_p", "by_q")))
        self.assertEqual(identify(report, signal="c", rule="fixed_m20")["trades"], 0)
        matched = identify(report, signal="ai", rule="fixed_m20")
        self.assertGreater(matched["trades"], 1)
        self.assertEqual(matched["nonzero_excess_days"], 0)

    def test_adaptive_fold_scores_purge_outcomes_and_align_family_risk(self):
        groups = [(range(0, 15, 3), -30, 102), (range(15, 30, 3), -10, 105),
                  (range(30, 45, 3), 10, 75)]
        changes = {i + 2: close for indices, _, close in groups for i in indices}
        values = {i: value for indices, value, _ in groups for i in indices}
        values.update({55: None, 58: -10})
        values.update(dict.fromkeys(range(60, 104, 4), -30))
        days, raw, total = market(126, changes)
        early = rows(days[:85], {**values, **dict.fromkeys(range(60, 85), -30)})
        all_signals = {"point_in_time": {"a": early}, "exploratory": {"a": rows(days[:104], values)}}
        updated_raw = {**raw, days[60]: [500], days[62]: [300], days[88]: [250]}
        updated_total = {key: val[0] * 2 for key, val in updated_raw.items()}
        future_values = {**values, **dict.fromkeys(range(80, 110), 50)}
        updated_signals = {**all_signals, "exploratory": {"a": rows(days[:110], future_values)}}

        with patch("research_family.block_bootstrap", side_effect=synthetic_bootstrap) as bootstrap:
            report = evaluate_family(all_signals, raw, total)
            changed = evaluate_family(updated_signals, updated_raw, updated_total)
            self.assertTrue(bootstrap.called)
            self.assertTrue(all(call.kwargs["samples"] >= 65_535 for call in bootstrap.call_args_list))

        item = identify(report)
        original_first = item["evaluation"]["folds"][0]
        changed_first = identify(changed)["evaluation"]["folds"][0]
        self.assertEqual(original_first["train_last_exit"], days[59])
        self.assertEqual(original_first["test_start"], days[60])
        self.assertEqual(original_first["train_eligible"], 57)
        self.assertEqual(original_first["threshold"], 0)
        self.assertEqual(original_first["train_trades"], 10)
        self.assertEqual(original_first["candidates"], changed_first["candidates"])
        self.assertEqual(original_first["threshold"], changed_first["threshold"])
        self.assertNotEqual(original_first["net"], changed_first["net"])
        roundtrip = 0.995075 / 1.001925
        scores = original_first["candidates"]
        self.assertEqual([(x["threshold"], x["trades"]) for x in scores], [(-20, 5), (0, 10), (20, 15)])
        self.assertAlmostEqual(scores[0]["net"], (1.02 * roundtrip) ** 5 - 1)
        self.assertAlmostEqual(scores[1]["net"], (1.02 * 1.05 * roundtrip ** 2) ** 5 - 1)
        self.assertAlmostEqual(scores[2]["net"], (1.02 * 1.05 * 0.75 * roundtrip ** 3) ** 5 - 1)

        self.assertEqual(report["risk_window_start"], days[60])
        end = report["risk_window_end"]
        n_days = days.index(end) - days.index(report["risk_window_start"]) + 1
        self.assertGreaterEqual(end, days[103])
        self.assertEqual(identify(report, mode="point_in_time")["n_days"], n_days)
        for member in report["members"]:
            evaluation = member["evaluation"]
            if evaluation is None:
                continue
            for fold in evaluation["folds"]:
                if fold["train_last_exit"]:
                    self.assertLess(fold["train_last_exit"], fold["test_start"])
            for key in ("trades", "benchmark_trades"):
                for position in evaluation[key]:
                    entry, exit_ = position["entry_date"], position["exit_date"]
                    self.assertGreater(entry, position["signal_date"])
                    self.assertEqual(days.index(exit_) - days.index(entry), member["horizon"])
                    self.assertLessEqual(exit_, end)
                for previous, current in zip(evaluation[key], evaluation[key][1:]):
                    self.assertLess(previous["exit_date"], current["entry_date"])

        self.assertEqual(item["status"], "tested")
        self.assertEqual(item["n_days"], n_days)
        self.assertEqual(item["raw_p"], identify(report, basis="total_return")["raw_p"])
        self.assertAlmostEqual(item["holm_p"], FAMILY_SIZE * item["raw_p"])
        expected_by = FAMILY_SIZE * math.fsum(1 / rank for rank in range(1, FAMILY_SIZE + 1))
        self.assertAlmostEqual(item["by_q"], expected_by * item["raw_p"] / report["summary"]["tested"])


if __name__ == "__main__":
    unittest.main()

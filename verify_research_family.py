"""Replay synthetic family samples without reading research data or running the CLI in CI."""

import argparse
from datetime import date, timedelta
from hashlib import sha256
from itertools import product
import json
from math import fsum, isclose, prod
from pathlib import Path
from random import Random

from daily_common import ROOT, atomic_write
from research_family import evaluate_family
from research_risk import block_bootstrap as reference_bootstrap


REPLAY_SEEDS = (189043, 912551)
DRAW_COUNT = 65_535
BUY_FACTOR = 1 / 1.001925
SELL_FACTOR = 0.995075
THRESHOLDS = {"fixed_m20": (-20,), "fixed_0": (0,), "fixed_20": (20,),
              "walkforward": (-20, 0, 20)}


def _sha(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _check(condition, detail):
    if not condition:
        raise ValueError(detail)


def _same(actual, expected, detail):
    _check(isclose(actual, expected, rel_tol=0, abs_tol=1e-12), detail)


def _fixture(seed):
    rng = Random(seed)
    day = date(2023, 2, 6)
    days, raw, total = [], {}, {}
    price, index = 100.0, 145.0
    while len(days) < 156:
        if day.weekday() < 5:
            key = day.isoformat()
            draw = rng.uniform(-0.017, 0.018)
            price *= 1 + draw
            index *= 1 + draw + rng.uniform(-0.002, 0.002)
            days.append(key)
            raw[key], total[key] = [price], index
        day += timedelta(days=1)

    def series(indices):
        return [{"date": days[i], "value": None if i % 11 == 0 else rng.choice([-42, -11, 9, 26, 55])}
                for i in indices]

    signals = {"point_in_time": {"a": series(range(120))},
               "exploratory": {"c": series(range(9, 141))}}
    return signals, raw, total


def _path(ledger, closes, window):
    factors = dict.fromkeys(window, 1.0)
    for trade in ledger:
        enter = window.index(trade["entry_date"])
        leave = window.index(trade["exit_date"])
        factors[window[enter]] = BUY_FACTOR
        for index in range(enter + 1, leave + 1):
            factors[window[index]] = closes[window[index]] / closes[window[index - 1]]
        factors[window[leave]] *= SELL_FACTOR
        _same(prod(factors[d] for d in window[enter:leave + 1]) - 1, trade["net"],
              "Trade cost or return differs")
    return factors


def _folds(member, rows, closes):
    horizon = member["horizon"]
    evaluation = member["evaluation"]
    calendar = list(closes)
    index = {day: i for i, day in enumerate(calendar)}
    positions = {row["date"]: (index[row["date"]] + 1, index[row["date"]] + 1 + horizon)
                 for row in rows if row["value"] is not None and index[row["date"]] + 1 + horizon < len(calendar)}
    starts = range(60, len(rows), 20)
    _check(len(evaluation["folds"]) == len(starts), "Unexpected fold count")
    for start, fold in zip(starts, evaluation["folds"], strict=True):
        test_start = rows[start]["date"]
        _check(fold["test_start"] == test_start, "Unexpected test fold start")
        training = [(row["value"], *positions[row["date"]]) for row in rows[start - 60:start]
                    if row["date"] in positions and positions[row["date"]][1] < index[test_start]]
        last = calendar[training[-1][2]] if training else None
        _check(fold["train_last_exit"] == last and fold["train_eligible"] == len(training),
               "Training did not purge all outcomes on or after test start")
        thresholds = THRESHOLDS[member["rule"]]
        _check([score["threshold"] for score in fold["candidates"]] == list(thresholds),
               "Threshold candidate order differs")
        qualified = []
        for threshold, score in zip(thresholds, fold["candidates"], strict=True):
            factors, last_exit = [], -1
            for value, enter, leave in training:
                if value < threshold and enter > last_exit:
                    factors.append(closes[calendar[leave]] / closes[calendar[enter]] * BUY_FACTOR * SELL_FACTOR)
                    last_exit = leave
            _check(score["trades"] == len(factors), "Training selection count differs")
            if factors:
                _same(score["net"], prod(factors) - 1, "Training candidate net return differs")
            else:
                _check(score["net"] is None, "Empty training candidate has a return")
            if len(factors) >= 5:
                qualified.append((prod(factors), threshold))
        chosen = max(qualified, key=lambda candidate: candidate[0])[1] if qualified else None
        _check(fold["threshold"] == chosen, "Training threshold differs")

    sizes = []
    for key in ("trades", "benchmark_trades"):
        ledger = evaluation[key]
        last_exit = -1
        for trade in ledger:
            enter, leave = positions[trade["signal_date"]]
            _check(enter > last_exit and trade["entry_date"] == calendar[enter]
                   and trade["exit_date"] == calendar[leave], "Trade timing or overlap differs")
            last_exit = leave
        sizes.append(len(ledger))
    return len(starts), *sizes


def verify_sample(seed):
    signals, raw, total = _fixture(seed)
    report = evaluate_family(signals, raw, total)
    members = report["members"]
    expected_members = list(product(("a", "c", "ai", "stance", "center", "aspect", "vix", "pc", "oi"),
                                    ("point_in_time", "exploratory"), ("price", "total_return"),
                                    (1, 5, 20), THRESHOLDS))
    actual_members = [tuple(m[k] for k in ("signal", "mode", "basis", "horizon", "rule")) for m in members]
    _check(actual_members == expected_members and len({m["id"] for m in members}) == 432,
           "Fixed family differs")
    window = [d for d in raw if report["risk_window_start"] <= d <= report["risk_window_end"]]
    _check(len(window) > 60, "Synthetic sample did not exercise the common risk window")
    ranked = sorted((1.0 if m["raw_p"] is None else m["raw_p"], m["id"]) for m in members)
    harmonic = fsum(1 / i for i in range(1, 433))
    first = None
    starts, ends = [], []
    metrics = dict(planned=432, tested=0, untestable=0, n_days=len(window), audited_folds=0,
                   audited_strategy_trades=0, audited_benchmark_trades=0, holm_rejections=0, by_rejections=0)
    prices = {"price": {d: val[0] for d, val in raw.items()}, "total_return": total}
    for member in members:
        evaluation = member["evaluation"]
        p = member["raw_p"]
        _check(member["status"] == ("tested" if p is not None else "untestable"), "Status and p-value differ")
        if p is None:
            metrics["untestable"] += 1
            _check(member["holm_p"] is None and member["by_q"] is None, "Adjusted value for an untestable member")
        if evaluation is None:
            _check(p is None, "Decision without an evaluation")
            continue
        closes = prices[member["basis"]]
        rows = signals[member["mode"]][member["signal"]]
        folds, trades, benchmarks = _folds(member, rows, closes)
        starts.append(rows[60]["date"])
        ends.append(rows[-1]["date"])
        for key in ("trades", "benchmark_trades"):
            ends.extend(trade["exit_date"] for trade in evaluation[key])
        metrics["audited_folds"] += folds
        metrics["audited_strategy_trades"] += trades
        metrics["audited_benchmark_trades"] += benchmarks
        strategy = _path(evaluation["trades"], closes, window)
        benchmark = _path(evaluation["benchmark_trades"], closes, window)
        excess = [strategy[d] - benchmark[d] for d in window]
        nonzero = sum(abs(x) > 1e-12 for x in excess)
        _check(member["n_days"] == len(window) and member["nonzero_excess_days"] == nonzero,
               "Common-window counts differ")
        risk = member["risk"]
        _same(risk["daily_excess"]["mean"], fsum(excess) / len(window), "Mean daily excess differs")
        _same(risk["strategy"]["total_return"], prod(strategy.values()) - 1, "Strategy terminal return differs")
        _same(risk["benchmark"]["total_return"], prod(benchmark.values()) - 1, "Benchmark terminal return differs")
        _check((p is not None) == (trades >= 2 and nonzero >= 10), "Testability threshold differs")
        if p is None:
            continue
        metrics["tested"] += 1
        rank = ranked.index((p, member["id"])) + 1
        scaled = p * (DRAW_COUNT + 1)
        _check(1 <= scaled <= DRAW_COUNT + 1 and scaled == round(scaled), "Unexpected bootstrap resolution")
        holm = min(1, max((433 - i) * q for i, (q, _) in enumerate(ranked[:rank], 1)))
        by = min(1, min(432 * harmonic * q / i for i, (q, _) in enumerate(ranked[rank - 1:], rank)))
        _same(member["holm_p"], holm, "Holm adjusted value differs")
        _same(member["by_q"], by, "BY adjusted value differs")
        metrics["holm_rejections"] += holm <= 0.05
        metrics["by_rejections"] += by <= 0.05
        if first is None:
            first = member["id"], excess, risk["daily_excess"]

    _check(report["risk_window_start"] == min(starts) and report["risk_window_end"] == max(ends),
           "Common risk window endpoints differ")
    _check(first is not None, "Synthetic sample did not exercise a testable member")
    ident, excess, actual = first
    reference = reference_bootstrap(excess, block_size=5, samples=DRAW_COUNT, seed=2026)
    p, reference_p = actual["p_value"], reference["p_value"]
    # The independently marked path uses close-to-close factors; allow one draw
    # for a rounding difference at the reference tail boundary.
    _check(abs(reference_p - p) <= 1 / (DRAW_COUNT + 1), "Reference bootstrap p-value differs")
    for key in ("ci_low", "ci_high"):
        _same(actual[key], reference[key], "Reference bootstrap interval differs")
    for key in ("planned", "tested", "untestable", "holm_rejections", "by_rejections"):
        _check(metrics[key] == report["summary"][key], "Report summary differs for " + key)
    return {"seed": seed, "input_sha256": _sha([signals, raw, total]), "report_sha256": _sha(report),
            "plan_sha256": report["plan_sha256"], "metrics": metrics,
            "reference": {"member_id": ident, "samples": DRAW_COUNT, "actual_p": p,
                          "reference_p": reference_p, "exact_match": reference_p == p}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", nargs="+", type=int, default=REPLAY_SEEDS,
                        help="Synthetic fixture seeds. The separate final holdout seed is 7719283.")
    parser.add_argument("--output", type=Path, default=ROOT / "watch_cache" / "research_family_holdout.json")
    args = parser.parse_args(argv)
    if len(set(args.seeds)) != len(args.seeds):
        parser.error("Specify distinct fixture seeds")
    samples = []
    for seed in args.seeds:
        try:
            samples.append(verify_sample(seed))
        except ValueError as exc:
            raise SystemExit(f"Synthetic seed {seed} failed verification: {exc}") from exc
    result = {"schema_version": 1, "source": "synthetic", "samples": samples,
              "verifier_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    atomic_write(args.output, json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()

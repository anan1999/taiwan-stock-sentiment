"""Frozen, retrospective comparison family. Pure evaluation of supplied series."""
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from math import fsum, isclose
from random import Random
from statistics import mean

from research_risk import _percentile, equity_curve, risk_summary
from total_return_research import align_series
from walkforward import _day, _number, evaluate


SIGNALS = ("a", "c", "ai", "stance", "center", "aspect", "vix", "pc", "oi")
MODES = ("point_in_time", "exploratory")
BASES = ("price", "total_return")
HORIZONS = (1, 5, 20)
RULES = {
    "fixed_m20": (-20,),
    "fixed_0": (0,),
    "fixed_20": (20,),
    "walkforward": (-20, 0, 20),
}
BOOTSTRAP_SAMPLES = 65535


def default_plan():
    """Build the entire ordered family before consulting availability or prices."""
    members = [
        dict(id=f"{signal}/{mode}/{basis}/{horizon}/{rule}", signal=signal,
             mode=mode, basis=basis, horizon=horizon, rule=rule)
        for signal, mode, basis, horizon, rule in product(SIGNALS, MODES, BASES, HORIZONS, RULES)
    ]
    return {
        "schema_version": 1,
        "scope": "retrospective_current_family",
        "members": members,
        "thresholds": {rule: list(values) for rule, values in RULES.items()},
        "walkforward": dict(train_size=60, test_size=20, min_train_trades=5,
                            fee_bps=14.25, tax_bps=30, slippage_bps=5),
        "benchmark": "same_horizon_eligible_folds_without_threshold",
        "risk_window": "earliest_test_start_to_latest_test_end_or_exit",
        "test": "two_sided_zero_mean_daily_net_excess_circular_blocks",
        "bootstrap": dict(block_size=5, samples=BOOTSTRAP_SAMPLES, seed=2026),
        "testability": dict(min_trades=2, min_blocks=2, min_nonzero_days=10,
                            nonzero_tolerance=1e-12),
        "adjustments": ["holm", "benjamini_yekutieli"],
        "untestable_p_for_adjustment": 1,
        "alpha": 0.05,
    }


def _same_json(value, expected):
    # Python equality alone would accept True == 1 and 20.0 == 20.
    if type(value) is not type(expected):
        return False
    if type(expected) is dict:
        return (value.keys() == expected.keys()
                and all(_same_json(value[k], v) for k, v in expected.items()))
    if type(expected) is list:
        return len(value) == len(expected) and all(map(_same_json, value, expected))
    return value == expected


def validate_plan(plan):
    """Require exactly the fixed JSON plan, including each ID, order and type."""
    canonical = default_plan()
    if not _same_json(plan, canonical):
        raise ValueError("Expected the complete, unchanged comparison plan")
    return canonical


def plan_sha256(plan):
    encoded = json.dumps(validate_plan(plan), ensure_ascii=False, allow_nan=False,
                         sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


def block_bootstrap(returns, block_size=5, samples=BOOTSTRAP_SAMPLES, seed=2026):
    """Match research_risk.block_bootstrap with precomputed exact block sums."""
    if not isinstance(returns, (list, tuple)) or not all(map(_number, returns)):
        raise ValueError("Expected finite returns")
    if not all(type(k) is int and k > 0 for k in (block_size, samples)) or type(seed) is not int:
        raise ValueError("Expected positive integer sizes and an integer seed")
    n = len(returns)
    observed = mean(returns) if n else None
    result = dict(n=n, mean=observed, ci_low=None, ci_high=None, p_value=None)
    if n < 2 * block_size:
        return result

    # Integer and binary float denominators are powers of two. A common scale
    # permits exact summation, including near cancellations at a tail boundary.
    ratios = [x.as_integer_ratio() for x in returns]
    scale = max(den for _, den in ratios)
    units = [num * (scale // den) for num, den in ratios]
    prefix = [0]
    for value in units + units[:block_size - 1]:
        prefix.append(prefix[-1] + value)
    full, remainder = divmod(n, block_size)
    blocks = [prefix[i + block_size] - prefix[i] for i in range(n)]
    tails = [prefix[i + remainder] - prefix[i] for i in range(n)] if remainder else []
    denominator = scale * n
    draw = Random(seed).randrange
    means = []
    extreme = 0
    boundary = abs(observed)
    for _ in range(samples):
        total = 0
        for _ in range(full):
            total += blocks[draw(n)]
        if remainder:
            total += tails[draw(n)]
        value = total / denominator
        means.append(value)
        delta = abs(value - observed)
        if delta >= boundary or isclose(delta, boundary, rel_tol=1e-12, abs_tol=0):
            extreme += 1
    means.sort()
    result.update(ci_low=_percentile(means, 0.025), ci_high=_percentile(means, 0.975),
                  p_value=(extreme + 1) / (samples + 1))
    return result


def adjust_family(p_values):
    """Holm FWER and Benjamini-Yekutieli FDR, with all planned slots counted."""
    if not isinstance(p_values, (list, tuple)):
        raise ValueError("Expected a sequence of p-values")
    m = len(p_values)
    ranked = []
    for index, p in enumerate(p_values):
        if p is not None and (not _number(p) or not 0 <= p <= 1):
            raise ValueError("Expected finite p-values in [0,1] or None")
        ranked.append((1.0 if p is None else p, index))
    ranked.sort()
    holm, by = [None] * m, [None] * m
    running = 0.0
    for i, (p, index) in enumerate(ranked):
        running = max(running, min(1.0, p * (m - i)))
        if p_values[index] is not None:
            holm[index] = running
    harmonic = fsum(1 / k for k in range(1, m + 1))
    running = 1.0
    for rank in range(m, 0, -1):
        p, index = ranked[rank - 1]
        running = min(running, p * m * harmonic / rank)
        if p_values[index] is not None:
            by[index] = running
    return holm, by


def _check_signals(signal_sets):
    if not isinstance(signal_sets, dict) or signal_sets.keys() - set(MODES):
        raise ValueError("Expected signals keyed by a known mode")
    counts = {}
    for mode, columns in signal_sets.items():
        if not isinstance(columns, dict) or columns.keys() - set(SIGNALS):
            raise ValueError("Expected a mapping of known signals")
        for signal, rows in columns.items():
            if rows is None:
                continue
            if not isinstance(rows, list):
                raise ValueError("Expected signal rows or None")
            seen = set()
            n = 0
            for row in rows:
                if not isinstance(row, dict) or "date" not in row or "value" not in row:
                    raise ValueError("Expected a signal date and value")
                day = _day(row["date"])
                if day in seen:
                    raise ValueError("Duplicate signal date")
                seen.add(day)
                if row["value"] is not None:
                    if not _number(row["value"]):
                        raise ValueError("Expected a finite signal value or None")
                    n += 1
            counts[mode, signal] = n
    return counts


def _evaluate_member(spec, plan, rows, count, aligned):
    member = dict(spec, status="untestable", reason=None, signal_days=len(rows or []),
                  eligible_days=count, folds=0, trades=0, benchmark_trades=0,
                  n_days=0, nonzero_excess_days=0, evaluation=None, risk=None,
                  raw_p=None, holm_p=None, by_q=None)
    if aligned["status"] != "aligned":
        member["reason"] = "insufficient_prices"
    elif rows is None:
        member["reason"] = "unavailable_signal"
    elif count == 0:
        member["reason"] = "no_eligible_data"
    else:
        result = evaluate(rows, aligned[spec["basis"]], horizon=spec["horizon"],
                          thresholds=tuple(plan["thresholds"][spec["rule"]]),
                          **plan["walkforward"])
        member.update(evaluation=result, folds=len(result["folds"]),
                      trades=len(result["trades"]), benchmark_trades=len(result["benchmark_trades"]))
        if not result["folds"]:
            member["reason"] = "insufficient_history"
    return member


def _risk_window(members):
    starts, ends = [], []
    for member in members:
        if not member["folds"]:
            continue
        result = member["evaluation"]
        starts.append(result["folds"][0]["test_start"])
        ends.append(result["folds"][-1]["test_end"])
        for ledger in ("trades", "benchmark_trades"):
            if result[ledger]:
                ends.append(result[ledger][-1]["exit_date"])
    return min(starts, default=None), max(ends, default=None)


def _mark(member, plan, prices, start, end, bootstrap_cache):
    result = member["evaluation"]
    costs = {k: result["params"][k] for k in ("fee_bps", "tax_bps", "slippage_bps")}
    strategy = equity_curve(result["trades"], prices, start=start, end=end, **costs)
    benchmark = equity_curve(result["benchmark_trades"], prices, start=start, end=end, **costs)
    for curve, expected in ((strategy, result["net"]), (benchmark, result["benchmark"])):
        if expected is not None and (not curve or not isclose(curve[-1]["equity"] - 1, expected,
                                                            rel_tol=1e-12, abs_tol=1e-9)):
            raise ValueError("Risk curve does not match trade ledger")
    excess = tuple(a["return"] - b["return"] for a, b in zip(strategy, benchmark, strict=True))
    floor = plan["testability"]
    nonzero = sum(abs(r) > floor["nonzero_tolerance"] for r in excess)
    member.update(n_days=len(excess), nonzero_excess_days=nonzero)
    if (member["trades"] < floor["min_trades"] or nonzero < floor["min_nonzero_days"]
            or len(excess) < floor["min_blocks"] * plan["bootstrap"]["block_size"]):
        stats = dict(n=len(excess), mean=mean(excess) if excess else None,
                     ci_low=None, ci_high=None, p_value=None)
        member["reason"] = "insufficient_effective_data"
    else:
        # Reusing a deterministic draw for identical paths never merges hypotheses.
        if excess not in bootstrap_cache:
            bootstrap_cache[excess] = block_bootstrap(excess, **plan["bootstrap"])
        stats = bootstrap_cache[excess]
        if stats["p_value"] is None:
            raise ValueError("Missing bootstrap p-value for a testable path")
        member.update(status="tested", raw_p=stats["p_value"])
    member["risk"] = dict(strategy=risk_summary(strategy), benchmark=risk_summary(benchmark),
                          daily_excess=dict(stats, nonzero_days=nonzero))


def _adjust_members(members, plan):
    holm, by = adjust_family([member["raw_p"] for member in members])
    for member, p, q in zip(members, holm, by, strict=True):
        member.update(holm_p=p, by_q=q)
    planned = len(members)
    reasons = Counter(member["reason"] for member in members if member["reason"] is not None)
    untestable = sum(reasons.values())
    alpha = plan["alpha"]
    min_raw_p = 1 / (plan["bootstrap"]["samples"] + 1)
    min_holm_p = min(1.0, planned * min_raw_p)
    min_by_rank_one = min(1.0, min_holm_p * fsum(1 / k for k in range(1, planned + 1)))
    return dict(planned=planned, tested=planned - untestable, untestable=untestable,
                reasons=dict(reasons), holm_rejections=sum(p is not None and p <= alpha for p in holm),
                by_rejections=sum(q is not None and q <= alpha for q in by),
                min_raw_p=min_raw_p, min_holm_p=min_holm_p, min_by_rank_one=min_by_rank_one,
                holm_resolution_sufficient=min_holm_p <= alpha)


def evaluate_family(signal_sets, raw_prices, tr_series, plan=None):
    """Evaluate every planned member or report why inference is unavailable."""
    plan = default_plan() if plan is None else validate_plan(plan)
    digest = plan_sha256(plan)
    counts = _check_signals(signal_sets)
    try:
        aligned = align_series(raw_prices, tr_series)
    except (TypeError, ValueError, OverflowError):
        # An invalid calendar cannot support either basis. Never echo raw inputs.
        aligned = align_series({}, {})
        aligned["coverage"]["error"] = "invalid_calendar"
    members = []
    for spec in plan["members"]:
        mode, signal = spec["mode"], spec["signal"]
        rows = signal_sets.get(mode, {}).get(signal)
        members.append(_evaluate_member(spec, plan, rows, counts.get((mode, signal), 0), aligned))
    start, end = _risk_window(members)
    bootstrap_cache = {}
    for member in members:
        if member["folds"]:
            _mark(member, plan, aligned[member["basis"]], start, end, bootstrap_cache)
    return dict(schema_version=1, plan_sha256=digest, plan=plan, coverage=aligned["coverage"],
                risk_window_start=start, risk_window_end=end,
                summary=_adjust_members(members, plan), members=members)

"""Offline, close-to-close risk diagnostics for walkforward.evaluate results."""
from math import isclose, sqrt
from random import Random
from statistics import mean, stdev

from walkforward import _adjacent, _day, _number


def _positive(value):
    if not _number(value) or value <= 0:
        raise ValueError("Expected a finite positive price, position or equity")
    return value


def _check_match(value, expected):
    if not _number(value) or not isclose(value, expected, rel_tol=1e-12, abs_tol=1e-14):
        raise ValueError("Inconsistent trade or curve data")


def _entries(trades, closes, cost_factor):
    """Verify the ledger against the selected price window before marking."""
    entries = {}
    last_exit = ""
    for trade in trades:
        if not isinstance(trade, dict):
            raise ValueError("Expected a trade record")
        entry, exit_day = trade.get("entry_date"), trade.get("exit_date")
        _day(entry)
        _day(exit_day)
        if not last_exit < entry < exit_day:
            raise ValueError("Trades must be chronological and non-overlapping")
        if entry not in closes or exit_day not in closes:
            raise ValueError("Missing entry/exit price or trade outside requested window")
        _check_match(_positive(trade.get("entry_price")), closes[entry])
        _check_match(_positive(trade.get("exit_price")), closes[exit_day])
        ratio = _positive(closes[exit_day] / closes[entry])
        _check_match(trade.get("gross"), ratio - 1)
        _check_match(trade.get("net"), ratio * cost_factor - 1)
        entries[entry] = exit_day
        last_exit = exit_day
    return entries


def equity_curve(trades, prices, *, fee_bps=14.25, tax_bps=30, slippage_bps=5,
                 start=None, end=None):
    """Mark one long/flat ledger on all supplied price dates in [start, end]."""
    if not isinstance(trades, (list, tuple)) or not isinstance(prices, dict):
        raise ValueError("Expected a trade sequence and a price dictionary")
    costs = (fee_bps, tax_bps, slippage_bps)
    if not all(_number(c) and 0 <= c < 10000 for c in costs) or sum(costs) >= 10000:
        raise ValueError("Costs must be non-negative and below 10000 bps per side")
    buy = (fee_bps + slippage_bps) / 10000
    sell = sum(costs) / 10000
    if start is not None:
        _day(start)
    if end is not None:
        _day(end)
    if start and end and start > end:
        raise ValueError("Reversed date window")

    calendar = {key: _day(key) for key in prices}
    closes = {}
    for key in sorted(calendar):
        if (start and key < start) or (end and key > end):
            continue
        row = prices[key]
        closes[key] = _positive(row[0] if isinstance(row, (list, tuple)) and row else None)
    cost_factor = (1 - sell) / (1 + buy)
    entries = _entries(trades, closes, cost_factor)

    curve = []
    equity = 1.0
    previous_day = exit_day = None
    for key, close in closes.items():
        previous = equity
        if key in entries:
            exit_day = entries[key]
            capital, entry_price = equity, close
        elif exit_day and not _adjacent(previous_day, calendar[key]):
            raise ValueError("Missing weekday price while holding")
        if exit_day:
            # Equivalent to fractional shares times close. Taking the ratio
            # first keeps an unchanged price exactly flat when costs are zero.
            ratio = _positive(close / entry_price)
            if key == exit_day:
                equity = _positive(capital * (ratio * cost_factor))
                exit_day = None
            else:
                equity = _positive(capital * (ratio / (1 + buy)))
        daily = _positive(equity / previous) - 1
        curve.append({"date": key, "equity": equity, "return": daily})
        previous_day = calendar[key]
    return curve


def risk_summary(curve):
    """Compute drawdown from initial equity 1 and volatility from daily returns."""
    if not isinstance(curve, (list, tuple)):
        raise ValueError("Expected a curve sequence")
    if not curve:
        return dict(n_days=0, total_return=None, max_drawdown=None, annualized_volatility=None)
    peak = previous = 1.0
    drawdown = 0.0
    returns = []
    last_day = ""
    for row in curve:
        if not isinstance(row, dict):
            raise ValueError("Expected a curve record")
        day = row.get("date")
        _day(day)
        if day <= last_day:
            raise ValueError("Curve dates must increase")
        equity = _positive(row.get("equity"))
        _check_match(row.get("return"), _positive(equity / previous) - 1)
        returns.append(row["return"])
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
        previous, last_day = equity, day
    volatility = stdev(returns) * sqrt(252) if len(returns) >= 2 else None
    if volatility is not None and not _number(volatility):
        raise ValueError("Volatility outside numeric range")
    return dict(n_days=len(curve), total_return=previous - 1,
                max_drawdown=drawdown, annualized_volatility=volatility)


def _percentile(ordered, q):
    position = q * (len(ordered) - 1)
    i = int(position)
    weight = position - i
    a, b = ordered[i], ordered[min(i + 1, len(ordered) - 1)]
    if a == b:
        return a
    return a * (1 - weight) + b * weight


def block_bootstrap(returns, block_size=5, samples=1000, seed=2026):
    """Circular moving blocks, 95% percentile interval and a two-sided test of mean 0."""
    if not isinstance(returns, (list, tuple)) or not all(map(_number, returns)):
        raise ValueError("Expected finite returns")
    if not all(type(k) is int and k > 0 for k in (block_size, samples)) or type(seed) is not int:
        raise ValueError("Expected positive integer sizes and an integer seed")
    n = len(returns)
    observed = mean(returns) if n else None
    result = dict(n=n, mean=observed, ci_low=None, ci_high=None, p_value=None)
    if n < 2 * block_size:
        return result

    rng = Random(seed)
    circular = list(returns) + list(returns[:block_size - 1])
    means = []
    extreme = 0
    for _ in range(samples):
        draw = []
        while len(draw) < n:
            start = rng.randrange(n)
            draw.extend(circular[start:start + min(block_size, n - len(draw))])
        value = mean(draw)
        means.append(value)
        # Centering each resampled mean is equivalent to resampling the null series.
        if (abs(value - observed) >= abs(observed) or
                isclose(abs(value - observed),abs(observed),rel_tol=1e-12,abs_tol=0)):
            extreme += 1
    means.sort()
    result.update(ci_low=_percentile(means, 0.025), ci_high=_percentile(means, 0.975),
                  p_value=(extreme + 1) / (samples + 1))
    return result


def benjamini_hochberg(p_values):
    """Adjust available tests only, preserving None entries and the original order."""
    if not isinstance(p_values, (list, tuple)):
        raise ValueError("Expected a p-value sequence")
    ranked = []
    for index, p in enumerate(p_values):
        if p is None:
            continue
        if not _number(p) or not 0 <= p <= 1:
            raise ValueError("Expected p-values between 0 and 1")
        ranked.append((p, index))
    ranked.sort()
    adjusted = [None] * len(p_values)
    limit = 1.0
    for rank in range(len(ranked), 0, -1):
        p, index = ranked[rank - 1]
        limit = min(limit, p * len(ranked) / rank)
        adjusted[index] = limit
    return adjusted

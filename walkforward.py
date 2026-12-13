"""Offline, purged walk-forward evaluation of a contrarian long/flat rule."""
from bisect import bisect_right
from datetime import date
from math import isfinite


def _day(key):
    if not isinstance(key, str) or date.fromisoformat(key).isoformat() != key:
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(key)


def _number(x):
    try:
        return type(x) in (int, float) and isfinite(x)
    except OverflowError:
        return False


def _adjacent(a, b):
    """No missing weekdays. Allow supplied weekend bars, e.g. make-up sessions."""
    distance = (b - a).days
    return distance <= 3 and all((a.weekday() + i) % 7 >= 5 for i in range(1, distance))


def _observations(signals, prices, horizon, cost_factor):
    # Preserve missing observations in the window boundaries. Never compress
    # a missing price out of the entry/exit calendar.
    if not isinstance(prices, dict) or not isinstance(signals, list):
        raise ValueError("Expected a list of signals and a price dictionary")
    days = {}
    for row in signals:
        if not isinstance(row, dict) or "date" not in row:
            raise ValueError("Missing signal date")
        key = row["date"]
        _day(key)
        if key in days:
            raise ValueError("Duplicate signal date: " + key)
        days[key] = row.get("value")
    calendar = {key: _day(key) for key in prices}
    keys = sorted(calendar)
    closes, runs = [], []
    for i, key in enumerate(keys):
        row = prices[key]
        close = row[0] if isinstance(row, (list, tuple)) and row else None
        closes.append(close)
        if not _number(close) or close <= 0:
            runs.append(0)
        elif i and _adjacent(calendar[keys[i-1]], calendar[key]):
            runs.append(runs[-1] + 1)
        else:
            runs.append(1)

    records = []
    for key in sorted(days):
        value = days[key]
        i = bisect_right(keys, key)
        j = i + horizon
        trade = None
        if (_number(value) and j < len(keys) and runs[j] >= horizon + 1
                and _adjacent(_day(key), calendar[keys[i]])):
            ratio = closes[j] / closes[i]
            if not isfinite(ratio) or ratio <= 0:
                raise ValueError("Price ratio outside numeric range")
            trade = dict(signal_date=key, value=value, entry_date=keys[i], exit_date=keys[j],
                         entry_price=closes[i], exit_price=closes[j],
                         gross=ratio - 1, net=ratio * cost_factor - 1)
        records.append((key, trade))
    return records


def _select(rows, threshold, last_exit=""):
    """First qualifying signal wins, even when several share the same entry."""
    result = []
    for trade in rows:
        if trade["entry_date"] <= last_exit:
            continue
        if threshold is not None and trade["value"] >= threshold:
            continue
        result.append(trade)
        last_exit = trade["exit_date"]
    return result


def _return(trades, field="net"):
    if not trades:
        return None
    capital = 1.0
    for trade in trades:
        capital *= 1 + trade[field]
        if not isfinite(capital) or capital <= 0:
            raise ValueError("Cumulative return outside numeric range")
    return capital - 1


def evaluate(signals, prices, *, train_size=60, test_size=20, horizon=5,
             thresholds=(-20, 0, 20), min_train_trades=5,
             fee_bps=14.25, tax_bps=30, slippage_bps=5):
    """Return compounded decimal returns and an audit trail. See WALKFORWARD.md."""
    for n in (train_size, test_size, horizon, min_train_trades):
        if type(n) is not int or n < 1:
            raise ValueError("Window sizes, horizon and minimum trades must be positive integers")
    if (not isinstance(thresholds, (list, tuple)) or not thresholds
            or not all(_number(x) for x in thresholds) or len(set(thresholds)) != len(thresholds)):
        raise ValueError("Expected an ordered list or tuple of unique finite thresholds")
    if (not all(_number(x) and 0 <= x < 10000 for x in (fee_bps, tax_bps, slippage_bps))
            or fee_bps + tax_bps + slippage_bps >= 10000):
        raise ValueError("Costs must be non-negative and below 10000 bps per side")
    buy = (fee_bps + slippage_bps) / 10000
    sell = (fee_bps + tax_bps + slippage_bps) / 10000
    observations = _observations(signals, prices, horizon, (1 - sell) / (1 + buy))
    folds, trades, benchmark_trades = [], [], []
    for start in range(train_size, len(observations), test_size):
        past = observations[start-train_size:start]
        future = observations[start:start+test_size]
        cutoff = future[0][0]
        training = [r for _, r in past if r and r["exit_date"] < cutoff]
        testing = [r for _, r in future if r]
        scores = []
        best = None
        for threshold in thresholds:
            sample = _select(training, threshold)
            score = dict(threshold=threshold, trades=len(sample), net=_return(sample))
            scores.append(score)
            if len(sample) >= min_train_trades and (best is None or score["net"] > best["net"]):
                best = score

        fold = len(folds) + 1
        chosen = best["threshold"] if best else None
        selected, baseline = [], []
        if best:
            selected = _select(testing, chosen, trades[-1]["exit_date"] if trades else "")
            baseline = _select(testing, None, benchmark_trades[-1]["exit_date"] if benchmark_trades else "")
            trades.extend(dict(r, fold=fold, threshold=chosen) for r in selected)
            benchmark_trades.extend(dict(r, fold=fold, threshold=None) for r in baseline)
        folds.append(dict(
            fold=fold, train_start=past[0][0], train_end=past[-1][0],
            train_last_exit=training[-1]["exit_date"] if training else None,
            train_eligible=len(training), train_trades=best["trades"] if best else 0,
            candidates=scores, threshold=chosen, test_start=cutoff, test_end=future[-1][0],
            test_eligible=len(testing), test_trades=len(selected), gross=_return(selected, "gross"),
            net=_return(selected), benchmark=_return(baseline)))
    return dict(params=dict(train_size=train_size, test_size=test_size, horizon=horizon,
                            thresholds=list(thresholds), min_train_trades=min_train_trades,
                            fee_bps=fee_bps, tax_bps=tax_bps, slippage_bps=slippage_bps),
                folds=folds, trades=trades, benchmark_trades=benchmark_trades,
                gross=_return(trades, "gross"), net=_return(trades), benchmark=_return(benchmark_trades))
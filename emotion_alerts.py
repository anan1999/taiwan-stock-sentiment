"""Check locally observed sentiment and deliver an optional Windows toast."""

import argparse
import json
import math
import re
from collections import defaultdict
from datetime import datetime, time, timedelta
from pathlib import Path

from daily_common import ROOT, TAIPEI
from health_notifications import (
    DELIVERY_STATUSES, MAX_EVENTS, SETTINGS, _cache, _date, _deliver, _exclusive,
    _native, _now, _read, _send_native, _timestamp, _write,
)
from research_family_data import _js_sum, _mean, _mood, _optional, _vector, read_dashboard


THRESHOLDS = {"change": 15, "buzz": 2, "gap": 20, "minArticles": 5, "cooldownHours": 24}
DEFAULTS = {"schema_version": 1, "native_enabled": False, "scopes": ["market"], "thresholds": THRESHOLDS}
KINDS = {
    "change": ("留言情緒變化", "分"),
    "buzz": ("文章聲量增加", "倍"),
    "gap": ("文章與留言分歧", "分"),
}
SCOPE_STATUSES = {"stale_data", "insufficient_data", "ok", "attention"}
RETRY_STATUSES = {"failed", "disabled", "unavailable"}
CLAIM_STATUSES = {"accepted", "uncertain"}
MAX_SCOPES = 21
MAX_TRACKS = 256
MAX_RECEIPT_EVENTS = MAX_EVENTS + 2 * MAX_TRACKS
MAX_ROWS = 200000
MAX_COOLDOWN = timedelta(hours=720)
RETRY_DELAY = timedelta(minutes=15)
ERRORS = (KeyError, ValueError, OSError, OverflowError, RecursionError)
MISSING = object()


def _finite(value):
    return type(value) in (int, float) and -math.inf < value < math.inf


def _scope(value):
    return isinstance(value, str) and (value == "market" or re.fullmatch(r"[0-9]{4,6}", value) is not None)


def _shape(value, keys):
    return isinstance(value, dict) and value.keys() == keys


def settings(raw):
    """Validate the versioned settings file and fill default threshold values."""
    if (not _shape(raw, DEFAULTS.keys()) or type(raw["schema_version"]) is not int
            or raw["schema_version"] != 1 or type(raw["native_enabled"]) is not bool):
        raise ValueError("Invalid emotion configuration")
    scopes, thresholds = raw["scopes"], raw["thresholds"]
    if (not isinstance(scopes, list) or not 1 <= len(scopes) <= MAX_SCOPES
            or not all(_scope(scope) for scope in scopes) or len(set(scopes)) != len(scopes)):
        raise ValueError("Invalid emotion scopes")
    if not isinstance(thresholds, dict) or thresholds.keys() - THRESHOLDS.keys():
        raise ValueError("Invalid emotion thresholds")
    for key, value in thresholds.items():
        limit = 720 if key == "cooldownHours" else 200
        if type(value) not in (int, float) or not 0 < value <= limit:
            raise ValueError("Invalid emotion threshold")
    return {**raw, "scopes": list(scopes), "thresholds": {**THRESHOLDS, **thresholds}}


def _alert(kind, value):
    label, unit = KINDS[kind]
    return {"id": kind, "label": label, "value": value, "unit": unit}


def observation_alerts(current, history, settings):
    """Apply the browser's rule formulas to a current day and its history."""
    thresholds = settings.get("thresholds", settings)
    if not current or len(history) < 5 or current["articles"] < thresholds["minArticles"]:
        return []
    alerts = []
    c, a = current.get("c"), current.get("a")
    prior = [day["c"] for day in history if _finite(day.get("c"))]
    if len(prior) >= 5 and _finite(c):
        change = c - _mean(prior)
        if abs(change) >= thresholds["change"]:
            alerts.append(_alert("change", change))
    volume = _mean([day["articles"] for day in history])
    if volume > 0 and current["articles"] >= volume + 5:
        ratio = current["articles"] / volume
        if ratio >= thresholds["buzz"]:
            alerts.append(_alert("buzz", ratio))
    if (_finite(c) and _finite(a) and _js_sum(current.get("ct") or []) >= 5
            and _js_sum(current.get("at") or []) >= 5 and abs(c - a) >= thresholds["gap"]):
        alerts.append(_alert("gap", c - a))
    return alerts


def _report_day(now):
    return (now - timedelta(hours=9)).date()


def _fresh_status(root, now, day):
    status = _read(root / "watch_cache" / "daily_status.json", MISSING)
    if status is MISSING:
        return False
    if not isinstance(status, dict) or type(status.get("ok")) is not bool:
        raise ValueError("Invalid daily status")
    at, steps = _timestamp(status.get("time")), status.get("steps")
    if at > now or not isinstance(steps, list) or len(steps) > 2:
        raise ValueError("Invalid daily status")
    for expected, step in zip(("crawl", "dashboard"), steps):
        if (not isinstance(step, dict) or step.get("stage") != expected
                or type(step.get("exit_code")) is not int):
            raise ValueError("Invalid daily step")
    successful = len(steps) == 2 and all(step["exit_code"] == 0 for step in steps)
    if status["ok"] and not successful:
        raise ValueError("Invalid daily completion")
    return status["ok"] and at >= datetime.combine(day, time(9), TAIPEI)


def _row_day(row):
    if not isinstance(row, list) or len(row) != 14:
        raise ValueError("Invalid dashboard row")
    day = _date(row[0])
    if (not isinstance(row[1], str) or not isinstance(row[2], list)
            or any(not isinstance(code, str) for code in row[2]) or not isinstance(row[8], str)):
        raise ValueError("Invalid dashboard article")
    _vector(row[3])
    _vector(row[4])
    _vector(row[9], counts=True)
    if (any(type(row[i]) is not int or row[i] < 0 for i in (5, 6, 7))
            or row[5] != sum(row[9]) or row[5] < row[6] + row[7]):
        raise ValueError("Invalid dashboard comment counts")
    _optional(row[10])
    if not isinstance(row[11], dict) or not row[11].keys() <= set(row[2]):
        raise ValueError("Invalid dashboard attribution")
    for value in row[11].values():
        _optional(value)
    if (not isinstance(row[12], dict) or not isinstance(row[13], list) or len(row[13]) != 3
            or any(type(value) is not int or value < 0 for value in row[13])
            or sum(row[13]) > row[5]):
        raise ValueError("Invalid dashboard cues")
    return day


def _aggregate(rows):
    at, ct = [[_js_sum(row[column][i] for row in rows) for i in range(4)] for column in (3, 4)]
    return {"articles": len(rows), "a": _optional(_mood(at)), "c": _optional(_mood(ct)), "at": at, "ct": ct}


def _scope_view(scope, status, history_days=0, alerts=None, current=None):
    view = {"scope": scope, "status": status, "history_days": history_days, "alerts": alerts or []}
    if current is not None:
        view["current"] = {key: current[key] for key in ("articles", "a", "c")}
    return view


def _overall(scopes):
    present = {scope["status"] for scope in scopes}
    return next(status for status in ("attention", "ok", "stale_data", "insufficient_data") if status in present)


def _observe(root, now, config):
    day = _report_day(now)
    if not _fresh_status(root, now, day):
        return [_scope_view(scope, "stale_data") for scope in config["scopes"]]
    try:
        data, _ = read_dashboard(root / "dashboard.html")
    except FileNotFoundError:
        return [_scope_view(scope, "stale_data") for scope in config["scopes"]]
    rows, names = data.get("rows"), data.get("names")
    if (not isinstance(rows, list) or len(rows) > MAX_ROWS or not isinstance(names, dict)
            or any(not isinstance(name, str) for name in names.values())):
        raise ValueError("Invalid dashboard input")
    groups = {scope: defaultdict(list) for scope in config["scopes"] if scope == "market" or scope in names}
    codes = set(groups) - {"market"}
    for row in rows:
        if _row_day(row) > day:
            continue
        if "market" in groups:
            groups["market"][row[0]].append(row)
        for code in codes.intersection(row[2]):
            groups[code][row[0]].append(row)
    views = []
    for scope in config["scopes"]:
        dates = groups.get(scope, {})
        if not dates:
            views.append(_scope_view(scope, "insufficient_data"))
            continue
        recent = sorted(dates)[-21:]
        if recent[-1] != day.isoformat():
            views.append(_scope_view(scope, "stale_data"))
            continue
        current = _aggregate(dates[recent[-1]])
        history = [_aggregate(dates[prior]) for prior in recent[:-1]]
        alerts = observation_alerts(current, history, config)
        sufficient = len(history) >= 5 and current["articles"] >= config["thresholds"]["minArticles"]
        status = ("attention" if alerts else "ok") if sufficient else "insufficient_data"
        views.append(_scope_view(scope, status, len(history), alerts, current))
    return views


def _empty():
    return {"schema_version": 1, "last_check": None, "report_day": None, "scopes": [],
            "config": None, "events": [], "native": _native("not_attempted"), "tracks": {}}


def _view(receipt, config):
    matches = receipt["config"] == config
    scopes = receipt["scopes"] if matches else []
    native = receipt["native"] if config["native_enabled"] else _native("disabled")
    return {
        "schema_version": 1, "status": _overall(scopes) if scopes else "unchecked",
        "last_check": receipt["last_check"] if matches else None,
        "report_day": receipt["report_day"] if matches else None,
        "scopes": scopes, "events": receipt["events"][-MAX_EVENTS:], "native": native,
        "native_enabled": config["native_enabled"], "thresholds": config["thresholds"].copy(),
    }


def _error(config):
    return {**_view(_empty(), config), "status": "monitor_error"}


def _load_config(cache):
    return settings(_read(cache / "emotion_config.json", DEFAULTS))


def _one_of(value, choices):
    return isinstance(value, str) and value in choices


def _validate_scope(view, scope, thresholds):
    keys = {"scope", "status", "history_days", "alerts"}
    if isinstance(view, dict) and "current" in view:
        keys.add("current")
    if (not _shape(view, keys) or view["scope"] != scope
            or not _one_of(view["status"], SCOPE_STATUSES)
            or type(view["history_days"]) is not int or not 0 <= view["history_days"] <= 20
            or not isinstance(view["alerts"], list) or len(view["alerts"]) > len(KINDS)):
        raise ValueError("Invalid observed scope")
    current = view.get("current")
    if "current" not in view:
        if view["alerts"] or view["history_days"] or view["status"] in {"ok", "attention"}:
            raise ValueError("Invalid unobserved scope")
        return
    if (not _shape(current, {"articles", "a", "c"}) or type(current["articles"]) is not int
            or not 1 <= current["articles"] <= MAX_ROWS):
        raise ValueError("Invalid observed aggregate")
    _optional(current["a"])
    _optional(current["c"])
    kinds = []
    for entry in view["alerts"]:
        if not _shape(entry, {"id", "label", "value", "unit"}) or not _one_of(entry["id"], KINDS):
            raise ValueError("Invalid observed alert")
        kind, value = entry["id"], entry["value"]
        if not _finite(value) or entry != _alert(kind, value):
            raise ValueError("Invalid observed alert value")
        if kind == "buzz":
            valid = thresholds[kind] <= value <= current["articles"]
            if valid:
                articles = current["articles"]
                prior_volume = articles / value
                epsilon = 2 * math.ulp(float(articles))
                valid = 1 - epsilon <= prior_volume <= articles - 5 + epsilon
                days = view["history_days"]
                total = round(prior_volume * days)
                valid = valid and total > 0 and articles / (total / days) == value
        else:
            valid = thresholds[kind] <= abs(value) <= 200 and current["c"] is not None
            if kind == "change":
                valid = valid and abs(current["c"] - value) <= 100 + 1e-12
            else:
                valid = valid and current["a"] is not None and value == current["c"] - current["a"]
        if not valid:
            raise ValueError("Invalid observed alert threshold")
        kinds.append(kind)
    sufficient = view["history_days"] >= 5 and current["articles"] >= thresholds["minArticles"]
    expected = ("attention" if kinds else "ok") if sufficient else "insufficient_data"
    if (view["status"] != expected or (kinds and not sufficient)
            or kinds != [kind for kind in KINDS if kind in kinds]):
        raise ValueError("Inconsistent observed alerts")


def _stamp(day, value, last):
    stamp = _timestamp(value)
    if stamp > last or _date(day) != _report_day(stamp):
        raise ValueError("Invalid report timestamp")
    return stamp


def _claim_active(claim, now):
    at = _timestamp(claim["at"])
    return _date(claim["day"]) >= _report_day(now) or now - at < MAX_COOLDOWN


def _event_keys(events, last):
    if not isinstance(events, list) or len(events) > MAX_RECEIPT_EVENTS:
        raise ValueError("Invalid notification events")
    recent, claims = {}, {}
    previous = None
    for event in events:
        if (not _shape(event, {"scope", "id", "day", "at", "delivery"})
                or not _scope(event["scope"]) or not _one_of(event["id"], KINDS)
                or not _one_of(event["delivery"], CLAIM_STATUSES | RETRY_STATUSES)):
            raise ValueError("Invalid notification event")
        at = _stamp(event["day"], event["at"], last)
        key = f'{event["scope"]}:{event["id"]}'
        prior = recent.get(key)
        if previous is not None and at < previous:
            raise ValueError("Invalid notification order")
        if prior:
            same_day_claim = prior["day"] == event["day"] and prior["delivery"] in CLAIM_STATUSES
            recent_failure = (prior["delivery"] in RETRY_STATUSES
                              and at - _timestamp(prior["at"]) < RETRY_DELAY)
            if same_day_claim or recent_failure:
                raise ValueError("Invalid notification order")
        previous = at
        recent[key] = event
        if event["delivery"] in CLAIM_STATUSES:
            claims[key] = {name: event[name] for name in ("day", "at")}
    return recent, claims


def _validate_native(native, events):
    if (not _shape(native, set(_native("not_attempted")))
            or not _one_of(native["status"], DELIVERY_STATUSES)
            or type(native["history_match"]) is not bool or native["display"] != "unverified"
            or (native["setting"] is not None and not _one_of(native["setting"], SETTINGS))
            or (native["history_match"] and native["status"] != "accepted")):
        raise ValueError("Invalid native status")
    if not events:
        if native != _native("not_attempted"):
            raise ValueError("Unexpected native result")
    elif (native["status"] != events[-1]["delivery"] or native["checked_at"] != events[-1]["at"]):
        raise ValueError("Inconsistent native result")


def _receipts(cache, now):
    saved = _read(cache / "emotion_receipts.json", MISSING)
    if saved is MISSING:
        return _empty()
    if (not _shape(saved, _empty().keys()) or type(saved["schema_version"]) is not int
            or saved["schema_version"] != 1):
        raise ValueError("Invalid emotion receipts")
    last = _stamp(saved["report_day"], saved["last_check"], now)
    config = settings(saved["config"])
    views = saved["scopes"]
    if not isinstance(views, list) or len(views) != len(config["scopes"]):
        raise ValueError("Invalid observed scopes")
    for view, scope in zip(views, config["scopes"]):
        _validate_scope(view, scope, config["thresholds"])
    events = saved["events"]
    recent, claims = _event_keys(events, last)
    _validate_native(saved["native"], events)
    tracks = saved["tracks"]
    if not isinstance(tracks, dict) or len(tracks) > MAX_TRACKS:
        raise ValueError("Invalid emotion delivery tracks")
    for key, track in tracks.items():
        scope, _, kind = key.partition(":")
        if not _scope(scope) or kind not in KINDS or not _shape(track, {"claim", "failure"}):
            raise ValueError("Invalid emotion delivery track")
        claim, failure = track["claim"], track["failure"]
        if claim is None and failure is None:
            raise ValueError("Empty emotion delivery track")
        for record in (claim, failure):
            if record is not None:
                if not _shape(record, {"day", "at"}):
                    raise ValueError("Invalid emotion delivery timestamp")
                _stamp(record["day"], record["at"], last)
        if claim and claims.get(key) != claim:
            raise ValueError("Invalid emotion claim")
        if failure:
            event = recent.get(key)
            if (last - _timestamp(failure["at"]) >= RETRY_DELAY
                    or (claim and _date(claim["day"]) >= _date(failure["day"])) or not event
                    or event["delivery"] not in RETRY_STATUSES
                    or any(failure[name] != event[name] for name in failure)):
                raise ValueError("Invalid emotion retry")
    for key, claim in claims.items():
        if _claim_active(claim, last) and tracks.get(key, {}).get("claim") != claim:
            raise ValueError("Missing active emotion claim")
    for key, event in recent.items():
        if (event["delivery"] in RETRY_STATUSES and last - _timestamp(event["at"]) < RETRY_DELAY
                and not tracks.get(key, {}).get("failure")):
            raise ValueError("Missing emotion retry history")
    return saved


def load(root=ROOT, now=None):
    """Read a sanitized dashboard projection without running a check."""
    config = DEFAULTS
    try:
        current = _now(now)
        cache = _cache(root)
        config = _load_config(cache)
        return _view(_receipts(cache, current), config)
    except ERRORS:
        return _error(config)


def configure(path, root=ROOT, now=None):
    """Validate and atomically install a settings file without altering receipts."""
    proposed = settings(_read(Path(path), MISSING))
    cache = _cache(root)
    cache.mkdir(parents=True, exist_ok=True)
    with _exclusive(cache / "emotion.lock") as acquired:
        if not acquired:
            raise ValueError("Emotion check is busy")
        receipt = _receipts(cache, _now(now))
        _write(cache / "emotion_config.json", proposed)
    return _view(receipt, proposed)


def _due(receipt, config, now):
    observed = {f'{scope["scope"]}:{alert["id"]}'
                for scope in receipt["scopes"] for alert in scope["alerts"]}
    tracks = receipt["tracks"]
    for key in list(tracks):
        track = tracks[key]
        failure = track["failure"]
        if failure and now - _timestamp(failure["at"]) >= RETRY_DELAY:
            track["failure"] = None
        if track["claim"] and not _claim_active(track["claim"], now):
            track["claim"] = None
        if not any(track.values()):
            del tracks[key]
    if not config["native_enabled"]:
        return []
    cooldown = timedelta(hours=config["thresholds"]["cooldownHours"])
    due, free = [], MAX_TRACKS - len(tracks)
    for key in sorted(observed):
        track = tracks.get(key)
        if track:
            claim = track["claim"]
            if claim and (claim["day"] == receipt["report_day"] or now - _timestamp(claim["at"]) < cooldown):
                continue
            if track["failure"]:
                continue
        elif free:
            free -= 1
        else:
            continue
        due.append(key)
    return due


def _body(day, keys):
    groups = defaultdict(list)
    kinds = defaultdict(int)
    for key in keys:
        scope, _, kind = key.partition(":")
        groups[scope].append(KINDS[kind][0])
        kinds[kind] += 1
    counts = "、".join(f"{KINDS[kind][0]} {kinds[kind]} 項" for kind in KINDS if kinds[kind])
    details = "；".join(f'{"全市場" if scope == "market" else scope}：{"、".join(groups[scope])}'
                      for scope in list(groups)[:3])
    return f"情緒觀測 {day}：{len(groups)} 個範圍共 {len(keys)} 項達門檻。{counts}。{details}。"


def _trim(events, tracks, prior):
    remove = len(events) - MAX_RECEIPT_EVENTS
    if remove <= 0:
        return events
    # Keep the receipt evidence for active claims and recent failures, including
    # the previous claim that a definite delivery failure may need to restore.
    protected = {(key, record["at"])
                 for key, track in tracks.items() for record in (*track.values(), prior.get(key)) if record}
    kept = []
    for event in events:
        identity = (f'{event["scope"]}:{event["id"]}', event["at"])
        if remove and identity not in protected:
            remove -= 1
        else:
            kept.append(event)
    return kept


def _batch(receipt, keys, path, now, sender):
    day = receipt["report_day"]
    at = now.isoformat()
    tracks = receipt["tracks"]
    prior = {key: tracks.get(key, {}).get("claim") for key in keys}
    batch = []
    for key in keys:
        scope, _, kind = key.partition(":")
        tracks[key] = {"claim": {"day": day, "at": at}, "failure": None}
        batch.append({"scope": scope, "id": kind, "day": day, "at": at, "delivery": "uncertain"})
    receipt["events"].extend(batch)
    receipt["events"] = _trim(receipt["events"], tracks, prior)
    receipt["native"] = _native("uncertain", at)
    _write(path, receipt)
    native = _deliver(sender, _body(day, keys), now)
    receipt["native"] = native
    for key, event in zip(keys, batch):
        event["delivery"] = native["status"]
        if native["status"] in RETRY_STATUSES:
            tracks[key] = {"claim": prior[key], "failure": {"day": day, "at": at}}


def _check(root, now, sender, send):
    config = DEFAULTS
    try:
        root = Path(root)
        cache = _cache(root)
        current = _now(now)
        if not send:
            config = _load_config(cache)
            receipt = _receipts(cache, current)
            receipt.update(config=config, last_check=current.isoformat(),
                           report_day=_report_day(current).isoformat(), scopes=_observe(root, current, config))
            return _view(receipt, config)
        cache.mkdir(parents=True, exist_ok=True)
        with _exclusive(cache / "emotion.lock") as acquired:
            if not acquired:
                return load(root, now)
            current = _now(now)
            config = _load_config(cache)
            receipt = _receipts(cache, current)
            receipt.update(config=config, last_check=current.isoformat(),
                           report_day=_report_day(current).isoformat(), scopes=_observe(root, current, config))
            path = cache / "emotion_receipts.json"
            if keys := _due(receipt, config, current):
                _batch(receipt, keys, path, current, sender or _send_native)
            _write(path, receipt)
            return _view(receipt, config)
    except ERRORS:
        return _error(config)


def preview(root=ROOT, now=None):
    """Evaluate local data without changing receipts or contacting Windows."""
    return _check(root, now, None, False)


def run(root=ROOT, now=None, sender=None):
    """Evaluate local data and deliver at most one due batch."""
    return _check(root, now, sender, True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--status", action="store_true")
    modes.add_argument("--preview", action="store_true")
    modes.add_argument("--configure", type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    try:
        if args.configure:
            result = configure(args.configure)
        elif args.check:
            result = run()
        elif args.preview:
            result = preview()
        else:
            result = load()
    except ERRORS:
        result = _error(DEFAULTS)
    print(json.dumps(result))
    return int(result["status"] == "monitor_error")


if __name__ == "__main__":
    raise SystemExit(main())

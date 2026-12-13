"""Local watchdog for the automation state, with optional Windows delivery."""

import argparse
import errno
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TAIPEI = timezone(timedelta(hours=8))
JOBS = {"snapshot": "社群快照", "daily": "每日日報", "backfill": "歷史回補"}
DEFAULTS = {
    "native_enabled": False,
    "enabled_at": None,
    "cooldown_minutes": 360,
    "error_retry_minutes": 15,
    "snapshot_stale_minutes": 120,
    "daily_late_hour": 11,
    "running_limit_minutes": 35,
}
STATUSES = {"unchecked", "ok", "attention", "state_invalid", "monitor_error"}
DELIVERY_STATUSES = {
    "disabled", "not_attempted", "accepted", "failed", "uncertain", "unavailable",
}
SETTINGS = {
    "Enabled", "DisabledForApplication", "DisabledForUser",
    "DisabledByGroupPolicy", "DisabledByManifest",
}
KINDS = {
    "job_failure": ("error", "{label}最近一輪執行失敗。"),
    "job_stuck": ("error", "{label}執行超過監看時限，尚無完成紀錄。"),
    "snapshot_stale": ("warning", "社群快照超過監看時限未有執行紀錄。"),
    "daily_stale": ("error", "每日日報缺少應完成日期的成功紀錄。"),
    "state_invalid": ("error", "無法讀取可信的排程狀態。"),
    "job_recovered": ("info", "{label}這一輪已正常結束。"),
}
STALE_KINDS = {"snapshot_stale", "daily_stale", "state_invalid"}
FAILURE_KINDS = {"job_failure", "job_stuck"}
MAX_EVENTS = 200
MAX_JSON_BYTES = 512 * 1024
MIN_DATE = date(1970, 1, 1)
ISO_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _cache(root):
    return Path(root) / "watch_cache" / "automation"


def _timestamp(value):
    if not isinstance(value, str) or not ISO_TIMESTAMP.fullmatch(value):
        raise ValueError("Invalid timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(TAIPEI)
    if parsed.date() < MIN_DATE:
        raise ValueError("Invalid timestamp")
    return parsed


def _date(value):
    if not isinstance(value, str) or not ISO_DATE.fullmatch(value):
        raise ValueError("Invalid date")
    parsed = date.fromisoformat(value)
    if parsed < MIN_DATE:
        raise ValueError("Invalid date")
    return parsed


def _now(now):
    if now is None:
        return datetime.now(TAIPEI)
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    current = now.astimezone(TAIPEI)
    if current.date() < MIN_DATE:
        raise ValueError("Invalid current time")
    return current


def _objects(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON key")
        obj[key] = value
    return obj


def _invalid_constant(_):
    raise ValueError("Invalid JSON constant")


def _read(path, missing):
    try:
        with path.open("rb") as handle:
            contents = handle.read(MAX_JSON_BYTES + 1)
    except FileNotFoundError:
        return missing
    if len(contents) > MAX_JSON_BYTES:
        raise ValueError("JSON exceeds limit")
    return json.loads(
        contents.decode("utf-8-sig"),
        object_pairs_hook=_objects,
        parse_constant=_invalid_constant,
    )


def _write(path, value):
    fd, temporary = tempfile.mkstemp(prefix="health-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _config(path, now):
    saved = _read(path, {})
    if not isinstance(saved, dict) or saved.keys() - DEFAULTS.keys():
        raise ValueError("Invalid config keys")
    config = {**DEFAULTS, **saved}
    if type(config["native_enabled"]) is not bool:
        raise ValueError("Invalid native_enabled")
    enabled_at = config["enabled_at"]
    if enabled_at is not None:
        enabled_at = _timestamp(enabled_at)
        if enabled_at > now:
            raise ValueError("Invalid enable time")
    elif config["native_enabled"]:
        raise ValueError("Missing enable time")
    config["enabled_at"] = enabled_at
    for key in DEFAULTS.keys() - {"native_enabled", "enabled_at", "daily_late_hour"}:
        if type(config[key]) is not int or not 1 <= config[key] <= 10080:
            raise ValueError("Invalid timeout")
    if type(config["daily_late_hour"]) is not int or not 9 <= config["daily_late_hour"] <= 23:
        raise ValueError("Invalid daily cutoff")
    return config


def _report_day(now):
    return (now - timedelta(hours=9)).date()


def _jobs(state, now):
    if not isinstance(state, dict) or "state_error" in state:
        raise ValueError("Invalid job state")
    known = JOBS.keys() & state.keys()
    if state and not known:
        raise ValueError("Missing job state")
    jobs = {}
    for name in known:
        entry = state[name]
        if not isinstance(entry, dict) or not {"attempted_at", "exit_code", "error"} <= entry.keys():
            raise ValueError("Invalid job")
        attempt = _timestamp(entry["attempted_at"])
        phase = entry.get("phase", "finished")
        code, error = entry["exit_code"], entry["error"]
        if (
            attempt > now
            or phase not in ("running", "finished")
            or (code is not None and type(code) is not int)
            or (error is not None and not isinstance(error, str))
            or (phase == "running" and (code is not None or error is not None))
            or (phase == "finished" and code is None and error is None)
        ):
            raise ValueError("Invalid job properties")
        if "finished_at" in entry:
            finish = _timestamp(entry["finished_at"])
            if phase != "finished" or not attempt <= finish <= now:
                raise ValueError("Invalid finish time")
        success = None
        if name == "daily" and "last_success_day" in entry:
            success = _date(entry["last_success_day"])
            if success > _report_day(attempt):
                raise ValueError("Invalid report day")
        jobs[name] = {
            "attempt": attempt,
            "running": phase == "running",
            "failed": phase == "finished" and (code != 0 or error is not None),
            "success": success,
        }
    return jobs


def _issue(kind, job=None, attempt=None, report_day=None):
    level, template = KINDS[kind]
    if job == "backfill" and kind in FAILURE_KINDS:
        level = "warning"
    return {
        "job": job,
        "kind": kind,
        "level": level,
        "message": template.format(label=JOBS.get(job, "")),
        "attempted_at": attempt.isoformat() if attempt is not None else None,
        "report_day": report_day.isoformat() if report_day is not None else None,
    }


def _issues(jobs, now, enabled_at, config):
    issues = []
    run_limit = timedelta(minutes=config["running_limit_minutes"])
    snapshot_limit = timedelta(minutes=config["snapshot_stale_minutes"])
    report_day = _report_day(now)
    baseline = enabled_at or min((entry["attempt"] for entry in jobs.values()), default=None)
    startup_grace_elapsed = baseline is not None and now - baseline > snapshot_limit
    for name in JOBS:
        entry = jobs.get(name)
        attempt = entry["attempt"] if entry else None
        if entry and entry["running"]:
            if now - attempt > run_limit:
                issues.append(_issue("job_stuck", name, attempt))
            continue

        snapshot_stale = (
            name == "snapshot"
            and (now - attempt > snapshot_limit if attempt is not None else startup_grace_elapsed)
        )
        daily_stale = (
            name == "daily" and (entry is not None or startup_grace_elapsed)
            and now.time() >= time(config["daily_late_hour"])
            and (entry is None or entry["success"] != report_day)
        )
        if entry and entry["failed"]:
            issues.append(_issue("job_failure", name, attempt))
        elif snapshot_stale:
            issues.append(_issue("snapshot_stale", name, attempt))
        elif daily_stale:
            issues.append(_issue("daily_stale", name, attempt, report_day))
    return issues


def detect(state, now, enabled_at=None):
    """Return fixed health issues without accessing files or Windows."""
    try:
        current = _now(now)
        if isinstance(enabled_at, datetime):
            enabled_at = _now(enabled_at)
        elif enabled_at is not None:
            enabled_at = _timestamp(enabled_at)
        if enabled_at is not None and enabled_at > current:
            raise ValueError("Future enable time")
        jobs = _jobs(state, current)
    except (ValueError, OverflowError):
        return [_issue("state_invalid")]
    return _issues(jobs, current, enabled_at, DEFAULTS)


def _native(status, checked_at=None, *, history_match=False, setting=None):
    return {
        "status": status,
        "history_match": history_match,
        "display": "unverified",
        "checked_at": checked_at,
        "setting": setting,
    }


def _empty():
    return {
        "schema_version": 1,
        "status": "unchecked",
        "first_check": None,
        "last_check": None,
        "issues": [],
        "events": [],
        "native": _native("not_attempted"),
        "tracks": {},
        "job_alerts": {},
        "retry_at": None,
    }


def _view(receipt, config):
    result = {key: receipt[key] for key in ("schema_version", "status", "last_check", "issues", "events")}
    result["native_enabled"] = config["native_enabled"]
    result["native"] = receipt["native"] if config["native_enabled"] else _native("disabled")
    return result


def _error_view(config=DEFAULTS):
    return _view({**_empty(), "status": "monitor_error"}, config)


def _known_pair(job, kind):
    if kind == "state_invalid":
        return job is None
    if kind == "daily_stale":
        return job == "daily"
    if kind == "snapshot_stale":
        return job == "snapshot"
    return isinstance(job, str) and job in JOBS and kind in (FAILURE_KINDS | {"job_recovered"})


def _decode_issue(saved, now):
    if not isinstance(saved, dict):
        raise ValueError("Invalid issue")
    job, kind = saved.get("job"), saved.get("kind")
    if not isinstance(kind, str) or not _known_pair(job, kind):
        raise ValueError("Invalid issue kind")
    attempt = _optional_time(saved["attempted_at"], now)
    report_day = None if saved["report_day"] is None else _date(saved["report_day"])
    if (
        (kind in FAILURE_KINDS | {"job_recovered"} and attempt is None)
        or (kind == "state_invalid" and attempt is not None)
        or (kind == "daily_stale") != (report_day is not None)
        or (report_day is not None and report_day > _report_day(now))
    ):
        raise ValueError("Invalid issue evidence")
    return _issue(kind, job, attempt, report_day)


def _optional_time(value, now):
    if value is None:
        return None
    parsed = _timestamp(value)
    if parsed > now:
        raise ValueError("Future timestamp")
    return parsed


def _fixed_choice(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("Invalid status")
    return value


def _remember_job_alert(job_alerts, name, attempted_at, at, accepted_at=None):
    if (attempted_at is not None and attempted_at > at) or (accepted_at is not None and accepted_at > at):
        raise ValueError("Invalid job alert time")
    previous = job_alerts.get(name)
    if previous:
        if previous["attempted_at"] is not None:
            attempted_at = max(previous["attempted_at"], attempted_at or previous["attempted_at"])
        if previous["accepted_at"] is not None:
            accepted_at = max(previous["accepted_at"], accepted_at or previous["accepted_at"])
        at = max(at, previous["at"])
    job_alerts[name] = {"attempted_at": attempted_at, "at": at, "accepted_at": accepted_at}


def _recorded_job_alerts(receipt):
    alerts = {}
    for event in receipt["events"]:
        if event["kind"] in FAILURE_KINDS and event["delivery"] == "accepted":
            _remember_job_alert(alerts, event["job"], event["attempted_at"], event["at"], event["at"])
    for track in receipt["tracks"].values():
        issue = track["issue"]
        if issue["kind"] not in FAILURE_KINDS:
            continue
        if track["claimed_at"] and not track["pending"]:
            _remember_job_alert(alerts, issue["job"], issue["attempted_at"], track["claimed_at"], track["accepted_at"])
        elif track["accepted_at"]:
            _remember_job_alert(alerts, issue["job"], None, track["accepted_at"], track["accepted_at"])
    return alerts


def _job_alerts(saved, receipt, now):
    recorded = _recorded_job_alerts(receipt)
    if "first_check" not in saved and "job_alerts" not in saved:
        # Older receipts kept delivery evidence in events and active tracks.
        return recorded
    rows = saved["job_alerts"]
    if not isinstance(rows, dict) or rows.keys() - JOBS.keys():
        raise ValueError("Invalid job alert ledger")
    alerts = {}
    for name, entry in rows.items():
        if not isinstance(entry, dict):
            raise ValueError("Invalid job alert")
        at = _optional_time(entry["at"], now)
        attempt = _optional_time(entry["attempted_at"], now)
        accepted = _optional_time(entry["accepted_at"], now)
        if at is None:
            raise ValueError("Missing job alert time")
        _remember_job_alert(
            alerts, name, attempt.isoformat() if attempt else None, at.isoformat(),
            accepted.isoformat() if accepted else None,
        )
    for name, evidence in recorded.items():
        entry = alerts.get(name)
        if entry is None or any(
            value is not None and (entry[field] is None or entry[field] < value)
            for field, value in evidence.items()
        ):
            raise ValueError("Missing recorded job alert")
    return alerts


def _receipts(path, now):
    saved = _read(path, _empty())
    if not isinstance(saved, dict) or type(saved.get("schema_version")) is not int or saved["schema_version"] != 1:
        raise ValueError("Unsupported receipt version")
    decoded = _empty()
    decoded["status"] = _fixed_choice(saved["status"], STATUSES)
    last_check = _optional_time(saved["last_check"], now)
    first_check = _optional_time(saved.get("first_check", saved["last_check"]), now)
    if (first_check is None) != (last_check is None) or (first_check and first_check > last_check):
        raise ValueError("Invalid check times")
    decoded["first_check"] = first_check.isoformat() if first_check else None
    decoded["last_check"] = last_check.isoformat() if last_check else None
    evidence_limit = last_check or now
    retry_at = saved["retry_at"]
    if retry_at is not None:
        retry_at = _timestamp(retry_at)
        if retry_at > now + timedelta(minutes=10080):
            raise ValueError("Invalid retry time")
        decoded["retry_at"] = retry_at.isoformat()
    if not isinstance(saved["issues"], list) or len(saved["issues"]) > len(JOBS):
        raise ValueError("Invalid issue list")
    decoded["issues"] = [_decode_issue(issue, evidence_limit) for issue in saved["issues"]]
    if not isinstance(saved["events"], list) or len(saved["events"]) > MAX_EVENTS:
        raise ValueError("Invalid event list")
    for item in saved["events"]:
        event = _decode_issue(item, evidence_limit)
        at = _optional_time(item["at"], evidence_limit)
        if at is None or (event["attempted_at"] and _timestamp(event["attempted_at"]) > at):
            raise ValueError("Invalid event time")
        delivery = _fixed_choice(item["delivery"], DELIVERY_STATUSES)
        decoded["events"].append({**event, "at": at.isoformat(), "delivery": delivery})
    native = saved["native"]
    if not isinstance(native, dict) or type(native.get("history_match")) is not bool:
        raise ValueError("Invalid native receipt")
    checked_at = _optional_time(native["checked_at"], now)
    setting = native["setting"]
    if setting is not None:
        _fixed_choice(setting, SETTINGS)
    native_status = _fixed_choice(native["status"], DELIVERY_STATUSES)
    if native["history_match"] and native_status != "accepted":
        raise ValueError("Invalid History result")
    decoded["native"] = _native(
        native_status, checked_at.isoformat() if checked_at else None,
        history_match=native["history_match"], setting=setting,
    )
    if not isinstance(saved["tracks"], dict) or len(saved["tracks"]) > 16:
        raise ValueError("Invalid receipt tracks")
    for key, track in saved["tracks"].items():
        if not isinstance(track, dict):
            raise ValueError("Invalid receipt track")
        issue = _decode_issue(track["issue"], evidence_limit)
        if key != _key(issue) or type(track.get("pending")) is not bool:
            raise ValueError("Invalid receipt track")
        accepted_at = _optional_time(track["accepted_at"], evidence_limit)
        claimed_at = _optional_time(track["claimed_at"], evidence_limit)
        decoded["tracks"][key] = {
            "issue": issue,
            "pending": track["pending"],
            "accepted_at": accepted_at.isoformat() if accepted_at else None,
            "claimed_at": claimed_at.isoformat() if claimed_at else None,
        }
    decoded["job_alerts"] = _job_alerts(saved, decoded, evidence_limit)
    if last_check is None and (decoded["events"] or decoded["tracks"] or decoded["job_alerts"]):
        raise ValueError("Missing health check")
    if any(_key(issue) not in decoded["tracks"] for issue in decoded["issues"]):
        raise ValueError("Missing issue track")
    for track in decoded["tracks"].values():
        issue = track["issue"]
        if issue["kind"] == "job_recovered" and track["pending"]:
            alert = decoded["job_alerts"].get(issue["job"])
            if (
                not alert or not alert["accepted_at"] or track["accepted_at"] or track["claimed_at"]
                or (alert["attempted_at"] and alert["attempted_at"] > issue["attempted_at"])
            ):
                raise ValueError("Uncorroborated recovery receipt")
    return decoded


def load(root=ROOT):
    """Read the sanitized dashboard view without performing a health check."""
    cache = _cache(root)
    config = DEFAULTS
    try:
        current = _now(None)
        config = _config(cache / "health_config.json", current)
        return _view(_receipts(cache / "health_receipts.json", current), config)
    except (OSError, ValueError, OverflowError, KeyError, RecursionError):
        return _error_view(config)


@contextmanager
def _exclusive(path):
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            def lock():
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

            def unlock():
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def lock():
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def unlock():
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

        handle.seek(0)
        try:
            lock()
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            yield False
            return
        try:
            yield True
        finally:
            handle.seek(0)
            unlock()


def _key(issue):
    return f"{issue['job'] or 'monitor'}:{issue['kind']}"


def _event(receipt, issue, now, delivery):
    receipt["events"] = [
        *receipt["events"][-(MAX_EVENTS - 1):],
        {**issue, "at": now.isoformat(), "delivery": delivery},
    ]


def _track(issue, pending=True):
    return {"issue": issue, "pending": pending, "accepted_at": None, "claimed_at": None}


def _observe(receipt, issues, jobs, now, native_enabled):
    tracks = receipt["tracks"]
    observed = {_key(issue): issue for issue in issues}
    for key, issue in observed.items():
        track = tracks.get(key)
        if track is None:
            tracks[key] = _track(issue)
        elif track["issue"] != issue:
            if issue["kind"] in FAILURE_KINDS and issue["attempted_at"] <= track["issue"]["attempted_at"]:
                continue
            track["issue"] = issue
            track["pending"] = True
        else:
            continue
        _event(receipt, issue, now, "not_attempted" if native_enabled else "disabled")

    if jobs is None:
        return
    for key in list(tracks):
        if tracks[key]["issue"]["kind"] in STALE_KINDS and key not in observed:
            del tracks[key]

    for name, entry in jobs.items():
        if entry["running"] or entry["failed"]:
            tracks.pop(f"{name}:job_recovered", None)
            continue
        previous = []
        for kind in FAILURE_KINDS:
            track = tracks.get(f"{name}:{kind}")
            if track is not None:
                attempt = _timestamp(track["issue"]["attempted_at"])
                if attempt < entry["attempt"] or (attempt == entry["attempt"] and kind == "job_stuck"):
                    previous.append(track)
        if previous:
            issue = _issue("job_recovered", name, entry["attempt"])
            accepted = any(track["accepted_at"] for track in previous)
            for track in previous:
                del tracks[_key(track["issue"])]
            tracks[_key(issue)] = _track(issue, pending=accepted)
            _event(receipt, issue, now, "not_attempted" if native_enabled else "disabled")


def _due(receipt, jobs, now, config):
    if receipt["retry_at"] and now < _timestamp(receipt["retry_at"]):
        return []
    eligible = {
        _key(issue) for issue in receipt["issues"]
        if receipt["tracks"][_key(issue)]["issue"] == issue
    }
    for name, entry in (jobs or {}).items():
        key = f"{name}:job_recovered"
        track = receipt["tracks"].get(key)
        if (track and not entry["running"] and not entry["failed"]
                and entry["attempt"] >= _timestamp(track["issue"]["attempted_at"])):
            eligible.add(key)
    cooldown = timedelta(minutes=config["cooldown_minutes"])
    due = []
    for key in sorted(eligible):
        track = receipt["tracks"][key]
        issue = track["issue"]
        claimed = track["claimed_at"]
        if not track["pending"] and issue["kind"] not in STALE_KINDS:
            continue
        if issue["kind"] in FAILURE_KINDS:
            prior = receipt["job_alerts"].get(issue["job"])
            if prior and (
                (prior["attempted_at"] is not None and issue["attempted_at"] <= prior["attempted_at"])
                or now - _timestamp(prior["at"]) < cooldown
            ):
                continue
        last_accepted = track["accepted_at"]
        if last_accepted and now - _timestamp(last_accepted) < cooldown:
            continue
        if claimed and now - _timestamp(claimed) < cooldown:
            continue
        due.append(key)
    return due


def _send_native(payload):
    if os.name != "nt":
        return {"status": "unavailable"}
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    if not executable.is_absolute():
        return {"status": "unavailable"}
    script = Path(__file__).with_name("send_health_toast.ps1").resolve()
    native_result = {"status": "error"}
    try:
        with tempfile.TemporaryDirectory(prefix="stock-watch-health-") as temporary:
            path = Path(temporary) / "notification.json"
            path.write_text(json.dumps(payload, ensure_ascii=True), encoding="ascii")
            try:
                result = subprocess.run(
                    [str(executable), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                     "-File", str(script), "-PayloadPath", str(path)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    check=False, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except subprocess.TimeoutExpired:
                native_result = {"status": "uncertain"}
            else:
                native_result = {"status": "uncertain"}
                if result.returncode == 0:
                    try:
                        native_result = json.loads(result.stdout.decode("ascii"))
                    except (ValueError, RecursionError):
                        pass
    except OSError:
        # A temp-file cleanup failure does not change what Windows reported.
        pass
    return native_result


def _deliver(sender, message, now):
    payload = {"tag": "tss" + uuid.uuid4().hex[:12], "message": message}
    try:
        result = sender(payload)
    except Exception:
        result = None
    if not isinstance(result, dict):
        return _native("uncertain", now.isoformat())
    status = result.get("status")
    if not isinstance(status, str) or status not in {"accepted", "disabled", "error", "unavailable", "uncertain"}:
        return _native("uncertain", now.isoformat())
    setting = result.get("setting")
    if not isinstance(setting, str) or setting not in SETTINGS:
        setting = None
    return _native(
        "failed" if status == "error" else status, now.isoformat(),
        history_match=status == "accepted" and result.get("history_match") is True,
        setting=setting,
    )


def _batch(receipt, keys, path, now, config, sender):
    tracks = [receipt["tracks"][key] for key in keys]
    prior_job_alerts = receipt["job_alerts"].copy()
    for track in tracks:
        track["pending"] = False
        track["claimed_at"] = now.isoformat()
        issue = track["issue"]
        if issue["kind"] in FAILURE_KINDS:
            _remember_job_alert(receipt["job_alerts"], issue["job"], issue["attempted_at"], now.isoformat())
    receipt["native"] = _native("uncertain", now.isoformat())
    _write(path, receipt)
    message = "\n".join(track["issue"]["message"] for track in tracks)
    native = _deliver(sender, message, now)
    receipt["native"] = native
    receipt["retry_at"] = None
    if native["status"] in {"failed", "disabled", "unavailable"}:
        receipt["job_alerts"] = prior_job_alerts
        receipt["retry_at"] = (
            now + timedelta(minutes=config["error_retry_minutes"])
        ).isoformat()
    for track in tracks:
        if native["status"] == "accepted":
            track["accepted_at"] = now.isoformat()
            if track["issue"]["kind"] in FAILURE_KINDS:
                issue = track["issue"]
                _remember_job_alert(
                    receipt["job_alerts"], issue["job"], issue["attempted_at"], now.isoformat(), now.isoformat()
                )
        elif receipt["retry_at"]:
            track["pending"] = True
            track["claimed_at"] = None
        issue = track["issue"]
        if issue["kind"] == "job_recovered":
            for event in reversed(receipt["events"]):
                if all(event[key] == value for key, value in issue.items()):
                    event["delivery"] = native["status"]
                    break
            else:
                _event(receipt, issue, now, native["status"])
        else:
            _event(receipt, issue, now, native["status"])


def run(root=ROOT, now=None, sender=None):
    """Check locally and deliver one notification batch when enabled and due."""
    cache = _cache(root)
    config = DEFAULTS
    try:
        current = _now(now)
        config = _config(cache / "health_config.json", current)
        cache.mkdir(parents=True, exist_ok=True)
        with _exclusive(cache / "health.lock") as acquired:
            path = cache / "health_receipts.json"
            receipt = _receipts(path, current)
            if not acquired:
                return _view(receipt, config)
            try:
                state = _read(cache / "state.json", {})
                current = _now(now)
                jobs = _jobs(state, current)
            except (OSError, ValueError, OverflowError, RecursionError):
                jobs = None
            receipt["first_check"] = receipt["first_check"] or current.isoformat()
            if jobs is None:
                issues = [_issue("state_invalid")]
                receipt["status"] = "state_invalid"
            else:
                first_check = _timestamp(receipt["first_check"])
                earliest_job = min((entry["attempt"] for entry in jobs.values()), default=first_check)
                baseline = config["enabled_at"] or min(first_check, earliest_job)
                issues = _issues(jobs, current, baseline, config)
                receipt["status"] = "attention" if issues else ("ok" if jobs else "unchecked")
            receipt["issues"] = issues
            receipt["last_check"] = current.isoformat()
            _observe(receipt, issues, jobs, current, config["native_enabled"])
            if config["native_enabled"] and (keys := _due(receipt, jobs, current, config)):
                _batch(receipt, keys, path, current, config, sender or _send_native)
            _write(path, receipt)
            return _view(receipt, config)
    except (OSError, ValueError, OverflowError, KeyError, RecursionError):
        return _error_view(config)


def demo(root=ROOT, now=None, sender=None):
    """Send one explicit diagnostic toast and preserve the business health view."""
    cache = _cache(root)
    config = DEFAULTS
    try:
        current = _now(now)
        config = _config(cache / "health_config.json", current)
        if not config["native_enabled"]:
            return _native("disabled")
        cache.mkdir(parents=True, exist_ok=True)
        with _exclusive(cache / "health.lock") as acquired:
            if not acquired:
                return _native("unavailable")
            path = cache / "health_receipts.json"
            receipt = _receipts(path, current)
            receipt["native"] = _native("uncertain", current.isoformat())
            _write(path, receipt)
            receipt["native"] = _deliver(
                sender or _send_native, "本機通知測試。觀測站排程狀態請以儀表板為準。", current
            )
            _write(path, receipt)
            return receipt["native"]
    except (OSError, ValueError, OverflowError, KeyError, RecursionError):
        return _native("failed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--native-demo", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    if args.native_demo:
        result = demo(args.root)
    elif args.check:
        try:
            result = run(args.root)
        except Exception:
            result = _error_view()
        try:
            from emotion_alerts import run as check_emotions
            emotional = check_emotions(root=args.root)
            result['emotion_alerts_status'] = emotional['status']
        except Exception:
            result['emotion_alerts_status'] = 'monitor_error'
    else:
        result = load(args.root)
    if sys.stdout is not None:
        print(json.dumps(result, ensure_ascii=True))
    return int(result["status"] in {"monitor_error", "failed", "uncertain", "unavailable"}
               or result.get('emotion_alerts_status') == 'monitor_error')


if __name__ == "__main__":
    raise SystemExit(main())

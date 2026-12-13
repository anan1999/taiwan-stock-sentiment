"""Plan and run the Stock board's offline-first data collection jobs."""

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from collect_worker import BLOCKED, SOURCES
from crawler_automation import _exclusive, _run_subprocess
from daily_common import ROOT, TAIPEI, atomic_write


SCHEMA_VERSION = 1
MAX_FAILURES = 32
MAX_COUNT = 1_000_000_000
COUNT_KEYS = frozenset({
    "records", "requested", "missing", "errors", "sources", "stocks", "days", "requests",
})
WORKER_ERRORS = frozenset({
    "AdapterError", "InvalidCache", "IncompleteCoverage", "MissingPrerequisite",
    "SourceUnavailable", "Busy", "NoReceipt", "InvalidReceipt", "ChildFailed",
    "TimeoutExpired", "Interrupted", "OSError",
})
ENGINE_ERRORS = frozenset({
    "MissingWorkerResult", "InvalidWorkerResult", "WorkerExitMismatch", "RunnerError",
})
EMPTY_RECEIPT = {
    "last_success_at": None,
    "last_attempt_at": None,
    "phase": "idle",
    "failures": 0,
    "next_retry_at": None,
    "status": None,
    "error": None,
    "counts": {},
}
RESULT_KEYS = {"status", "error", "counts"}


def _cache(root):
    return Path(root) / "watch_cache" / "collection"


def _clock(now):
    value = datetime.now(TAIPEI) if now is None else now
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    return value.astimezone(TAIPEI)


def _timestamp(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 32:
        raise ValueError("Invalid timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None or parsed.isoformat() != value:
        raise ValueError("Invalid timestamp")
    return parsed


def _retry_delay(failures):
    return timedelta(seconds=min(900 * 2 ** (failures - 1), 86_400))


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Nonfinite JSON value")


def _read_json(path, size_limit):
    with path.open("rb") as file:
        content = file.read(size_limit + 1)
    if len(content) > size_limit:
        raise ValueError("Oversize JSON document")
    return json.loads(
        content.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant,
    )


def _valid_counts(counts):
    return (
        isinstance(counts, dict)
        and counts.keys() <= COUNT_KEYS
        and all(type(value) is int and 0 <= value <= MAX_COUNT for value in counts.values())
    )


def _valid_result(payload, error_codes, source=None):
    if not isinstance(payload, dict) or not RESULT_KEYS <= payload.keys():
        return False
    if not _valid_counts(payload["counts"]):
        return False
    status, error = payload["status"], payload["error"]
    if status == "ok":
        counts = payload["counts"]
        if source in ("bluesky", "youtube") and any(counts.get(key, 0) <= 0 for key in ("records", "requested", "requests")):
            return False
        nonempty = any(counts.values()) or (counts == {"days": 0} and source in (None, "ptt_backfill"))
        enough = (all(counts[key] > 0 for key in ("requested", "records") if key in counts)
                  and ("requested" not in counts or "records" not in counts or counts["records"] >= counts["requested"]))
        return error is None and nonempty and enough and not counts.get("missing", 0) and not counts.get("errors", 0)
    return status in ("partial", "error") and isinstance(error, str) and error in error_codes


def _valid_receipt(receipt, source=None):
    if not isinstance(receipt, dict) or receipt.keys() != EMPTY_RECEIPT.keys():
        return False
    attempt = _timestamp(receipt["last_attempt_at"])
    success = _timestamp(receipt["last_success_at"])
    retry = _timestamp(receipt["next_retry_at"])
    phase, failures = receipt["phase"], receipt["failures"]
    if attempt is None or type(failures) is not int or not 0 <= failures <= MAX_FAILURES:
        return False

    if phase == "running":
        return (
            receipt["status"] is None and receipt["error"] is None
            and receipt["counts"] == {} and retry is None
            and (success is None or success <= attempt)
        )
    if phase != "finished" or not _valid_result(receipt, WORKER_ERRORS | ENGINE_ERRORS, source):
        return False
    if receipt["status"] == "ok":
        return success is not None and success >= attempt and failures == 0 and retry is None
    return (
        failures > 0 and retry is not None and retry - _retry_delay(failures) >= attempt
        and (success is None or success <= attempt)
    )


def _read_state(root):
    try:
        state = _read_json(_cache(root) / "state.json", 64 * 1024)
        if (
            not isinstance(state, dict)
            or state.keys() != {"schema_version", "sources"}
            or type(state["schema_version"]) is not int
            or state["schema_version"] != SCHEMA_VERSION
            or not isinstance(state["sources"], dict)
            or not state["sources"].keys() <= SOURCES.keys()
            or not all(_valid_receipt(entry, source) for source, entry in state["sources"].items())
        ):
            return {}, "InvalidState"
        return state["sources"], None
    except FileNotFoundError:
        return {}, None
    except OSError:
        return {}, "StateReadError"
    except (ValueError, OverflowError, RecursionError):
        return {}, "InvalidState"


def _persist(cache, entries, updates):
    document = {"schema_version": SCHEMA_VERSION, "sources": {**entries, **updates}}
    atomic_write(cache / "state.json", json.dumps(document, indent=2, allow_nan=False) + "\n")
    entries.update(updates)


def _selected(sources):
    if sources is None:
        return tuple(source for source in SOURCES if SOURCES[source].get("default_enabled", True))
    requested = (sources,) if isinstance(sources, str) else tuple(sources)
    if not requested or any(not isinstance(source, str) or source not in SOURCES for source in requested):
        raise ValueError("Select one or more enabled source IDs from --help.")
    return tuple(source for source in SOURCES if source in requested)


def _projection(entries, selected, *, busy=False, failures=(), state_error=None):
    receipts = {}
    for source in selected:
        entry = entries.get(source, EMPTY_RECEIPT)
        receipts[source] = {**SOURCES[source], **entry, "counts": dict(entry["counts"])}
    output = {
        "schema_version": SCHEMA_VERSION,
        "sources": receipts,
        "blocked": dict(BLOCKED),
        "optional_sources": [source for source in SOURCES if not SOURCES[source].get("default_enabled", True)],
        "busy": busy,
        "failed_sources": [source for source in selected if source in failures],
    }
    if state_error:
        output["state_error"] = state_error
    return output


def _recorded_failures(entries):
    return {source for source, entry in entries.items() if entry["status"] in ("partial", "error")}


def status(root=ROOT):
    """Read recorded outcomes without touching adapters or creating files."""
    entries, error = _read_state(root)
    return _projection(entries, SOURCES, failures=_recorded_failures(entries), state_error=error)


def _activity(entry):
    if entry["next_retry_at"] is not None:
        return _timestamp(entry["next_retry_at"]) - _retry_delay(entry["failures"])
    if entry["phase"] == "finished":
        return _timestamp(entry["last_success_at"])
    return _timestamp(entry["last_attempt_at"])


def _clock_error(entries, now):
    if entries and now < max(map(_activity, entries.values())):
        return "ClockRollback"
    return None


def _schedule(source, entry, now):
    if entry["phase"] == "running":
        return "running", None
    if entry["next_retry_at"] is not None:
        retry = _timestamp(entry["next_retry_at"])
        return ("backoff" if now < retry else "due"), retry
    success = _timestamp(entry["last_success_at"])
    if success is None:
        return "due", None
    due = success + timedelta(seconds=SOURCES[source]["interval_seconds"])
    return ("not_due" if now < due else "due"), due


def plan(root=ROOT, now=None, sources=None):
    """Show current eligibility using the registry and saved receipts only."""
    selected = _selected(sources)
    current = _clock(now)
    entries, error = _read_state(root)
    error = error or _clock_error(entries, current)
    output = _projection(entries, selected, failures=_recorded_failures(entries), state_error=error)
    if error:
        return output
    for source, entry in output["sources"].items():
        state, due_at = _schedule(source, entry, current)
        entry.update(plan_status=state, due_at=due_at.isoformat() if due_at is not None else None)
    return output


def _error_result(error):
    return {"status": "error", "error": error, "counts": {}}


def _worker_result(path, returncode, source=None):
    try:
        result = _read_json(path, 8 * 1024)
    except FileNotFoundError:
        return _error_result("MissingWorkerResult")
    except (OSError, ValueError, RecursionError):
        return _error_result("InvalidWorkerResult")
    if not _valid_result(result, WORKER_ERRORS, source) or result.keys() != RESULT_KEYS:
        return _error_result("InvalidWorkerResult")
    if type(returncode) is not int or (returncode == 0) != (result["status"] == "ok"):
        return _error_result("WorkerExitMismatch")
    return result


def _execute(root, cache, source, runner):
    try:
        with TemporaryDirectory(prefix=f".{source}-", dir=cache) as temp:
            result_path = Path(temp) / "result.json"
            with (cache / f"{source}.log").open("wb") as log:
                completed = runner(
                    [sys.executable, str(root / "collect_worker.py"),
                     "--source", source, "--result", str(result_path)],
                    cwd=root,
                    timeout=SOURCES[source]["timeout_seconds"],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=False,
                )
            return _worker_result(result_path, getattr(completed, "returncode", None), source)
    except subprocess.TimeoutExpired:
        return _error_result("TimeoutExpired")
    except OSError:
        return _error_result("OSError")
    except Exception:
        return _error_result("RunnerError")


def _started(previous, now):
    return {
        **EMPTY_RECEIPT,
        "last_success_at": previous["last_success_at"],
        "last_attempt_at": now.isoformat(),
        "phase": "running",
        "failures": previous["failures"],
        "counts": {},
    }


def _finished(receipt, result, now):
    if result["status"] == "ok":
        success, failures, retry = now.isoformat(), 0, None
    else:
        success = receipt["last_success_at"]
        failures = min(receipt["failures"] + 1, MAX_FAILURES)
        retry = (now + _retry_delay(failures)).isoformat()
    return {
        **receipt,
        **result,
        "phase": "finished",
        "failures": failures,
        "last_success_at": success,
        "next_retry_at": retry,
    }


def _run_locked(root, cache, now, selected, runner, force, limit):
    entries, error = _read_state(root)
    current = _clock(now)
    error = error or _clock_error(entries, current)
    if error:
        return _projection(entries, selected, state_error=error)

    recovered = {
        source: _finished(entry, _error_result("Interrupted"), current)
        for source, entry in entries.items()
        if entry["phase"] == "running"
    }
    failures = _recorded_failures(entries) | recovered.keys()
    try:
        if recovered:
            _persist(cache, entries, recovered)
        launched = 0
        for source in selected:
            if launched == limit:
                break
            observed = _clock(now)
            if observed < current:
                return _projection(entries, selected, failures=failures, state_error="ClockRollback")
            current = observed
            previous = entries.get(source, EMPTY_RECEIPT)
            if not force and _schedule(source, previous, current)[0] != "due":
                continue
            receipt = _started(previous, current)
            _persist(cache, entries, {source: receipt})
            launched += 1
            result = _execute(root, cache, source, runner)
            observed = _clock(now)
            if observed < current:
                return _projection(entries, selected, failures=failures, state_error="ClockRollback")
            current = observed
            _persist(cache, entries, {source: _finished(receipt, result, current)})
            if result["status"] == "ok":
                failures.discard(source)
            else:
                failures.add(source)
    except OSError:
        return _projection(entries, selected, failures=failures, state_error="StateWriteError")
    return _projection(entries, selected, failures=failures)


def run(root=ROOT, now=None, sources=None, runner=None, force=False, max_jobs=None):
    """Run eligible sources sequentially under the shared production and collection locks."""
    selected = _selected(sources)
    limit = len(SOURCES) if max_jobs is None else max_jobs
    if type(limit) is not int or not 1 <= limit <= len(SOURCES):
        raise ValueError(f"max_jobs must be between 1 and {len(SOURCES)}")
    if now is not None:
        _clock(now)
    root = Path(root).resolve()
    cache = _cache(root)
    runner = _run_subprocess if runner is None else runner
    try:
        with _exclusive(root / "watch_cache" / "automation" / "run.lock") as automation_lock:
            if automation_lock:
                with _exclusive(cache / "run.lock") as collection_lock:
                    if collection_lock:
                        return _run_locked(root, cache, now, selected, runner, force, limit)
    except OSError:
        return _projection({}, selected, state_error="LockError")
    entries, error = _read_state(root)
    return _projection(entries, selected, busy=True, failures=_recorded_failures(entries), state_error=error)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Jobs use the project folder containing this script. Enabled sources: " + ", ".join(SOURCES),
        allow_abbrev=False,
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--status", action="store_true", help="Show recorded outcomes offline (default).")
    modes.add_argument("--plan", action="store_true", help="Show which sources are due, offline.")
    modes.add_argument("--run", action="store_true", help="Allow due sources to collect data.")
    parser.add_argument("--sources", nargs="+", metavar="SOURCE", help="Limit to enabled source IDs.")
    parser.add_argument("--force", action="store_true", help="Run selected sources regardless of timing.")
    parser.add_argument("--max-jobs", type=int, metavar="N", help="Limit the number of worker launches.")
    args = parser.parse_args(argv)
    if not args.run and (args.force or args.max_jobs is not None):
        parser.error("--force and --max-jobs require --run.")
    try:
        selected = _selected(args.sources)
        if args.run:
            result = run(sources=selected, force=args.force, max_jobs=args.max_jobs)
        elif args.plan:
            result = plan(sources=selected)
        else:
            result = status()
            if args.sources is not None:
                result["sources"] = {source: result["sources"][source] for source in selected}
                result["failed_sources"] = [source for source in result["failed_sources"] if source in selected]
    except ValueError as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130
    print(json.dumps(result, indent=2))
    return int(bool(result.get("state_error") or (args.run and result["failed_sources"])))


if __name__ == "__main__":
    raise SystemExit(main())

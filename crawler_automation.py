"""Run the Stock board collection jobs on a Taipei-time schedule."""

import argparse
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
import errno
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

from daily_common import ROOT, TAIPEI, atomic_write


JOBS = ("snapshot", "daily", "backfill")
JOB_TIMEOUT = 30 * 60


def _cache(root):
    return Path(root) / "watch_cache" / "automation"


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(TAIPEI) if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def status(root=ROOT):
    """Read the most recent job results without accessing child logs."""
    try:
        saved = json.loads((_cache(root) / "state.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        return {"state_error": type(exc).__name__}
    if not isinstance(saved, dict):
        return {"state_error": "InvalidState"}

    state = {}
    for job in JOBS:
        entry = saved.get(job)
        if not isinstance(entry, dict):
            continue
        attempt = _timestamp(entry.get("attempted_at"))
        if attempt is None:
            continue
        error = entry.get("error")
        code = entry.get("exit_code")
        result = {
            "attempted_at": attempt.isoformat(timespec="seconds"),
            "exit_code": code if type(code) is int else None,
            "error": error if isinstance(error, str) and error.isidentifier() else None,
        }
        phase=entry.get("phase")
        if phase in ("running","finished"):
            result["phase"]=phase
        if job == "daily":
            success = _date(entry.get("last_success_day"))
            if success is not None:
                result["last_success_day"] = success.isoformat()
        state[job] = result
    return state


@contextmanager
def _exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            yield False
        else:
            yield True


def _backfill_start(root, end):
    available = set()
    for path in (root / "data").glob("[0-9]" * 8 + ".json"):
        stem = path.stem
        day = _date(f"{stem[:4]}-{stem[4:6]}-{stem[6:]}")
        if day is not None and day <= end:
            available.add(day)

    start = min(available, default=end + timedelta(days=1))
    try:
        quality = json.loads((root / "watch_cache" / "quality_report.json").read_text(
            encoding="utf-8-sig"
        ))
    except (OSError, ValueError):
        quality = None
    if isinstance(quality, dict):
        report_start = _date(quality.get("start"))
        if report_start is not None:
            start = min(start, report_start)
    while start <= end and start in available:
        start += timedelta(days=1)
    return start if start <= end else None


def _run_subprocess(command, *, cwd, timeout, stdout, stderr, check):
    """Wait for the job and terminate its children when it times out."""
    with subprocess.Popen(
        command, cwd=cwd, stdout=stdout, stderr=stderr, start_new_session=os.name != "nt"
    ) as process:
        try:
            code = process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=10, check=False,
                    )
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if process.poll() is None:
                process.kill()
            raise
    if check and code:
        raise subprocess.CalledProcessError(code, command)
    return subprocess.CompletedProcess(command, code)


def run(root=ROOT, now=None, runner=None, notifier=None):
    """Run jobs that are due, using an injectable clock and subprocess runner."""
    root = Path(root).resolve()
    cache = _cache(root)
    runner = _run_subprocess if runner is None else runner
    with _exclusive(cache / "run.lock") as locked:
        state = status(root)
        if not locked:
            return {**state, "busy": True, "failed_jobs": []}

        current = datetime.now(TAIPEI) if now is None else now
        current = current.replace(tzinfo=TAIPEI) if current.tzinfo is None else current.astimezone(TAIPEI)
        report_day = (current - timedelta(hours=9)).date()
        failed = []

        def execute(job, script, *args):
            attempted_at = datetime.now(TAIPEI) if now is None else current
            result = dict(attempted_at=attempted_at.isoformat(timespec="seconds"), exit_code=None, error=None,phase="running")
            if job=="daily" and state.get(job,{}).get("last_success_day"):
                result["last_success_day"]=state[job]["last_success_day"]
            state[job]=result
            atomic_write(cache/"state.json",json.dumps(state,indent=2)+"\n")
            try:
                with (cache / f"{job}.log").open("wb") as log:
                    completed = runner(
                        [sys.executable, str(root / script), *args], cwd=root, timeout=JOB_TIMEOUT,
                        stdout=log, stderr=subprocess.STDOUT, check=False,
                    )
                result["exit_code"] = completed.returncode
            except Exception as exc:
                result["error"] = type(exc).__name__

            result["phase"]="finished"
            if result["exit_code"] != 0 or result["error"]:
                failed.append(job)
            if job == "daily":
                success = state.get(job, {}).get("last_success_day")
                if result["exit_code"] == 0 and result["error"] is None:
                    success = report_day.isoformat()
                if success:
                    result["last_success_day"] = success
            state[job] = result
            state.pop("state_error", None)
            atomic_write(cache / "state.json", json.dumps(state, indent=2) + "\n")

        last_snapshot = _timestamp(state.get("snapshot", {}).get("attempted_at"))
        hour_start = current.replace(minute=0, second=0, microsecond=0)
        if last_snapshot is None or last_snapshot < hour_start:
            execute("snapshot", "snapshot_capture.py", "--pages", "2", "--root", str(root), "--execute")

        last_daily = state.get("daily", {}).get("last_success_day")
        if current.time() >= time(9, 5) and last_daily != report_day.isoformat():
            execute("daily", "daily_pipeline.py", "--no-local-review")

        history_end = current.date() - timedelta(days=1)
        start = _backfill_start(root, history_end)
        if start is not None:
            execute(
                "backfill", "history_backfill.py", "--start", start.isoformat(), "--end",
                history_end.isoformat(), "--limit-days", "2", "--root", str(root), "--retry-aware", "--execute",
            )

        try:
            if notifier is None:
                from health_notifications import run as notifier
            notification=notifier(root=root,now=current if now is not None else None)
            notification_status=notification.get('status','monitor_error') if isinstance(notification,dict) else 'monitor_error'
        except Exception:
            notification_status='monitor_error'
        return {**state, "busy": False, "failed_jobs": failed,"notification_status":notification_status}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--run", action="store_true", help="Run jobs that are due.")
    modes.add_argument("--status", action="store_true", help="Show recorded job results (default).")
    parser.add_argument("--root", type=Path, default=ROOT, help="Project folder containing the job scripts.")
    args = parser.parse_args(argv)
    result = run(args.root) if args.run else status(args.root)
    print(json.dumps(result, indent=2))
    return int(bool(result.get("failed_jobs") or result.get("state_error")))


if __name__ == "__main__":
    raise SystemExit(main())

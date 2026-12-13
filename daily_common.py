import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parent
TAIPEI = timezone(timedelta(hours=8))


def report_day():
    """Most recent completed interval ends at 09:00 Taipei time."""
    return (datetime.now(TAIPEI) - timedelta(hours=9)).date()


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(text)
            tmp.close()
            os.replace(temp, path)
        finally:
            tmp.close()
            temp.unlink(missing_ok=True)


"""Taipei PTT minute stamps are interpreted using the article's nearest local year."""
import re
from datetime import timedelta
from daily_common import TAIPEI

STAMP = re.compile(r'(?<!\d)(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})(?!\d)')


def eligible(posted, comment):
    """Conservatively retain comments from publication minute to next 09:00 exclusive."""
    match = STAMP.search(str(comment.get('留言時間','')))
    if not match or posted.tzinfo is None:
        return False
    posted = posted.astimezone(TAIPEI).replace(second=0,microsecond=0)
    month,day,hour,minute = map(int,match.groups())
    year = posted.year + int(posted.month == 12 and month == 1)
    try:
        stamp = posted.replace(year=year,month=month,day=day,hour=hour,minute=minute)
    except ValueError:
        return False
    end = (posted + timedelta(hours=15)).replace(hour=9, minute=0)
    return posted <= stamp < end

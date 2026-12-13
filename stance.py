"""Transparent directional language rules. Keep commenter identifiers out of outputs."""
import re
import json
import hashlib
from cutoff import eligible
from daily_common import ROOT, atomic_write
from market_watch import CACHE
from watch_data import read_articles, parse_date

LONG = r'看好|看多|做多|作多|轉多|偏多|加碼|買進|買入|上看|歐印|抄底|起飛|噴出|利多|續抱|逢低買|越跌越買|會漲|要漲|多軍|漲停'
SHORT = r'看壞|看空|做空|作空|放空|轉空|偏空|減碼|賣出|下看|出清|崩盤|利空|趕快跑|會跌|要跌|空軍|跌停'
DIRECTION = re.compile(r'(?P<neg>沒有|不要|不再|不會|不是|不|別|沒)?(?:太|再|敢|能)?(?:(?P<long>'+LONG+r')|'+SHORT+r')')
IRONY = re.compile(r'反串|反著看|謝謝明燈|穩了.{0,6}(?:逃|跑|反|怕)|[（(]反[）)]|才怪|好棒棒|救救我|笑死|反指標|越攤越平')


def label(text):
    if IRONY.search(text):
        return 3
    if re.search(r"不認為|不覺得|不相信|[多空]軍被|空軍慘|多軍慘",text):
        return 2
    matches = [m for m in DIRECTION.finditer(text) if not m['neg']]
    signs = {bool(m['long']) for m in matches}
    if len(signs)!=1 or '？' in text or '?' in text:
        return 2
    return 0 if True in signs else 1


def measure(comments):
    counts = [0]*4
    for t in comments:
        counts[label(t)] += 1
    return counts


def enrich(data):
    by_id={}
    version=hashlib.sha256((ROOT/'stance.py').read_bytes()+(ROOT/'cutoff.py').read_bytes()).digest()
    for f in sorted((ROOT/'data').glob('????????.json'),reverse=True):
        dest=CACHE/'stance'/f.name
        key=hashlib.sha256(version+f.read_bytes()).hexdigest()
        cached=json.loads(dest.read_bytes()) if dest.exists() else {}
        if cached.get('key')!=key:
            values={}
            for item in read_articles(f,[]):
                try:
                    posted=parse_date(item['d_日期'])
                    uid=hashlib.sha256(str((posted.isoformat(),item['c_標題'],item.get('b_作者'))).encode()).hexdigest()[:24]
                    values[uid]=measure(m['留言內容'] for m in item['g_推文'].values() if eligible(posted,m))
                except (KeyError,ValueError,TypeError,AttributeError):
                    continue
            cached={'key':key,'values':values}
            atomic_write(dest,json.dumps(cached))
        by_id.update(cached['values'])
    from social_api import batches
    for f,items in batches():
        for item in items:
            by_id[(item['source'],item['id'])]=measure(item.get('comments',[]))
    for row,uid in zip(data['rows'],data.pop('ids'),strict=True):
        counts=by_id[tuple(uid) if isinstance(uid,list) else uid]
        if sum(counts)!=row[5]:
            raise ValueError('Comment count mismatch')
        row.append(counts)


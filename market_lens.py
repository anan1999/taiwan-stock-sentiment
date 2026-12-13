"""Exchange issuer industries and local PTT comment cues for the dashboard."""
import hashlib
import json
import re
import unicodedata

from requests import RequestException

import market_watch
from cutoff import eligible
from daily_common import ROOT, atomic_write
from market_watch import CACHE
from stance import DIRECTION
from watch_data import parse_date, read_articles


INDUSTRIES = {
    '01': '水泥工業', '02': '食品工業', '03': '塑膠工業', '04': '紡織纖維',
    '05': '電機機械', '06': '電器電纜', '08': '玻璃陶瓷', '09': '造紙工業',
    '10': '鋼鐵工業', '11': '橡膠工業', '12': '汽車工業', '14': '建材營造',
    '15': '航運業', '16': '觀光餐旅', '17': '金融保險', '18': '貿易百貨',
    '19': '綜合', '20': '其他', '21': '化學工業', '22': '生技醫療業',
    '23': '油電燃氣業', '24': '半導體業', '25': '電腦及週邊設備業', '26': '光電業',
    '27': '通信網路業', '28': '電子零組件業', '29': '電子通路業', '30': '資訊服務業',
    '31': '其他電子業', '32': '文化創意業', '33': '農業科技業', '35': '綠能環保',
    '36': '數位雲端', '37': '運動休閒', '38': '居家生活', '91': '存託憑證',
}
EXCHANGES = (
    ('tpex', market_watch.OTC, 'SecuritiesCompanyCode', 'SecuritiesIndustryCode', 'Date'),
    ('twse', market_watch.LISTED, '公司代號', '產業別', '出表日期'),
)

URL = re.compile(r'https?://\S+', re.I)
QUOTED = re.compile(r'「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"')
DOUBT = re.compile(
    r'\?|(?:嗎|麼|呢)(?:\W|$)|要不要|會不會|能不能|可不可以|是[否不]是|是否|'
    r'可能|機率|未必|不一定|說不定|不知道|難說|難保|看情況|看狀況|先觀望|'
    r'如果|假如|萬一|要是|只要|不認為|不覺得|不相信'
)
ATTRIBUTION = re.compile(
    r'聽說|據說|有人(?:說|喊|看)|大家(?:都)?(?:說|喊|看)|'
    r'(?:他|你|老師|外資|投顧|新聞|法人|分析師|原[POpo]+)(?:都|也|在)?(?:說|喊|看多|看空)'
)
PAST = re.compile(r'昨天|前天|上週|上周|上個月|盤中|剛才|剛剛|曾經|之前|當初')
IRONY_TAG = re.compile(r'\(反\)|才怪|謝謝明燈|(?:^|[，,\s])反串[啦喔啊]?(?:[!。\s]|$)|我(?:只?是|在)反串')
IRONY_CONTRAST = re.compile(
    r'穩了.{0,10}(?:先[跑逃]|快[跑逃]|跌停|下市)|你先買.{0,8}我先[跑賣]|喊[多空].{0,8}反著[做看]|'
    r'越跌越健康.{0,12}(?:下市|套牢|斷頭|畢業|破產)|'
    r'(?:好棒棒|送幸福|感恩主力).{0,14}(?:跌停|套牢|斷頭|畢業|歸零)'
)
ORDINARY_TERMS = (
    '利多', '利空', '多軍', '空軍', '漲停', '跌停', '起飛', '噴出', '崩盤', '歐印',
)
EXPLICIT_POSITION = re.compile(
    r'(?P<long>我(?:還|先|要|會|已經)?(?:買了|買單已掛|押漲)|我(?:要|會|先)接刀)|'
    r'我(?:先|要|會|已經)?(?:押跌|賣了|空一張|續空)|我先空|空單(?:續抱|留倉)'
)
NEGATION = re.compile(r'不|別|沒有|沒|尚未')
CLAUSE_END = re.compile(r'[,，、。!！;；\n]|但是|但(?=我)|不過')


def _read_json(path):
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _sectors():
    sectors = {}
    for market, *_ in EXCHANGES:
        saved = _read_json(CACHE / 'lens' / f'{market}.json')
        codes = saved.get('codes', {})
        if isinstance(codes, dict):
            sectors.update({stock: INDUSTRIES.get(code, code) for stock, code in codes.items()
                            if isinstance(code, str) and code})
    return sectors


def refresh():
    """Refresh each exchange independently and retain its last good offline data."""
    for market, url, stock_field, industry_field, date_field in EXCHANGES:
        try:
            rows = market_watch.get(url)
            codes = {str(row[stock_field]).strip(): str(row[industry_field]).strip()
                     for row in rows if row[industry_field] and row[stock_field]}
            if not codes or not all(stock.isdigit() for stock in codes):
                raise ValueError('Invalid issuer industry list')
            source_dates = sorted({str(row[date_field]) for row in rows if row.get(date_field)})
            payload = {'source_dates': source_dates, 'codes': codes}
            atomic_write(CACHE / 'lens' / f'{market}.json', json.dumps(payload, ensure_ascii=False))
            print(f'Issuer industries {market.upper()}: {len(codes)}')
        except (RequestException, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print(f'Issuer industries {market.upper()} unavailable: {type(exc).__name__}')
    return _sectors()


def _comment_cue(raw):
    text = unicodedata.normalize('NFKC', raw)
    text = QUOTED.sub(' ', URL.sub(' ', text))
    doubt = DOUBT.search(text)
    if IRONY_TAG.search(text) or (not doubt and IRONY_CONTRAST.search(text)):
        return 0
    if doubt or ATTRIBUTION.search(text) or PAST.search(text):
        return None

    cues = set()
    for clause in CLAUSE_END.split(text):
        positions = list(EXPLICIT_POSITION.finditer(clause))
        for match in positions:
            if not NEGATION.search(clause[:match.start()]):
                cues.add(1 if match['long'] else 2)
        for match in DIRECTION.finditer(clause):
            if (not match['neg'] and not match[0].endswith(ORDINARY_TERMS) and
                    not NEGATION.search(clause[:match.start()]) and
                    not any(pos.start() <= match.start() < pos.end() for pos in positions)):
                cues.add(1 if match['long'] else 2)
    return cues.pop() if len(cues) == 1 else None


def _count_comments(posted, comments):
    counts = [0, 0, 0]
    for comment in comments:
        if eligible(posted, comment):
            raw = comment.get('留言內容')
            cue = _comment_cue(raw) if isinstance(raw, str) else None
            if cue is not None:
                counts[cue] += 1
    return counts


def _file_counts(file, version):
    dest = CACHE / 'lens' / 'comments' / file.name
    key = hashlib.sha256(version + file.read_bytes()).hexdigest()
    cached = _read_json(dest)
    if cached.get('key') == key and isinstance(cached.get('values'), dict):
        return cached['values']

    values = {}
    for item in read_articles(file, []):
        try:
            posted = parse_date(item['d_日期'])
            identity = posted.isoformat(), item['c_標題'], item.get('b_作者')
            uid = hashlib.sha256(str(identity).encode()).hexdigest()[:24]
            values[uid] = _count_comments(posted, item['g_推文'].values())
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    try:
        atomic_write(dest, json.dumps({'key': key, 'values': values}, separators=(',', ':')))
    except OSError:
        pass
    return values


def enrich(data):
    """Return row-aligned PTT counts and issuer industry labels without mutating data."""
    ptt_ids = [uid if row[8] == 'PTT' and isinstance(uid, str) else None
               for uid, row in zip(data['ids'], data['rows'], strict=True)]
    by_id = {}
    if any(ptt_ids):
        version = hashlib.sha256(b''.join((ROOT / name).read_bytes() for name in (
            'market_lens.py', 'stance.py', 'watch_data.py', 'cutoff.py', 'pttcrawler(daytime).py',
        ))).digest()
        for file in sorted((ROOT / 'data').glob('????????.json'), reverse=True):
            try:
                by_id.update(_file_counts(file, version))
            except (OSError, UnicodeError):
                print(f'PTT cue data unavailable: {file.name}')
    return {'sectors': _sectors(), 'cues': [by_id.get(uid, [0, 0, 0]) for uid in ptt_ids]}


if __name__ == '__main__':
    refresh()

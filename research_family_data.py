"""Offline research inputs; current dashboard aggregates are exploratory only."""
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime, time
from html.parser import HTMLParser
from pathlib import Path

from daily_common import ROOT, TAIPEI
from research_dataset import build
from walkforward import _day, _number

SIGNALS = ('a', 'c', 'ai', 'stance', 'center', 'aspect', 'vix', 'pc', 'oi')


def _clock(value):
    if value is None:
        return datetime.now(TAIPEI)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('Expected an aware research time')
    return value.astimezone(TAIPEI)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


class _Payload(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.count = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and len({key for key, _ in attrs}) != len(attrs):
            raise ValueError('Duplicate script attributes')
        attrs = dict(attrs)
        if tag == 'script' and attrs.get('id') == 'data':
            if self.active or attrs.get('type') != 'application/json':
                raise ValueError('Expected one JSON data script')
            self.count += 1
            self.active = True

    def handle_endtag(self, tag):
        if tag == 'script':
            self.active = False

    def handle_data(self, text):
        if self.active:
            self.parts.append(text)


def read_dashboard(path):
    """Parse only embedded JSON, never execute the report's JavaScript."""
    path = Path(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError('Dashboard exceeds research input limit')
    raw = path.read_bytes()
    parser = _Payload()
    parser.feed(raw.decode('utf-8-sig'))
    parser.close()
    if parser.count != 1 or parser.active:
        raise ValueError('Expected one complete JSON data script')
    data = json.loads(''.join(parser.parts), object_pairs_hook=_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON')))
    if not isinstance(data, dict):
        raise ValueError('Expected dashboard object')
    return data, hashlib.sha256(raw).hexdigest()


def _optional(value):
    if value is not None and (not _number(value) or not -100 <= value <= 100):
        raise ValueError('Expected a finite sentiment value or null')
    return value


def _vector(value, counts=False):
    if (not isinstance(value, list) or len(value) != 4
            or any(not _number(x) or x < 0 or (counts and type(x) is not int) for x in value)):
        raise ValueError('Invalid emotion or stance counts')
    return value


def _mean(values):
    return _js_sum(values) / len(values) if values else None


def _js_sum(values):
    # Python 3.12 sum compensates float cancellation; the dashboard's reduce
    # adds left-to-right as binary64. Preserve exact threshold-zero behavior.
    total = 0.0
    for value in values:
        total += float(value)
    return total


def _js_values(mapping):
    # Object.entries visits canonical array-index keys before other keys.
    indexes = sorted((int(key), key) for key in mapping if isinstance(key, str)
                     and key.isascii() and key.isdecimal() and str(int(key)) == key
                     and int(key) < 4294967295)
    indexed = {key for _, key in indexes}
    return [mapping[key] for _, key in indexes] + [value for key, value in mapping.items() if key not in indexed]


def _mood(values):
    total = _js_sum(values)
    if not math.isfinite(total):
        raise ValueError('Emotion counts overflow')
    return 100 * (2 * values[0] / total - 1) if total else None


def _percentile(value, history, minimum=5):
    prior = [x for x in history if x is not None]
    if value is None or len(prior) < minimum:
        return None
    return 100 * (sum(x < value for x in prior) + .5 * sum(x == value for x in prior)) / len(prior)


def dashboard_signals(data, as_of=None):
    """Match the unfiltered TAIEX dashboard formulas, retaining missing-value days."""
    current = _clock(as_of)
    if not isinstance(data, dict) or not isinstance(data.get('rows'), list) or not isinstance(data.get('market'), dict):
        raise ValueError('Dashboard rows and market required')
    if len(data['rows']) > 200000 or not isinstance(data.get('options', {}), dict):
        raise ValueError('Invalid dashboard research input')
    market = {}
    for day, row in data['market'].items():
        _day(day)
        if not isinstance(row, list) or not row or not _number(row[0]) or row[0] <= 0:
            raise ValueError('Invalid market close')
        market[day] = float(row[0])
    options = data.get('options', {})
    for day, row in options.items():
        _day(day)
        if not isinstance(row, dict) or any(
            v is not None and (not _number(v) or v < 0)
            for key, v in row.items() if key in ('pc', 'oi', 'vix')
        ):
            raise ValueError('Invalid derivative quote')
    options = {day: {key: float(value) if value is not None else None
                     for key, value in row.items() if key in ('pc', 'oi', 'vix')}
               for day, row in options.items()}
    groups = defaultdict(list)
    for row in data['rows']:
        if not isinstance(row, list) or len(row) != 14:
            raise ValueError('Expected complete fourteen-column dashboard rows')
        day = _day(row[0])
        _vector(row[3]); _vector(row[4]); _vector(row[9], counts=True)
        if type(row[5]) is not int or row[5] < 0 or sum(row[9]) != row[5]:
            raise ValueError('Comment and stance counts differ')
        _optional(row[10])
        if not isinstance(row[11], dict):
            raise ValueError('Expected aspect map')
        if any(not isinstance(key, str) for key in row[11]):
            raise ValueError('Expected string aspect identifiers')
        for value in row[11].values():
            _optional(value)
        if datetime.combine(day, time(9), TAIPEI) <= current:
            groups[row[0]].append(row)
    calendar = sorted(market)
    days = sorted(groups)
    stats = {}
    for index, day in enumerate(days):
        rows = groups[day]
        vectors = [[_js_sum(row[column][i] for row in rows) for i in range(4)] for column in (3, 4, 9)]
        a, c, stance = vectors
        known = stance[0] + stance[1]
        tones = [row[10] for row in rows if row[10] is not None]
        aspects = [_mean([v for v in _js_values(row[11]) if v is not None]) for row in rows]
        s = {'a': _mood(a), 'c': _mood(c), 'ai': _mean(tones),
             'stance': 100 * (stance[0] - stance[1]) / known if known else None,
             'aspect': _mean([x for x in aspects if x is not None])}
        prior_market = [key for key in calendar if key < day]
        close_day = prior_market[-1] if prior_market else None
        if close_day and (_day(day) - _day(close_day)).days > 12:
            close_day = None
        j = calendar.index(close_day) if close_day is not None else -1
        old = calendar[j - 5] if j >= 5 else None
        s['momentum'] = (100 * (market[close_day] / market[old] - 1)
                         if old and (_day(close_day) - _day(old)).days <= 16 else None)
        history = [stats[key] for key in days[max(0, index - 20):index]]
        parts = [_percentile(s[key], [p[key] for p in history])
                 for key in ('a', 'c', 'ai', 'stance', 'momentum')]
        s['center'] = (_mean(parts) - 50
                       if all(x is not None for x in parts) and len(rows) >= 3 and known >= 5 else None)
        for key in ('pc', 'oi', 'vix'):
            base = [options.get(d, {}).get(key) for d in calendar[max(0, j - 20):j]] if j >= 0 else []
            rank = (_percentile(options.get(close_day, {}).get(key), base, minimum=20)
                    if len(base) == 20 and all(x is not None for x in base) else None)
            s[key] = rank - 50 if rank is not None else None
        if any(value is not None and not _number(value) for value in s.values()):
            raise ValueError('Aggregate outside numeric range')
        stats[day] = s
    return {key: [{'date': day, 'value': stats[day][key]} for day in days] for key in SIGNALS}


def build_bundle(root=ROOT, now=None):
    root = Path(root)
    current = _clock(now)
    dashboard, digest = read_dashboard(root / 'dashboard.html')
    exploratory = dashboard_signals(dashboard, current)
    strict = build(root=root, exploratory=False, as_of=current)
    return {'as_of': current.isoformat(),
            'signal_sets': {'point_in_time': {key: strict['signals'] if key == 'a' else None for key in SIGNALS},
                            'exploratory': exploratory},
            'inputs': {'dashboard_sha256': digest, 'strict_input_sha256': strict['input_sha256'],
                       'strict_counts': strict['counts'], 'strict_unavailable_signals': [k for k in SIGNALS if k != 'a']},
            'limitations': ['看板現有聚合資料僅供探索，不能從日期推定當時已取得。',
                            '嚴格模式只有原始文章用詞訊號；其他八項缺少可驗證的截止前輸入，保留為不可評估。',
                            '詞典與模型的歷史版本尚未隔離；目前清單是回顧比較，並非歷史結果揭露前的事前註冊。']}

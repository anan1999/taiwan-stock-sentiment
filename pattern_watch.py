"""Find reproducible local posting-pattern candidates in PTT article bodies."""
from array import array
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from daily_common import ROOT, TAIPEI, atomic_write


SCHEMA_VERSION = 1
DEFAULTS = {
    'min_chars': 80,
    'max_near_chars': 4000,
    'near_threshold': 0.85,
    'candidate_cap': 1_000_000,
    'rapid_min_posts': 3,
    'rapid_minutes': 30,
    'burst_min_posts': 3,
    'burst_minutes': 60,
}
FLAG_NAMES = ('exact_duplicate', 'near_duplicate', 'rapid_posts', 'shared_burst')
FLAG_ORDER = {name: index for index, name in enumerate(FLAG_NAMES)}
COUNT_NAMES = (*FLAG_NAMES, 'input_rows', 'invalid_rows', 'repeated_captures',
               'distinct_posts', 'short_posts')
LIMIT_NAMES = ('near_candidates_checked', 'near_candidates_cap', 'near_excluded_long',
               'near_eligible_posts', 'invalid_timestamps', 'missing_authors',
               'rapid_eligible_posts', 'shared_burst_eligible_posts')
SOURCE_LIMIT_NAMES = ('source_files', 'source_recovered_files', 'source_recovered_rows',
                      'source_unreadable_files', 'source_invalid_rows')
UID = re.compile(r'[0-9a-f]{24}\Z')
PTT_AUTHOR = re.compile(r'([A-Za-z][A-Za-z0-9]*)[ \t]+\([^\r\n]*\)\Z')
AWARE_ISO = re.compile(
    r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}'
    r'(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z'
)
BREAKS = re.compile(r'[\r\n]+|[ \t]{2,}')
FOOTER = re.compile(r'^(?:--+\s*$|[※◆]\s*(?:發信站|文章網址|編輯|來自|from\b))', re.I)
NON_BODY = re.compile(
    r'^(?:[>:]|(?:※\s*)?引述[《「]|(?:推|噓|→)\s*[\w.-]+\s*:'
    r'|(?:作者|看板|標題|時間)\s*:|(?:作者|看板)\s+[\w.-]+(?:\s+\(.*\))?\s*$'
    r'|標題\s+\[|時間\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b)',
    re.I,
)
URL = re.compile(r'''(?:https?://|ftp://|www\.)[^\s<>{}\[\]"'，。！？；、」』）]+''', re.I)
SPACE = re.compile(r'\s+')
FREQUENCY_BUCKETS = 1 << 18


@dataclass(frozen=True)
class Article:
    author: str
    posted: datetime | None
    length: int
    digest: str
    near_body: str

    def preference(self):
        # Multiple snapshots of one ID can differ. Choose consistently and
        # prefer a snapshot with usable metadata and a fuller article body.
        return (self.posted is not None, bool(self.author), self.length, self.digest,
                self.posted.isoformat() if self.posted else '', self.author)


def normalize_body(body):
    parts = []
    for line in BREAKS.split(unicodedata.normalize('NFKC', body)):
        line = line.strip()
        if FOOTER.match(line):
            break
        if line and not NON_BODY.match(line):
            parts.append(URL.sub('', line))
    return SPACE.sub('', ''.join(parts))


def _timestamp(value):
    if not isinstance(value, str) or not AWARE_ISO.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value).astimezone(TAIPEI)
    except (ValueError, OverflowError):
        return None


def _author(value):
    if not isinstance(value, str):
        return ''
    author = unicodedata.normalize('NFKC', value).strip()
    match = PTT_AUTHOR.fullmatch(author)
    return match[1] if match else author


def _settings(overrides):
    unknown = overrides.keys() - DEFAULTS.keys()
    if unknown:
        raise TypeError(f'Unknown pattern settings: {", ".join(sorted(unknown))}')
    settings = dict(DEFAULTS, **overrides)
    for key, minimum in (('min_chars', 3), ('max_near_chars', 3), ('candidate_cap', 0),
                         ('rapid_min_posts', 2), ('rapid_minutes', 0),
                         ('burst_min_posts', 2), ('burst_minutes', 0)):
        if type(settings[key]) is not int or settings[key] < minimum:
            raise ValueError(f'{key} must be an integer of at least {minimum}')
    threshold = settings['near_threshold']
    if type(threshold) not in (int, float) or not 0 < threshold <= 1:
        raise ValueError('near_threshold must be in (0, 1]')
    return settings


def _deduplicate(articles, settings, counts):
    posts = {}
    for row in articles:
        counts['input_rows'] += 1
        if not isinstance(row, dict):
            counts['invalid_rows'] += 1
            continue
        uid, body = row.get('id'), row.get('text')
        if not isinstance(uid, str) or not uid.strip() or not isinstance(body, str):
            counts['invalid_rows'] += 1
            continue
        normalized = normalize_body(body)
        post = Article(
            _author(row.get('author')),
            _timestamp(row.get('posted_at')),
            len(normalized),
            hashlib.sha256(normalized.encode('utf-8', errors='surrogatepass')).hexdigest(),
            normalized if settings['min_chars'] <= len(normalized) <= settings['max_near_chars'] else '',
        )
        previous = posts.get(uid)
        if previous is not None:
            counts['repeated_captures'] += 1
            if previous.preference() >= post.preference():
                continue
        posts[uid] = post
    counts['distinct_posts'] = len(posts)
    return posts


def _grams(body):
    # Three 21-bit Unicode codepoints fit in one unsigned 64-bit integer.
    points = list(map(ord, body))
    return {(first << 42) | (second << 21) | third
            for first, second, third in zip(points, points[1:], points[2:])}


def _bucket(gram):
    # Bucket collisions affect the shared sort order only. Comparisons and
    # the actual inverted index use the complete character 3-grams.
    return (gram ^ (gram >> 20) ^ (gram >> 43)) & (FREQUENCY_BUCKETS - 1)


def _near_matches(bodies, settings, limits):
    """Yield exact Jaccard matches over distinct normalized body groups."""
    threshold = Fraction(str(settings['near_threshold']))
    numerator, denominator = threshold.numerator, threshold.denominator
    frequency = array('I', [0]) * FREQUENCY_BUCKETS
    documents = []
    for digest, body in bodies.items():
        grams = _grams(body)
        documents.append((len(grams), digest, array('Q', grams)))
        for gram in grams:
            frequency[_bucket(gram)] += 1
    documents.sort()
    sizes = [size for size, _, _ in documents]
    index = {}

    @lru_cache(maxsize=64)
    def gram_set(document):
        return set(documents[document][2])

    for current, (size, digest, grams) in enumerate(documents):
        minimum_size = (numerator * size + denominator - 1) // denominator
        first = bisect_left(sizes, minimum_size, hi=current)
        # Jaccard requires at least ceil(threshold * size) common grams from
        # each set. Their prefixes in one global order must share a gram.
        prefix = sorted(grams, key=lambda gram: (frequency[_bucket(gram)], gram))[:size - minimum_size + 1]
        considered = set()
        for gram in prefix:
            postings = index.get(gram)
            if postings is None:
                if frequency[_bucket(gram)] > 1:
                    index[gram] = array('I', [current])
                continue
            for offset in range(bisect_left(postings, first), len(postings)):
                other = postings[offset]
                if other in considered:
                    continue
                if limits['near_candidates_checked'] >= settings['candidate_cap']:
                    limits['near_truncated'] = True
                    return
                considered.add(other)
                limits['near_candidates_checked'] += 1
                intersection = len(gram_set(current) & gram_set(other))
                if intersection * (numerator + denominator) >= numerator * (size + sizes[other]):
                    yield digest, documents[other][1]
            postings.append(current)


def _mark_windows(rows, minutes, minimum_posts, minimum_authors):
    """Yield IDs belonging to at least one qualifying inclusive time window."""
    rows = sorted(rows)
    window = timedelta(minutes=minutes)
    authors = Counter()
    left = covered = 0
    for right, (posted, _, author) in enumerate(rows):
        authors[author] += 1
        while posted - rows[left][0] > window:
            previous = rows[left][2]
            authors[previous] -= 1
            if not authors[previous]:
                del authors[previous]
            left += 1
        if right - left + 1 >= minimum_posts and len(authors) >= minimum_authors:
            for index in range(max(left, covered), right + 1):
                yield rows[index][1]
            covered = right + 1


def analyze(articles, **config):
    """Analyze mappings with string id/text and optional author/aware ISO time."""
    return _analyze(articles, _settings(config))[0]


def _analyze(articles, settings):
    counts = dict.fromkeys(COUNT_NAMES, 0)
    limits = dict.fromkeys(LIMIT_NAMES, 0)
    limits.update(near_truncated=False, near_candidates_cap=settings['candidate_cap'])
    posts = _deduplicate(articles, settings, counts)
    flags = defaultdict(set)
    groups = defaultdict(list)
    authors = defaultdict(list)
    near_bodies = {}
    for uid, article in posts.items():
        limits['invalid_timestamps'] += article.posted is None
        limits['missing_authors'] += not article.author
        if article.posted is not None and article.author:
            authors[article.author].append((article.posted, uid, article.author))
            limits['rapid_eligible_posts'] += 1
        if article.length < settings['min_chars']:
            counts['short_posts'] += 1
            continue
        groups[article.digest].append(uid)
        if article.posted is not None and article.author:
            limits['shared_burst_eligible_posts'] += 1
        if article.near_body:
            near_bodies[article.digest] = article.near_body
            limits['near_eligible_posts'] += 1
        else:
            limits['near_excluded_long'] += 1

    for ids in groups.values():
        if len(ids) > 1:
            for uid in ids:
                flags[uid].add('exact_duplicate')

    parent = {}

    def component(digest):
        while digest in parent:
            upper = parent[digest]
            if upper in parent:
                parent[digest] = parent[upper]
            digest = upper
        return digest

    near_groups = set()
    for left, right in _near_matches(near_bodies, settings, limits):
        near_groups.update((left, right))
        first, second = component(left), component(right)
        if first != second:
            parent[max(first, second)] = min(first, second)
    for digest in near_groups:
        for uid in groups[digest]:
            flags[uid].add('near_duplicate')

    for rows in authors.values():
        if len(rows) >= settings['rapid_min_posts']:
            for uid in _mark_windows(rows, settings['rapid_minutes'], settings['rapid_min_posts'], 1):
                flags[uid].add('rapid_posts')

    components = defaultdict(list)
    for digest, ids in groups.items():
        if len(ids) > 1 or digest in near_groups:
            root = component(digest)
            for uid in ids:
                article = posts[uid]
                if article.posted is not None and article.author:
                    components[root].append((article.posted, uid, article.author))
    for rows in components.values():
        if len(rows) >= settings['burst_min_posts']:
            for uid in _mark_windows(rows, settings['burst_minutes'], settings['burst_min_posts'], 2):
                flags[uid].add('shared_burst')

    ordered_flags = {uid: sorted(flags[uid], key=FLAG_ORDER.__getitem__) for uid in sorted(flags)}
    counts.update(Counter(flag for flags_for_post in ordered_flags.values() for flag in flags_for_post))
    report = dict(schema_version=SCHEMA_VERSION, counts=counts, flags=ordered_flags,
                  limits=limits, settings=settings)
    return report, sorted(posts)


def _source_rows(files, limits):
    from watch_data import parse_date, read_articles

    for path in files:
        issues = []
        try:
            rows = read_articles(path, issues)
        except (OSError, UnicodeError, RecursionError):
            limits['source_unreadable_files'] += 1
            continue
        if issues:
            limits['source_recovered_files'] += 1
            limits['source_recovered_rows'] += len(rows)
        for item in rows:
            try:
                posted = parse_date(item['d_日期']).isoformat()
                title, body, author = item['c_標題'], item['f_內文'], item.get('b_作者')
                if not isinstance(title, str) or not isinstance(body, str):
                    raise TypeError('Expected article title and body strings')
                digest = hashlib.sha256(str((posted, title, author)).encode()).hexdigest()
                yield dict(id=digest[:24], text=body, posted_at=posted, author=author)
            except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
                limits['source_invalid_rows'] += 1


def _file_digest(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def _source_key(files):
    dependencies = [Path(__file__).with_name(name) for name in
                    ('pattern_watch.py', 'watch_data.py', 'pttcrawler(daytime).py', 'daily_common.py')]
    version = [_file_digest(path) for path in dependencies]
    sources = []
    for path in files:
        try:
            sources.append((path.name, _file_digest(path)))
        except OSError:
            sources.append((path.name, None))
    return hashlib.sha256(json.dumps([version, sources, DEFAULTS]).encode()).hexdigest()


def _load_cache(path, key):
    """Accept only the aggregate report and opaque IDs written by this analyzer."""
    try:
        payload = json.loads(path.read_bytes())
        if not isinstance(payload, dict) or set(payload) != {'key', 'report', 'ids'} or payload['key'] != key:
            return None
        report, ids = payload['report'], payload['ids']
        if (not isinstance(report, dict)
                or set(report) != {'schema_version', 'settings', 'counts', 'flags', 'limits'}
                or type(report['schema_version']) is not int or report['schema_version'] != SCHEMA_VERSION
                or report['settings'] != DEFAULTS):
            return None
        count_fields = ((report['counts'], COUNT_NAMES, ()),
                        (report['limits'], (*LIMIT_NAMES, *SOURCE_LIMIT_NAMES), ('near_truncated',)))
        for fields, names, extras in count_fields:
            if (not isinstance(fields, dict) or set(fields) != set((*names, *extras))
                    or any(type(fields[name]) is not int or fields[name] < 0 for name in names)):
                return None
        if type(report['limits']['near_truncated']) is not bool:
            return None
        if (not isinstance(ids, list) or not all(isinstance(uid, str) and UID.fullmatch(uid) for uid in ids)
                or ids != sorted(set(ids)) or len(ids) != report['counts']['distinct_posts']):
            return None
        if not isinstance(report['flags'], dict) or not report['flags'].keys() <= set(ids):
            return None
        for flags in report['flags'].values():
            if not isinstance(flags, list) or not flags or not all(flag in FLAG_ORDER for flag in flags):
                return None
            if flags != sorted(set(flags), key=FLAG_ORDER.__getitem__):
                return None
        return report, ids
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def enrich(data, root=ROOT):
    """Attach row-indexed candidates to dashboard data before its IDs are removed."""
    root = Path(root)
    files = sorted((root / 'data').glob('????????.json'), reverse=True)
    path = root / 'watch_cache' / 'patterns.json'
    key = _source_key(files)
    cached = _load_cache(path, key)
    if cached is None:
        source_limits = dict.fromkeys(SOURCE_LIMIT_NAMES, 0)
        source_limits['source_files'] = len(files)
        report, ids = _analyze(_source_rows(files, source_limits), dict(DEFAULTS))
        report['limits'].update(source_limits)
        # Never cache a mixed input generation if a source changed during the scan.
        if files == sorted((root / 'data').glob('????????.json'), reverse=True) and key == _source_key(files):
            atomic_write(path, json.dumps(dict(key=key, report=report, ids=ids), separators=(',', ':')))
    else:
        report, ids = cached

    checked_rows, flagged_rows = [], {}
    matched_ids = set(ids)
    limits = dict(report['limits'], unsupported_dashboard_rows=0, unmatched_dashboard_rows=0)
    for index, uid in enumerate(data.get('ids', ())):
        if not isinstance(uid, str):
            limits['unsupported_dashboard_rows'] += 1
        elif uid not in matched_ids:
            limits['unmatched_dashboard_rows'] += 1
        else:
            row = str(index)
            checked_rows.append(row)
            if uid in report['flags']:
                flagged_rows[row] = report['flags'][uid].copy()

    report['limits'] = limits
    data['patterns'] = dict(schema_version=SCHEMA_VERSION, counts=dict(report['counts']),
                            limits=dict(limits), settings=dict(DEFAULTS), rows=flagged_rows,
                            checked_rows=checked_rows)
    return report

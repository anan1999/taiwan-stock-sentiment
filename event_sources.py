"""Local issuer announcements and CNA headlines for personal, non-commercial reading."""
from datetime import datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

import requests

from daily_common import ROOT, TAIPEI, atomic_write

URLS = {
    'TWSE': 'https://openapi.twse.com.tw/v1/opendata/t187ap04_L',
    'TPEx': 'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O',
    'NEWS': 'https://feeds.feedburner.com/rsscna/finance',
}
MOPS = 'https://mops.twse.com.tw/mops/#/web/t05st01'
LIMITS = {'TWSE': 450, 'TPEx': 350, 'NEWS': 200}
CACHE = Path('watch_cache/events.json')
ITEM_FIELDS = ('id', 'source', 'kind', 'title', 'codes', 'published_at', 'fetched_at', 'url')


def now_iso():
    return datetime.now(TAIPEI).isoformat(timespec='seconds')


def fetch(url):
    if url not in URLS.values():
        raise ValueError('Unknown event feed')
    response = requests.get(url, timeout=(5, 15), allow_redirects=False)
    if response.status_code != 200:
        raise requests.HTTPError('Unexpected event feed status')
    return response.content


def safe_url(url, source):
    """Only allow the public MOPS lookup page and direct CNA article paths."""
    if source == 'NEWS' and isinstance(url, str):
        return bool(re.fullmatch(r'https://www\.cna\.com\.tw/news/[a-z]+/[0-9]+\.aspx', url))
    return source in ('TWSE', 'TPEx') and url == MOPS


def _id(*parts):
    return sha256('\n'.join(parts).encode('utf-8')).hexdigest()


def _published(day, clock):
    # TPEx sends 07:00:03 as 70003. Never substitute the date of the underlying fact.
    if not re.fullmatch('[0-9]{7}', day) or not re.fullmatch('[0-9]{1,6}', clock):
        raise ValueError('Bad publication stamp')
    clock = clock.zfill(6)
    return datetime(1911 + int(day[:3]), int(day[3:5]), int(day[5:]),
                    int(clock[:2]), int(clock[2:4]), int(clock[4:]), tzinfo=TAIPEI).isoformat()


def parse_announcements(rows, source, fetched_at):
    if source not in ('TWSE', 'TPEx') or not isinstance(rows, list):
        raise ValueError('Unexpected announcement feed')
    events = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        row = {k.strip(): v for k, v in row.items()}  # TWSE uses "主旨 " with a trailing space.
        code = str(row.get('公司代號') or row.get('SecuritiesCompanyCode', '')).strip()
        title = row.get('主旨')
        if not re.fullmatch('[0-9]{4,6}', code) or not isinstance(title, str) or not title.strip():
            continue
        title = ' '.join(title.split())
        try:
            stamp = _published(str(row['發言日期']).strip(), str(row['發言時間']).strip())
        except (ValueError, KeyError):
            continue
        key = _id('announcement', code, stamp, title)
        events[key] = dict(id=key, source=source, kind='announcement', title=title, codes=[code],
                           published_at=stamp, fetched_at=fetched_at, url=MOPS)
    if rows and not events:
        raise ValueError('No valid announcements')
    return list(events.values())


def parse_news(xml, fetched_at):
    if isinstance(xml, bytes):
        xml = xml.decode('utf-8-sig')
    if re.search(r'<!DOCTYPE|<!ENTITY|\x00', xml, re.I):
        raise ValueError('Invalid RSS declaration')
    feed = ET.fromstring(xml)
    if feed.tag != 'rss' or feed.find('channel') is None:
        raise ValueError('Unexpected RSS format')
    rows = feed.findall('./channel/item')
    events = {}
    for row in rows:
        url = row.findtext('link', '').strip()
        title = row.findtext('title', '').strip()
        if not title or not safe_url(url, 'NEWS'):
            continue
        try:
            stamp = parsedate_to_datetime(row.findtext('pubDate', ''))
            if stamp.tzinfo is None:
                continue
            published_at = stamp.astimezone(TAIPEI).isoformat()
        except (TypeError, ValueError, OverflowError):
            continue
        key = _id('NEWS', row.findtext('guid', '').strip() or url)
        events.setdefault(key, dict(id=key, source='NEWS', kind='news', title=title, codes=[],
                                    published_at=published_at, fetched_at=fetched_at, url=url))
    if rows and not events:
        raise ValueError('No valid headlines')
    return list(events.values())


def _match_news(root, rows):
    # Use the project's matcher only when refreshing, never on cache reads.
    try:
        names = json.loads((Path(root) / 'watch_cache/names.json').read_bytes())
        if not isinstance(names, dict):
            return
        from watch_data import matcher
        find = matcher({k: v for k, v in names.items()
                        if isinstance(v, str) and re.fullmatch('[0-9]{4,6}', k)})
    except (OSError, ValueError, ImportError):
        return
    for row in rows:
        row['codes'] = find(row['title'])


def _valid_item(item):
    if not isinstance(item, dict) or not safe_url(item.get('url'), item.get('source')):
        return False
    try:
        return (item['kind'] == ('news' if item['source'] == 'NEWS' else 'announcement')
                and isinstance(item['id'], str) and isinstance(item['title'], str)
                and isinstance(item['codes'], list)
                and all(isinstance(code, str) and re.fullmatch('[0-9]{4,6}', code)
                        for code in item['codes'])
                and all(datetime.fromisoformat(item[key]).tzinfo is not None
                        for key in ('published_at', 'fetched_at')))
    except (TypeError, ValueError, KeyError):
        return False


def _status(record):
    error = record.get('error')
    if not isinstance(error, str) or not re.fullmatch('[A-Za-z_][A-Za-z_0-9]{0,63}', error):
        error = None
    count = record.get('count')
    updated_at = record.get('updated_at')
    try:
        if datetime.fromisoformat(updated_at).tzinfo is None:
            updated_at = None
    except (TypeError, ValueError):
        updated_at = None
    return dict(status='ok' if record.get('status') == 'ok' else 'error', updated_at=updated_at,
                count=count if isinstance(count, int) and count >= 0 else 0, error=error)


def load_events(root=ROOT):
    try:
        data = json.loads((Path(root) / CACHE).read_bytes())
        if (isinstance(data, dict) and isinstance(data.get('items'), list)
                and isinstance(data.get('sources'), dict)):
            items = [{k: row[k] for k in ITEM_FIELDS} for row in data['items'] if _valid_item(row)]
            sources = {k: _status(v) for k, v in data['sources'].items()
                       if k in URLS and isinstance(v, dict)}
            return {'items': items, 'sources': sources}
    except (OSError, ValueError):
        pass
    return {'items': [], 'sources': {}}


def update(root=ROOT):
    """Refresh independently. Keep first observations and reserve capacity for each feed."""
    data = load_events(root)
    items = {item['id']: item for item in data['items']}
    for source, url in URLS.items():
        try:
            body = fetch(url)
            stamp = now_iso()
            if source == 'NEWS':
                rows = parse_news(body, stamp)
                _match_news(root, rows)
            else:
                rows = parse_announcements(json.loads(body), source, stamp)
        except (requests.RequestException, OSError, ValueError, ET.ParseError, RuntimeError) as exc:
            last = data['sources'].get(source, {})
            status = dict(status='error', updated_at=last.get('updated_at'),
                          count=last.get('count', 0), error=type(exc).__name__)
        else:
            for row in rows:
                items.setdefault(row['id'], row)
            status = dict(status='ok', updated_at=stamp, count=len(rows), error=None)
        data['sources'][source] = status

    latest = sorted(items.values(), key=lambda item: item['published_at'], reverse=True)
    remaining = LIMITS.copy()
    data['items'] = []
    for item in latest:
        if remaining[item['source']]:
            data['items'].append(item)
            remaining[item['source']] -= 1
    atomic_write(Path(root) / CACHE, json.dumps(data, ensure_ascii=False, indent=2))
    return data


if __name__ == '__main__':
    print(json.dumps(update()['sources'], ensure_ascii=False, indent=2))

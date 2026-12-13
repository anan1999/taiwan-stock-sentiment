"""Bounded public-author Bluesky sampling; no search endpoint or model calls."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import time

from daily_common import ROOT, TAIPEI
import social_store

BASE = 'https://public.api.bsky.app/xrpc/'
FEED = 'app.bsky.feed.getAuthorFeed'
THREAD = 'app.bsky.feed.getPostThread'
DEFAULT = {'actors': ['bloomberg.com', 'reuters.com'],
           'terms': ['台股', '台積', '台灣', '臺灣', 'tsmc', 'taiwan', 'semiconductor', 'chipmaker', 'nvidia', 'etf'],
           'max_posts_per_actor': 100, 'max_threads': 5, 'lookback_days': 7}
URI = re.compile(r'at://(did:plc:[a-z0-9]{24})/app\.bsky\.feed\.post/([A-Za-z0-9]{1,64})')
ACTOR = re.compile(r'(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}|did:plc:[a-z0-9]{24}')


def _clock(now):
    value = datetime.now(TAIPEI) if now is None else now
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('Aware clock required')
    return value.astimezone(TAIPEI)


def _stamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('Invalid post date')
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.utcoffset() is None:
        raise ValueError('Naive post date')
    return result


def _integer(value):
    if type(value) is not int or not 0 <= value <= 10**12:
        raise ValueError('Invalid post count')
    return value


def _config(root):
    path = Path(root) / 'watch_cache/social/bluesky_config.json'
    config = {**DEFAULT, 'actors': list(DEFAULT['actors']), 'terms': list(DEFAULT['terms'])}
    if path.is_symlink() or not path.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('Unsafe config path')
    if path.exists():
        from total_return import _json
        with path.open('rb') as stream:
            raw = stream.read(16_385)
        if len(raw) > 16_384:
            raise ValueError('Oversized config')
        supplied = _json(raw)
        if not isinstance(supplied, dict) or not supplied.keys() <= DEFAULT.keys():
            raise ValueError('Invalid config')
        config.update(supplied)
    if (not isinstance(config['actors'], list) or not 1 <= len(config['actors']) <= 10
            or any(not isinstance(v, str) or not ACTOR.fullmatch(v) for v in config['actors'])
            or len(set(config['actors'])) != len(config['actors'])
            or not isinstance(config['terms'], list) or not 1 <= len(config['terms']) <= 30
            or any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 100 for v in config['terms'])):
        raise ValueError('Invalid actors or terms')
    for key, maximum in [('max_posts_per_actor', 100), ('max_threads', 20), ('lookback_days', 30)]:
        if type(config[key]) is not int or not 1 <= config[key] <= maximum:
            raise ValueError('Invalid bound')
    return config


def _get(endpoint, params):
    import requests
    if endpoint not in (FEED, THREAD):
        raise ValueError('Unexpected endpoint')
    with requests.get(BASE + endpoint, params=params, timeout=(5, 15), allow_redirects=False,
                      stream=True, headers={'User-Agent': 'TaiwanStockSentimentResearch/1.0'}) as response:
        if response.status_code != 200:
            raise RuntimeError('SourceUnavailable')
        content_type = response.headers.get('Content-Type', '').split(';', 1)[0].strip()
        if content_type != 'application/json':
            raise ValueError('Unexpected content type')
        chunks, size = [], 0
        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)
            if size > 4 * 1024 * 1024:
                raise ValueError('Oversized response')
            chunks.append(chunk)
    from total_return import _json
    return _json(b''.join(chunks))


def _post(raw, current, *, parent_id=None):
    if not isinstance(raw, dict) or not isinstance(raw.get('record'), dict):
        raise ValueError('Invalid post')
    uri = raw.get('uri')
    match = URI.fullmatch(uri) if isinstance(uri, str) else None
    record = raw['record']
    if not match or record.get('$type') != 'app.bsky.feed.post':
        raise ValueError('Unsupported record')
    author = raw.get('author')
    if not isinstance(author, dict) or author.get('did') != match[1]:
        raise ValueError('Post author identity mismatch')
    text = record.get('text')
    published = _stamp(record.get('createdAt'))
    indexed = _stamp(raw.get('indexedAt'))
    if published > current or indexed > current or not isinstance(text, str) or len(text) > 50_000:
        raise ValueError('Invalid post time or text')
    reply = record.get('reply')
    if reply is not None:
        if not isinstance(reply, dict) or not isinstance(reply.get('parent'), dict) or not URI.fullmatch(str(reply['parent'].get('uri', ''))):
            raise ValueError('Invalid reply reference')
        actual = reply['parent']['uri']
        if parent_id is not None and actual != parent_id:
            raise ValueError('Reply parent mismatch')
        parent_id = actual
    elif parent_id is not None:
        raise ValueError('Missing reply parent')
    return {'id': uri, 'source': 'bluesky',
            'url': 'https://bsky.app/profile/' + match[1] + '/post/' + match[2],
            'published_at': published.isoformat(), 'text': text,
            'kind': 'comment' if parent_id else 'post', 'parent_id': parent_id,
            'metrics': {'likes': _integer(raw.get('likeCount')), 'replies': _integer(raw.get('replyCount')),
                        'reposts': _integer(raw.get('repostCount'))}}


def update(root=ROOT, now=None, get=None, max_requests=8, sleep=None):
    root = Path(root)
    current = _clock(now)
    if type(max_requests) is not int or not 0 <= max_requests <= 30:
        raise ValueError('Invalid request budget')
    try:
        cached = social_store.load(root, 'bluesky')
        last_thread = cached['report'].get('last_thread_id')
        if last_thread is not None and (not isinstance(last_thread, str) or not URI.fullmatch(last_thread)):
            raise ValueError('Invalid thread continuation')
        config = _config(root)
    except (OSError, ValueError, TypeError):
        return {'status': 'error', 'error': 'InvalidCache', 'counts': {'errors': 1}}
    get = _get if get is None else get
    sleep = time.sleep if sleep is None else sleep
    requests_used = 0
    failures = 0
    scanned = 0
    truncated_feeds = 0
    roots = {}
    replies = {}
    unavailable = 0
    matched_feed_missing = 0
    cutoff = current - timedelta(days=config['lookback_days'])

    def fetch(endpoint, params):
        nonlocal requests_used
        if requests_used >= max_requests:
            raise RuntimeError('BudgetExhausted')
        if requests_used:
            sleep(1.1)
        requests_used += 1
        payload = get(endpoint, params)
        if not isinstance(payload, dict):
            raise ValueError('Invalid response')
        return payload

    for actor in config['actors']:
        if requests_used >= max_requests:
            failures += 1
            continue
        try:
            payload = fetch(FEED, {'actor': actor, 'limit': config['max_posts_per_actor'], 'filter': 'posts_no_replies'})
            feed = payload.get('feed')
            if not isinstance(feed, list) or not feed or len(feed) > config['max_posts_per_actor']:
                raise ValueError('Invalid feed')
            fresh = {}
            dates = []
            for entry in feed:
                if not isinstance(entry, dict) or 'post' not in entry:
                    raise ValueError('Invalid feed item')
                post = _post(entry['post'], current)
                scanned += 1
                # Publisher originals only; reposted unrelated authors are excluded.
                if entry.get('reason') is not None or post['parent_id'] is not None:
                    continue
                author = entry['post'].get('author')
                field = 'did' if actor.startswith('did:') else 'handle'
                if not isinstance(author, dict) or not isinstance(author.get(field), str) or author[field].casefold() != actor.casefold():
                    raise ValueError('Feed author mismatch')
                dates.append(_stamp(post['published_at']))
                if dates[-1] >= cutoff and any(term.casefold() in post['text'].casefold() for term in config['terms']):
                    if post['id'] in fresh and fresh[post['id']] != post:
                        raise ValueError('Conflicting post')
                    fresh[post['id']] = post
            cursor = payload.get('cursor')
            if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 2048):
                raise ValueError('Invalid cursor')
            if cursor and (not dates or min(dates) > cutoff):
                truncated_feeds += 1
            if any(key in roots and roots[key] != value for key, value in fresh.items()):
                raise ValueError('Conflicting feed identities')
            roots.update(fresh)
        except Exception:
            failures += 1

    chosen = sorted((p for p in roots.values() if p['metrics']['replies']),
                    key=lambda p: (-p['metrics']['replies'], p['id']))
    if last_thread is not None:
        ids = [p['id'] for p in chosen]
        if last_thread in ids:
            offset = ids.index(last_thread) + 1
            chosen = chosen[offset:] + chosen[:offset]
    planned = chosen[:config['max_threads']]
    last_observed_thread = last_thread
    matched_feed_missing = len(chosen) - len(planned)
    for post in planned:
        if requests_used >= max_requests:
            matched_feed_missing += 1
            continue
        last_observed_thread = post['id']
        try:
            payload = fetch(THREAD, {'uri': post['id'], 'depth': 1, 'parentHeight': 0})
            thread = payload.get('thread')
            if not isinstance(thread, dict) or thread.get('$type') != 'app.bsky.feed.defs#threadViewPost':
                raise ValueError('Unavailable thread')
            latest = _post(thread.get('post'), current)
            if any(latest[field] != post[field] for field in ('id', 'kind', 'parent_id', 'published_at', 'text')):
                raise ValueError('Thread mismatch')
            children = thread.get('replies', [])
            if not isinstance(children, list):
                raise ValueError('Invalid replies')
            fresh = {}
            for child in children:
                if not isinstance(child, dict) or child.get('$type') != 'app.bsky.feed.defs#threadViewPost':
                    unavailable += 1
                    continue
                item = _post(child.get('post'), current, parent_id=post['id'])
                if _stamp(item['published_at']) < _stamp(post['published_at']):
                    raise ValueError('Reply precedes parent')
                if _stamp(item['published_at']) < cutoff:
                    continue
                if item['id'] in fresh and fresh[item['id']] != item:
                    raise ValueError('Conflicting reply')
                fresh[item['id']] = item
                unavailable += int(item['metrics']['replies'] > 0)
            # API count includes nested/deleted/unreturned replies; depth-1 is not exhaustive.
            unavailable += int(latest['metrics']['replies'] > len(fresh))
            if any(key in replies and replies[key] != value for key, value in fresh.items()):
                raise ValueError('Conflicting thread identities')
            if any(key in roots for key in fresh):
                raise ValueError('Post and reply identity collision')
            roots[post['id']] = latest
            replies.update(fresh)
        except Exception:
            failures += 1
            matched_feed_missing += 1
    items = [*roots.values(), *replies.values()]
    observed = _clock(None) if now is None else current
    if observed < current:
        return {'status': 'error', 'error': 'SourceUnavailable', 'counts': {'errors': 1, 'requests': requests_used}}
    missing = failures + matched_feed_missing + unavailable + truncated_feeds + int(not roots)
    report = {'errors': failures, 'complete': not bool(missing), 'fetched_at': observed.isoformat(), 'started_at': current.isoformat(), 'scope': 'selected_public_authors_keyword_sample_depth1',
              'actors': config['actors'], 'terms': config['terms'], 'lookback_days': config['lookback_days'],
              'scanned': scanned, 'matched': len(roots), 'requests': requests_used,
              'unavailable_threads': unavailable, 'missing_threads': matched_feed_missing,
              'truncated_feeds': truncated_feeds, 'last_thread_id': last_observed_thread}
    try:
        result = social_store.merge(root, 'bluesky', items, now=observed, report=report)
    except RuntimeError:
        return {'status': 'error', 'error': 'Busy', 'counts': {'errors': 1, 'requests': requests_used}}
    except (OSError, ValueError, TypeError):
        return {'status': 'error', 'error': 'InvalidCache', 'counts': {'errors': 1, 'requests': requests_used}}
    return {'status': 'partial' if missing else 'ok', 'error': 'IncompleteCoverage' if missing else None,
            'counts': {'records': result['records'], 'requested': len(items), 'missing': missing,
                       'errors': failures, 'requests': requests_used}}

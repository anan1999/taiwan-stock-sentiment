"""Bounded, model-free discovery and collection of public YouTube data."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time

import requests

from daily_common import ROOT
import social_store


API = 'https://youtube.googleapis.com/youtube/v3'
ENDPOINTS = {'search', 'videos', 'commentThreads'}
DEFAULT_QUERIES = ('台股', '台積電', 'ETF')
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')
COMMENT_ID = re.compile(r'[A-Za-z0-9_.-]{1,128}')
CURSOR = re.compile(r'[A-Za-z0-9_+/=-]{1,512}')
QUERY = re.compile(r'[\w -]{1,40}')
MAX_RESPONSE = 2 * 1024 * 1024
THREAD_PAGE_SIZE = 20
SEARCH_FIELDS = 'items(id(videoId))'
VIDEO_FIELDS = 'items(id,snippet(title,publishedAt),statistics(viewCount,likeCount,commentCount),status(privacyStatus))'
COMMENT_FIELDS = 'id,snippet(videoId,parentId,publishedAt,textDisplay,likeCount)'
THREAD_FIELDS = (
    'nextPageToken,items(snippet(videoId,totalReplyCount,topLevelComment('
    + COMMENT_FIELDS + ')),replies(comments(' + COMMENT_FIELDS + ')))'
)


class BudgetExhausted(Exception):
    pass


class ConflictingRecord(ValueError):
    pass


class ApiFailure(Exception):
    """A fixed internal reason. Never carries an HTTP body or a URL."""

    def __init__(self, reason='unavailable'):
        self.reason = reason
        super().__init__(reason)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def _config(root):
    path = root / 'watch_cache' / 'social' / 'youtube_config.json'
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError('Unsafe config path')
    try:
        with path.open('rb') as file:
            raw = file.read(4097)
    except FileNotFoundError:
        return list(DEFAULT_QUERIES), 7, 10, 5
    if len(raw) > 4096:
        raise ValueError('Config size')
    data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_pairs)
    if not isinstance(data, dict) or set(data) - {'queries', 'lookback_days', 'results_per_query', 'max_videos'}:
        raise ValueError('Config fields')
    queries = data.get('queries', list(DEFAULT_QUERIES))
    if (not isinstance(queries, list) or not 1 <= len(queries) <= 3
            or any(not isinstance(q, str) or q != q.strip() or not QUERY.fullmatch(q) for q in queries)
            or len(set(queries)) != len(queries)):
        raise ValueError('Config queries')
    limits = (data.get('lookback_days', 7), data.get('results_per_query', 10), data.get('max_videos', 5))
    if any(type(v) is not int or not 1 <= v <= bound for v, bound in zip(limits, (30, 10, 5))):
        raise ValueError('Config limits')
    return queries, *limits


def _transport(session, key):
    def get(endpoint, params):
        if endpoint not in ENDPOINTS:
            raise ApiFailure('invalid')
        try:
            with session.get(
                f'{API}/{endpoint}', params=params, headers={'X-Goog-Api-Key': key},
                timeout=(5, 10), allow_redirects=False, verify=True, stream=True,
            ) as response:
                status = response.status_code
                if status == 429 or 500 <= status <= 599:
                    raise ApiFailure('transient')
                if status not in (200, 400, 403, 404):
                    raise ApiFailure()
                limit = MAX_RESPONSE if status == 200 else 64 * 1024
                payload = bytearray()
                for chunk in response.iter_content(chunk_size=32768):
                    payload.extend(chunk)
                    if len(payload) > limit:
                        raise ApiFailure('invalid')
                body = json.loads(payload, object_pairs_hook=_unique_pairs)
                if status != 200 and (not isinstance(body, dict) or 'error' not in body):
                    raise ApiFailure()
                return body
        except requests.exceptions.SSLError:
            raise ApiFailure() from None
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            raise ApiFailure('transient') from None
        except requests.RequestException:
            raise ApiFailure() from None
        except (UnicodeError, ValueError, RecursionError):
            raise ApiFailure('invalid') from None

    return get


def _check(body):
    if not isinstance(body, dict):
        raise ApiFailure('invalid')
    if 'error' not in body:
        return body
    err = body['error']
    errors = err.get('errors') if isinstance(err, dict) else None
    reasons = [e.get('reason') for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []
    for reason in ('commentsDisabled', 'invalidPageToken'):
        if reason in reasons:
            raise ApiFailure(reason)
    if isinstance(err, dict):
        status = err.get('code')
        if type(status) is int and (status == 429 or 500 <= status <= 599):
            raise ApiFailure('transient')
    raise ApiFailure()


class RequestBudget:
    def __init__(self, limit, get, throttle):
        self.limit = limit
        self.get = get
        self.throttle = throttle
        self.used = 0
        self.last_start = None

    @property
    def remaining(self):
        return self.limit - self.used

    def request(self, endpoint, params):
        for attempt in range(2):
            if not self.remaining:
                raise BudgetExhausted()
            if self.throttle and self.last_start is not None:
                time.sleep(max(0, 1.1 - (time.monotonic() - self.last_start)))
            self.last_start = time.monotonic()
            self.used += 1
            try:
                return _check(self.get(endpoint, params))
            except ApiFailure as exc:
                if exc.reason != 'transient' or attempt or not self.remaining:
                    raise
            except (OSError, ValueError):
                raise ApiFailure() from None


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Timestamp type')
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError('Timezone required')
    return stamp.astimezone(timezone.utc)


def _iso(value):
    return value.isoformat().replace('+00:00', 'Z')


def _items(body, limit):
    rows = body.get('items')
    if not isinstance(rows, list) or len(rows) > limit:
        raise ApiFailure('invalid')
    return rows


def _valid_id(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 10000:
        raise ValueError('Text')
    return value.strip()


def _counter(value, maximum=10**12):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,16}', value):
        value = int(value)
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError('Counter')
    return value


def _record(item_id, video_id, published_at, text, kind, parent_id, metrics):
    url = f'https://www.youtube.com/watch?v={video_id}'
    if kind == 'comment':
        url += f'&lc={item_id}'
    return dict(id=item_id, source='youtube', url=url, published_at=_iso(published_at),
                text=text, kind=kind, parent_id=parent_id, metrics=metrics)


def _put_record(records, record):
    item_id = record['id']
    if item_id in records and records[item_id] != record:
        raise ConflictingRecord('Conflicting normalized record')
    records[item_id] = record


def _videos(rows, candidates, start, now):
    videos = {}
    invalid = 0
    for row in rows:
        try:
            video_id = row['id']
            if not _valid_id(video_id, VIDEO_ID) or video_id not in candidates:
                raise ValueError('Video ID')
            if row['status']['privacyStatus'] != 'public':
                continue
            snippet = row['snippet']
            stamp = _timestamp(snippet['publishedAt'])
            if not start <= stamp <= now:
                raise ValueError('Outside discovery window')
            stat = row['statistics']
            metrics = {'views': _counter(stat['viewCount'])}
            for google, local in (('likeCount', 'likes'), ('commentCount', 'comments')):
                if google in stat:
                    metrics[local] = _counter(stat[google])
            _put_record(videos, _record(video_id, video_id, stamp, _text(snippet['title']),
                                        'video', None, metrics))
        except ConflictingRecord:
            raise
        except (KeyError, TypeError, ValueError):
            invalid += 1
    return sorted(videos.values(), key=lambda row: (-row['metrics']['views'], row['id'])), invalid


def _comment(row, video_id, parent_id, earliest, now, replies=None):
    item_id = row['id']
    snippet = row['snippet']
    if not _valid_id(item_id, COMMENT_ID) or snippet['videoId'] != video_id:
        raise ValueError('Comment ID or video')
    if snippet.get('parentId') != (None if replies is not None else parent_id):
        raise ValueError('Comment parent')
    stamp = _timestamp(snippet['publishedAt'])
    if not earliest <= stamp <= now:
        raise ValueError('Outside comment window')
    metrics = {}
    if 'likeCount' in snippet:
        metrics['likes'] = _counter(snippet['likeCount'])
    if replies is not None:
        metrics['replies'] = replies
    return _record(item_id, video_id, stamp, _text(snippet['textDisplay']), 'comment', parent_id, metrics)


def _thread_page(budget, video, now, cursor):
    video_id = video['id']
    params = dict(part='snippet,replies', videoId=video_id, moderationStatus='published',
                  textFormat='plainText', order='time', maxResults=THREAD_PAGE_SIZE, fields=THREAD_FIELDS)
    if cursor is not None:
        params['pageToken'] = cursor
    body = budget.request('commentThreads', params)
    following = body.get('nextPageToken')
    if following is not None and not _valid_id(following, CURSOR):
        raise ApiFailure('invalid')
    if cursor is not None and following == cursor:
        raise ApiFailure('invalidPageToken')
    docs = {}
    missing = 0
    head_ids = []
    try:
        video_date = _timestamp(video['published_at'])
        for row in _items(body, THREAD_PAGE_SIZE):
            snippet = row['snippet']
            if snippet['videoId'] != video_id:
                raise ValueError('Thread video')
            reply_count = _counter(snippet['totalReplyCount'])
            top = _comment(snippet['topLevelComment'], video_id, video_id, video_date, now, reply_count)
            if top['id'] == video_id:
                raise ConflictingRecord('Comment ID matches its video')
            embedded = row.get('replies', {}).get('comments', [])
            if not isinstance(embedded, list) or len(embedded) > 100 or len(embedded) > reply_count:
                raise ValueError('Embedded replies')
            top_date = _timestamp(top['published_at'])
            replies = {}
            for reply in embedded:
                _put_record(replies, _comment(reply, video_id, top['id'], top_date, now))
            if top['id'] not in docs:
                head_ids.append(top['id'])
                missing += reply_count - len(replies)
            _put_record(docs, top)
            for reply in replies.values():
                _put_record(docs, reply)
    except ConflictingRecord:
        raise
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ApiFailure('invalid') from None
    return docs, following, missing, head_ids


def _saved_states(report):
    if not report:
        return {}
    queried_at = _timestamp(report['queried_at'])
    if 'observed_at' in report and _timestamp(report['observed_at']) < queried_at:
        raise ValueError('Invalid YouTube observation time')
    rows = report.get('videos')
    if not isinstance(rows, list) or len(rows) > 5:
        raise ValueError('Invalid YouTube report')
    states = {}
    for row in rows:
        video_id = row.get('id') if isinstance(row, dict) else None
        if not _valid_id(video_id, VIDEO_ID) or video_id in states:
            raise ValueError('Invalid YouTube report ID')
        for field in ('cursor', 'head_cursor'):
            if row.get(field) is not None and not _valid_id(row[field], CURSOR):
                raise ValueError('Invalid YouTube cursor')
        head_ids = row.get('head_ids')
        if head_ids is not None and (
            not isinstance(head_ids, list) or len(head_ids) > THREAD_PAGE_SIZE
            or any(not _valid_id(item_id, COMMENT_ID) for item_id in head_ids)
            or len(set(head_ids)) != len(head_ids)
        ):
            raise ValueError('Invalid YouTube head IDs')
        if type(row.get('pagination_gap', False)) is not bool:
            raise ValueError('Invalid YouTube pagination coverage')
        missing = row['missing_embedded_replies']
        if type(missing) is not int or not 0 <= missing <= THREAD_PAGE_SIZE * 10**12:
            raise ValueError('Invalid YouTube reply coverage')
        states[video_id] = row
    for field in ('newest_after', 'continuation_after'):
        if report.get(field) is not None and report[field] not in states:
            raise ValueError('Invalid YouTube resume position')
    return states


def _discovery(budget, queries, results_limit, start, now):
    candidates = set()
    attempted = 0
    errors = 0
    for query in queries:
        if not budget.remaining or (candidates and budget.remaining == 1):
            break
        attempted += 1
        try:
            rows = _items(budget.request('search', dict(
                part='snippet', type='video', order='viewCount', regionCode='TW', relevanceLanguage='zh-Hant',
                q=query, publishedAfter=_iso(start), publishedBefore=_iso(now), maxResults=results_limit,
                fields=SEARCH_FIELDS,
            )), results_limit)
        except ApiFailure:
            errors += 1
            continue
        for row in rows:
            entry = row.get('id') if isinstance(row, dict) else None
            video_id = entry.get('videoId') if isinstance(entry, dict) else None
            if _valid_id(video_id, VIDEO_ID):
                candidates.add(video_id)
            else:
                errors += 1
    return candidates, attempted, errors


def _rotate(videos, after):
    ids = [video['id'] for video in videos]
    if after not in ids:
        return videos
    offset = ids.index(after) + 1
    return videos[offset:] + videos[:offset]


def _comments(budget, videos, now, previous_report, records):
    previous = _saved_states(previous_report)
    reports = {}
    for video in videos:
        video_id = video['id']
        prior = previous.get(video_id, {})
        reports[video_id] = dict(id=video_id, views=video['metrics']['views'], state='budget',
                                 cursor=prior.get('cursor'), head_cursor=prior.get('head_cursor'),
                                 head_ids=prior.get('head_ids'), pagination_gap=prior.get('pagination_gap', False),
                                 missing_embedded_replies=prior.get('missing_embedded_replies', 0), pages=0)
    active = {}
    newest_after = None
    for video in _rotate(videos, previous_report.get('newest_after')):
        if not budget.remaining:
            break
        video_id = video['id']
        newest_after = video_id
        report = reports[video_id]
        prior_cursor = report['cursor']
        prior_missing = report['missing_embedded_replies']
        try:
            docs, head_cursor, missing, head_ids = _thread_page(budget, video, now, None)
        except ApiFailure as exc:
            report['state'] = 'disabled' if exc.reason == 'commentsDisabled' else 'unavailable'
            continue
        for doc in docs.values():
            _put_record(records, doc)
        report['pages'] = 1
        report['state'] = 'observed_empty' if not docs and head_cursor is None else 'complete'
        report['cursor'] = (prior_cursor or head_cursor) if head_cursor is not None else None
        report['pagination_gap'] = bool(
            prior_cursor and head_cursor and (
                report['pagination_gap'] or prior_cursor != head_cursor
                or report['head_cursor'] != head_cursor or report['head_ids'] != head_ids
            )
        )
        report['head_cursor'] = head_cursor
        report['head_ids'] = head_ids
        report['missing_embedded_replies'] = max(prior_missing if prior_cursor and head_cursor else 0, missing)
        if report['cursor'] is not None:
            report['state'] = 'budget'
            active[video_id] = (video, head_cursor, set())
    if all(row['state'] != 'budget' or row['pages'] for row in reports.values()):
        newest_after = None

    continuation_after = previous_report.get('continuation_after')
    if continuation_after not in reports:
        continuation_after = None
    queue = [active[video['id']] for video in _rotate(videos, continuation_after) if video['id'] in active]
    while budget.remaining and queue:
        video, head_cursor, visited = queue.pop(0)
        continuation_after = video['id']
        report = reports[video['id']]
        cursor = report['cursor']
        visited.add(cursor)
        try:
            docs, following, missing, _ = _thread_page(budget, video, now, cursor)
        except ApiFailure as exc:
            report['state'] = 'disabled' if exc.reason == 'commentsDisabled' else 'unavailable'
            if exc.reason == 'invalidPageToken':
                report['cursor'] = head_cursor
                report['state'] = 'cursor_reset'
            continue
        for doc in docs.values():
            _put_record(records, doc)
        report['pages'] += 1
        report['missing_embedded_replies'] = max(report['missing_embedded_replies'], missing)
        if following in visited:
            report['cursor'] = head_cursor
            report['state'] = 'cursor_reset'
        else:
            report['cursor'] = following
            report['state'] = 'complete' if following is None else 'budget'
            if following is not None:
                queue.append((video, head_cursor, visited))

    for report in reports.values():
        if report['state'] == 'complete':
            if report['pagination_gap']:
                report['state'] = 'pagination_gap'
            elif report['missing_embedded_replies']:
                report['state'] = 'missing_replies'
    return list(reports.values()), newest_after, continuation_after


def _receipt(status, error=None, **counts):
    return {'status': status, 'error': error, 'counts': counts}


def _collect(root, now, config, cached, budget, *, live_clock):
    queries, days, results_limit, max_videos = config
    start = now - timedelta(days=days)
    candidates, attempted, errors = _discovery(budget, queries, results_limit, start, now)
    if not candidates or not budget.remaining:
        source_unavailable = not candidates and bool(errors)
        return _receipt('error' if source_unavailable else 'partial',
                        'SourceUnavailable' if source_unavailable else 'IncompleteCoverage',
                        records=len(cached['items']), requests=budget.used, errors=errors)
    try:
        rows = _items(budget.request('videos', dict(
            part='snippet,statistics,status', id=','.join(sorted(candidates)), fields=VIDEO_FIELDS,
        )), len(candidates))
    except ApiFailure:
        return _receipt('error', 'SourceUnavailable', records=len(cached['items']),
                        requests=budget.used, errors=errors + 1)
    ranked, invalid = _videos(rows, candidates, start, now)
    videos = ranked[:max_videos]
    if not videos:
        return _receipt('partial', 'IncompleteCoverage', records=len(cached['items']),
                        requests=budget.used, errors=errors + invalid)

    records = {video['id']: video for video in videos}
    reports, newest_after, continuation_after = _comments(budget, videos, now, cached['report'], records)
    missing = sum(row['state'] not in {'complete', 'observed_empty'} for row in reports)
    errors += invalid + sum(row['state'] in {'disabled', 'unavailable', 'cursor_reset'} for row in reports)
    complete = not missing and not errors and attempted == len(queries) and len(ranked) == len(candidates)
    observed_at = datetime.now(timezone.utc) if live_clock else now
    report = dict(cohort='tw_keyword_search', queried_at=_iso(now), observed_at=_iso(observed_at),
                  window_start=_iso(start),
                  queries=queries, queries_attempted=attempted, request_budget=budget.limit,
                  requests=budget.used, candidates=len(candidates), verified=len(ranked),
                  max_videos=max_videos, results_per_query=results_limit, complete=complete, videos=reports,
                  newest_after=newest_after, continuation_after=continuation_after)
    for old in cached['items']:
        new = records.get(old['id'])
        if new is not None and any(new[field] != old[field] for field in ('kind', 'parent_id', 'url')):
            raise ConflictingRecord('Stored record identity changed')
    result = social_store.merge(root, 'youtube', list(records.values()), now=observed_at, report=report)
    return _receipt('ok' if complete else 'partial', None if complete else 'IncompleteCoverage',
                    records=result['records'], requested=len(videos), missing=missing,
                    requests=budget.used, errors=errors)


def update(root=ROOT, now=None, get=None, max_requests=12):
    """Collect a bounded ranking cohort. Injection point: get(endpoint, params) -> dict."""
    if type(max_requests) is not int or not 0 <= max_requests <= 50:
        return _receipt('error', 'AdapterError', requests=0)
    root = Path(root).resolve()
    live_clock = now is None
    now = datetime.now(timezone.utc) if live_clock else now
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return _receipt('error', 'AdapterError', requests=0)
    now = now.astimezone(timezone.utc)
    try:
        cached = social_store.load(root, 'youtube')
        _saved_states(cached['report'])
        social_store.expire(root, 'youtube', now=now)
        cached = social_store.load(root, 'youtube')
        config = _config(root)
    except RuntimeError as exc:
        return _receipt('error', 'Busy' if str(exc) == 'Busy' else 'AdapterError', requests=0)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return _receipt('error', 'InvalidCache', requests=0)
    key = os.environ.get('YOUTUBE_API_KEY', '').strip()
    if not key:
        return _receipt('error', 'MissingPrerequisite', requests=0)
    if any(key in query for query in config[0]):
        return _receipt('error', 'InvalidCache', requests=0)
    budget = None
    try:
        if get is not None:
            budget = RequestBudget(max_requests, get, throttle=False)
            return _collect(root, now, config, cached, budget, live_clock=live_clock)
        with requests.Session() as session:
            session.trust_env = False
            budget = RequestBudget(max_requests, _transport(session, key), throttle=True)
            return _collect(root, now, config, cached, budget, live_clock=live_clock)
    except RuntimeError as exc:
        return _receipt('error', 'Busy' if str(exc) == 'Busy' else 'AdapterError',
                        requests=0 if budget is None else budget.used)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return _receipt('error', 'AdapterError', requests=0 if budget is None else budget.used)

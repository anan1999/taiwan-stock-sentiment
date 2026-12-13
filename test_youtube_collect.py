import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests

import social_store
import youtube_collect as collector


NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
VIDEO_DATE = '2026-11-29T05:00:00Z'
COMMENT_DATE = '2026-11-30T05:05:00Z'
LOW = 'videoLow123'
HIGH = 'videoTop456'
SYNTHETIC_KEY = 'synthetic-test-value-only'


def hit(video_id):
    return {'id': {'videoId': video_id}}


def video(video_id, views, published=VIDEO_DATE, visibility='public'):
    return {
        'id': video_id,
        'snippet': {'title': '台股影片', 'publishedAt': published, 'channelTitle': 'drop-channel-title'},
        'statistics': {'viewCount': views, 'likeCount': '5', 'commentCount': '4'},
        'status': {'privacyStatus': visibility},
    }


def comment(item_id, video_id, parent=None, text='測試留言'):
    snippet = dict(textDisplay=text, videoId=video_id, publishedAt=COMMENT_DATE, likeCount=1,
                   authorDisplayName='drop-author-name', authorChannelId={'value': 'drop-channel-id'})
    if parent is not None:
        snippet['parentId'] = parent
    return dict(id=item_id, snippet=snippet)


def thread(item_id, video_id, expected=0, replies=()):
    return {'snippet': {'videoId': video_id, 'totalReplyCount': expected,
                        'topLevelComment': comment(item_id, video_id)},
            'replies': {'comments': list(replies)}}


class YoutubeCollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'YOUTUBE_API_KEY': SYNTHETIC_KEY})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.path = self.root / 'watch_cache' / 'social' / 'youtube.json'

    def run_update(self, get, max_requests=12, now=NOW):
        return collector.update(self.root, now=now, get=get, max_requests=max_requests)

    def test_rank_numeric_views_and_dedup_discovery(self):
        requested = []

        def get(endpoint, params):
            requested.append((endpoint, params))
            if endpoint == 'search':
                return {'items': [hit(LOW), hit(HIGH)]}
            if endpoint == 'videos':
                return {'items': [video(LOW, '99'), video(HIGH, '1000')]}
            if params['videoId'] == HIGH:
                reply = comment('top.reply', HIGH, 'top')
                return {'items': [thread('top', HIGH, 1, [reply])]}
            return {'items': []}

        receipt = self.run_update(get)
        self.assertEqual(receipt, {
            'status': 'ok', 'error': None, 'counts':
                {'records': 4, 'requested': 2, 'missing': 0, 'requests': 6, 'errors': 0},
        })
        self.assertEqual([params['q'] for _, params in requested[:3]], ['台股', '台積電', 'ETF'])
        self.assertTrue(all(
            params['regionCode'] == 'TW' and params['relevanceLanguage'] == 'zh-Hant'
            and params['order'] == 'viewCount' and params['type'] == 'video'
            and params['part'] == 'snippet' and params['fields'] == 'items(id(videoId))'
            for _, params in requested[:3]
        ))
        self.assertEqual(requested[3][1]['id'].split(','), sorted([HIGH, LOW]))
        self.assertEqual(requested[4][1]['videoId'], HIGH)
        self.assertEqual(requested[4][1]['textFormat'], 'plainText')
        cached = social_store.load(self.root, 'youtube')
        by_id = {row['id']: row for row in cached['items']}
        self.assertEqual(by_id[HIGH]['metrics']['views'], 1000)
        self.assertEqual(by_id['top']['parent_id'], HIGH)
        self.assertEqual(by_id['top.reply']['parent_id'], 'top')
        self.assertEqual(cached['report']['videos'][1]['state'], 'observed_empty')
        raw = self.path.read_text(encoding='utf-8')
        for forbidden in (SYNTHETIC_KEY, 'drop-channel-title', 'drop-author-name', 'drop-channel-id'):
            self.assertNotIn(forbidden, raw)

    def test_real_clock_marks_observation_after_requests(self):
        completed = NOW + timedelta(seconds=15)
        stamps = iter([NOW, completed])

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(next(stamps).timestamp(), tz)

        def get(endpoint, params):
            if endpoint == 'search':
                self.assertEqual(params['publishedBefore'], collector._iso(NOW))
                return {'items': [hit(HIGH)]}
            if endpoint == 'videos':
                return {'items': [video(HIGH, 100)]}
            return {'items': [thread('top', HIGH)]}

        with patch.object(collector, 'datetime', Clock):
            self.assertEqual(collector.update(self.root, get=get)['status'], 'ok')
        cached = social_store.load(self.root, 'youtube')
        self.assertEqual(cached['report']['queried_at'], collector._iso(NOW))
        self.assertEqual(cached['report']['observed_at'], collector._iso(completed))
        self.assertTrue(all(datetime.fromisoformat(row['first_seen_at']) == completed for row in cached['items']))

    def test_resume_cursor_refreshes_newest_and_preserves_first_seen(self):
        def first(endpoint, params):
            if endpoint == 'search':
                return {'items': [hit(HIGH)]}
            if endpoint == 'videos':
                return {'items': [video(HIGH, 100)]}
            self.assertNotIn('pageToken', params)
            return {'items': [thread('head', HIGH)], 'nextPageToken': 'older-page'}

        short = self.run_update(first, max_requests=5)
        self.assertEqual((short['status'], short['counts']['requests']), ('partial', 5))
        first_seen = social_store.load(self.root, 'youtube')['items'][1]['first_seen_at']

        def second(endpoint, params):
            if endpoint == 'commentThreads' and params.get('pageToken') == 'older-page':
                return {'items': [thread('older', HIGH)]}
            if endpoint == 'commentThreads':
                return {'items': [thread('head', HIGH), thread('new', HIGH)], 'nextPageToken': 'new-boundary'}
            return first(endpoint, params)

        receipt = self.run_update(second, max_requests=6, now=NOW + timedelta(hours=1))
        self.assertEqual((receipt['status'], receipt['counts']['requests']), ('partial', 6))
        cached = social_store.load(self.root, 'youtube')
        self.assertEqual({row['id'] for row in cached['items']}, {HIGH, 'head', 'new', 'older'})
        self.assertEqual(cached['items'][1]['first_seen_at'], first_seen)
        self.assertNotEqual(cached['items'][1]['last_seen_at'], first_seen)
        self.assertIsNone(cached['report']['videos'][0]['cursor'])
        self.assertEqual(cached['report']['videos'][0]['state'], 'pagination_gap')

    def test_comments_beyond_shifted_head_are_not_counted_as_covered(self):
        older_head = [thread(f'old-{i}', HIGH) for i in range(20)]
        new_head = [thread(f'new-{i}', HIGH) for i in range(20)]
        new_middle = [thread(f'new-{i}', HIGH) for i in range(20, 24)]
        seen_tokens = []
        phase = 1

        def get(endpoint, params):
            if endpoint == 'search':
                return {'items': [hit(HIGH)]}
            if endpoint == 'videos':
                return {'items': [video(HIGH, 100)]}
            cursor = params.get('pageToken')
            seen_tokens.append(cursor)
            if cursor == 'old-successor':
                return {'items': [thread('tail', HIGH)]}
            if cursor == 'new-successor':
                return {'items': new_middle + older_head[:16], 'nextPageToken': 'new-tail'}
            if cursor == 'new-tail':
                return {'items': older_head[16:] + [thread('tail', HIGH)]}
            if phase == 1:
                return {'items': older_head, 'nextPageToken': 'old-successor'}
            return {'items': new_head, 'nextPageToken': 'new-successor'}

        self.assertEqual(self.run_update(get, max_requests=5)['status'], 'partial')
        phase = 2
        self.assertEqual(self.run_update(get, max_requests=6, now=NOW + timedelta(hours=1))['status'], 'partial')
        self.assertEqual(seen_tokens, [None, None, 'old-successor'])
        cached = social_store.load(self.root, 'youtube')
        self.assertTrue(cached['report']['videos'][0]['pagination_gap'])
        self.assertNotIn('new-20', {row['id'] for row in cached['items']})
        self.assertEqual(self.run_update(get, max_requests=7, now=NOW + timedelta(hours=2))['status'], 'ok')
        cached = social_store.load(self.root, 'youtube')
        self.assertFalse(cached['report']['videos'][0]['pagination_gap'])
        self.assertTrue({f'new-{i}' for i in range(24)} <= {row['id'] for row in cached['items']})

    def test_conflicting_incoming_ids_leave_cache_untouched(self):
        mode = 'baseline'

        def get(endpoint, params):
            ids = [HIGH, LOW] if mode in {'baseline', 'two_videos'} else [HIGH]
            if endpoint == 'search':
                return {'items': [hit(item_id) for item_id in ids]}
            if endpoint == 'videos':
                return {'items': [video(item_id, 100) for item_id in ids]}
            video_id = params['videoId']
            if mode == 'own_video':
                return {'items': [thread(HIGH, HIGH)]}
            if mode == 'stored_video':
                return {'items': [thread(LOW, HIGH)]}
            if mode == 'two_videos':
                return {'items': [thread('same', video_id)]}
            if mode == 'changed_content':
                entry = thread('top', HIGH)
                if 'pageToken' in params:
                    entry['snippet']['topLevelComment']['snippet']['textDisplay'] = '衝突內容'
                    return {'items': [entry]}
                return {'items': [entry], 'nextPageToken': 'second-page'}
            return {'items': []}

        self.assertEqual(self.run_update(get)['status'], 'ok')
        before = self.path.read_bytes()
        for mode in ('own_video', 'stored_video', 'two_videos', 'changed_content'):
            with self.subTest(mode=mode):
                receipt = self.run_update(get, now=NOW + timedelta(hours=1))
                self.assertEqual((receipt['status'], receipt['error']), ('error', 'AdapterError'))
                self.assertEqual(self.path.read_bytes(), before)

    def test_reply_published_before_parent_is_invalid(self):
        def get(endpoint, params):
            if endpoint == 'search':
                return {'items': [hit(HIGH)]}
            if endpoint == 'videos':
                return {'items': [video(HIGH, 100)]}
            reply = comment('reply', HIGH, 'top')
            reply['snippet']['publishedAt'] = '2026-11-29T18:00:00Z'
            return {'items': [thread('top', HIGH, 1, [reply])]}

        self.assertEqual(self.run_update(get)['status'], 'partial')
        cached = social_store.load(self.root, 'youtube')
        self.assertEqual([row['id'] for row in cached['items']], [HIGH])

    def test_busy_videos_share_continuation_budget_across_runs(self):
        paged = []

        def get(endpoint, params):
            if endpoint == 'search':
                return {'items': [hit(HIGH), hit(LOW)]}
            if endpoint == 'videos':
                return {'items': [video(HIGH, 2), video(LOW, 1)]}
            video_id = params['videoId']
            if params.get('pageToken'):
                paged.append(video_id)
                return {'items': [], 'nextPageToken': 'even-older'}
            return {'items': [], 'nextPageToken': 'older'}

        self.run_update(get, max_requests=7)
        self.run_update(get, max_requests=7, now=NOW + timedelta(hours=1))
        self.assertEqual(paged, [HIGH, LOW])

    def test_embedded_reply_deficit_and_disabled_comments_are_partial(self):
        mode = 'available'

        def get(endpoint, params):
            if endpoint == 'search':
                return {'items': [hit(HIGH)]}
            if endpoint == 'videos':
                return {'items': [video(HIGH, 100)]}
            if mode == 'disabled':
                return {'error': {'code': 403, 'errors': [{'reason': 'commentsDisabled'}]}}
            return {'items': [thread('top', HIGH, 5, [comment('reply', HIGH, 'top')])]}

        self.assertEqual(self.run_update(get)['status'], 'partial')
        state = social_store.load(self.root, 'youtube')['report']['videos'][0]
        self.assertEqual((state['state'], state['missing_embedded_replies']), ('missing_replies', 4))
        before = social_store.load(self.root, 'youtube')['items'][1:]
        mode = 'disabled'
        receipt = self.run_update(get, now=NOW + timedelta(hours=1))
        self.assertEqual(receipt['error'], 'IncompleteCoverage')
        cache = social_store.load(self.root, 'youtube')
        self.assertEqual(cache['report']['videos'][0]['state'], 'disabled')
        self.assertEqual(cache['items'][1:], before)

    def test_future_wrong_and_private_candidates_never_supply_threads(self):
        newer = 'future12345'
        private = 'hidden12345'

        def get(endpoint, params):
            if endpoint == 'search':
                return {'items': [hit(HIGH), hit(newer), hit(private)]}
            if endpoint == 'videos':
                return {'items': [video(HIGH, 100), video(newer, 9000, '2026-12-03T00:00:00Z'),
                                  video(private, 9000, visibility='private')]}
            self.assertEqual(params['videoId'], HIGH)
            return {'items': []}

        self.assertEqual(self.run_update(get)['status'], 'partial')
        self.assertEqual([row['id'] for row in social_store.load(self.root, 'youtube')['items']], [HIGH])

    def test_no_key_corrupt_cache_empty_or_zero_budget_do_not_report_success(self):
        get = Mock(return_value={'items': []})
        with patch.dict(os.environ, {'YOUTUBE_API_KEY': ''}):
            self.assertEqual(self.run_update(get)['error'], 'MissingPrerequisite')
        self.assertEqual(self.run_update(get, max_requests=0)['counts']['requests'], 0)
        get.assert_not_called()
        self.assertEqual(self.run_update(get)['status'], 'partial')
        self.assertEqual(get.call_count, 3)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(b'{bad json}')
        get.reset_mock()
        self.assertEqual(self.run_update(get)['error'], 'InvalidCache')
        self.assertEqual(self.path.read_bytes(), b'{bad json}')
        get.assert_not_called()

    def test_expiry_runs_without_key(self):
        old = NOW - timedelta(days=30)
        social_store.merge(self.root, 'youtube', [{
            'id': HIGH, 'source': 'youtube', 'url': f'https://www.youtube.com/watch?v={HIGH}',
            'published_at': collector._iso(old), 'text': '舊資料', 'kind': 'video',
            'parent_id': None, 'metrics': {'views': 1},
        }], now=old)
        get = Mock()
        with patch.dict(os.environ, {'YOUTUBE_API_KEY': ''}):
            self.assertEqual(self.run_update(get)['error'], 'MissingPrerequisite')
        self.assertFalse(social_store.load(self.root, 'youtube')['items'])
        get.assert_not_called()

    def test_report_without_retention_timestamp_is_invalid(self):
        social_store.merge(self.root, 'youtube', [], now=NOW, report={'videos': []})
        get = Mock()
        with patch.dict(os.environ, {'YOUTUBE_API_KEY': ''}):
            self.assertEqual(self.run_update(get)['error'], 'InvalidCache')
        get.assert_not_called()

    def test_unsafe_config_does_not_contact_source(self):
        self.path.parent.mkdir(parents=True)
        self.path.with_name('youtube_config.json').write_text(
            json.dumps({'queries': ['ETF'], 'max_videos': True}), encoding='utf-8')
        get = Mock()
        self.assertEqual(self.run_update(get)['error'], 'InvalidCache')
        get.assert_not_called()


class YoutubeTransportTests(unittest.TestCase):
    @staticmethod
    def response(status, payload):
        mock = Mock(status_code=status)
        mock.iter_content.return_value = iter(payload)
        ctx = Mock()
        ctx.__enter__ = Mock(return_value=mock)
        ctx.__exit__ = Mock(return_value=False)
        return ctx

    def test_tls_header_disabled_redirects_and_throttled_retry(self):
        session = Mock()
        session.get.side_effect = [
            requests.Timeout(SYNTHETIC_KEY), self.response(200, [b'{"items":[]}']),
        ]
        budget = collector.RequestBudget(2, collector._transport(session, SYNTHETIC_KEY), throttle=True)
        with patch.object(collector.time, 'monotonic', return_value=10), patch.object(collector.time, 'sleep') as sleep:
            self.assertEqual(budget.request('search', {'q': 'ETF'}), {'items': []})
        self.assertEqual(budget.used, 2)
        sleep.assert_called_once_with(1.1)
        for call in session.get.call_args_list:
            self.assertEqual(call.args, ('https://youtube.googleapis.com/youtube/v3/search',))
            self.assertEqual(call.kwargs['params'], {'q': 'ETF'})
            self.assertEqual(call.kwargs['headers'], {'X-Goog-Api-Key': SYNTHETIC_KEY})
            self.assertIs(call.kwargs['verify'], True)
            self.assertIs(call.kwargs['allow_redirects'], False)
            self.assertIs(call.kwargs['stream'], True)

    def test_oversized_response_and_redirect_are_sanitized(self):
        session = Mock()
        for response in [
            self.response(302, [SYNTHETIC_KEY.encode()]),
            self.response(200, [b'x' * (collector.MAX_RESPONSE + 1)]),
        ]:
            session.get.return_value = response
            with self.assertRaises(collector.ApiFailure) as caught:
                collector._transport(session, SYNTHETIC_KEY)('search', {})
            self.assertNotIn(SYNTHETIC_KEY, str(caught.exception))

    def test_retry_stops_at_budget_and_nontransient_is_not_retried(self):
        for status, cap in [(503, 1), (403, 3)]:
            get = Mock(return_value={'error': {'code': status}})
            budget = collector.RequestBudget(cap, get, throttle=False)
            with self.assertRaises(collector.ApiFailure):
                budget.request('search', {})
            self.assertEqual(budget.used, 1)
            get.assert_called_once()


if __name__ == '__main__':
    unittest.main()

"""Synthetic Bluesky source coverage and privacy tests."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bluesky_collect as b
import social_store

NOW = datetime(2025, 1, 10, 12, tzinfo=timezone.utc)
DID = 'did:plc:' + 'a' * 24


def raw(key='abc', text='台積電 TSMC', replies=0, parent=None):
    value = {'uri': f'at://{DID}/app.bsky.feed.post/{key}',
             'record': {'$type': 'app.bsky.feed.post', 'text': text,
                        'createdAt': (NOW - timedelta(hours=1)).isoformat()},
             'author': {'handle': 'test.example', 'did': DID, 'displayName': 'do not store'},
             'indexedAt': NOW.isoformat(), 'replyCount': replies, 'likeCount': 1, 'repostCount': 0}
    if parent:
        value['record']['reply'] = {'parent': {'uri': parent}}
    return value


class BlueskyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {**b.DEFAULT, 'actors': ['test.example'], 'max_threads': 1}
        self.p = patch.object(b, '_config', return_value=self.config)
        self.p.start()
        self.addCleanup(self.p.stop)

    def run_source(self, get, **kwargs):
        return b.update(self.root, now=kwargs.pop('now', NOW), get=get, sleep=lambda _: None, **kwargs)

    def test_one_post_no_replies_is_complete_and_no_authors_saved(self):
        get = Mock(return_value={'feed': [{'post': raw()}]})
        result = self.run_source(get)
        self.assertEqual(result['status'], 'ok')
        record = social_store.load(self.root, 'bluesky')['items'][0]
        self.assertNotIn('author', record)
        self.assertNotIn('do not store', json.dumps(record))
        self.assertEqual(get.call_args.args[0], b.FEED)

    def test_nonmatching_and_empty_feeds_are_not_success(self):
        for payload in [{'feed': []}, {'feed': [{'post': raw(text='unrelated weather')}]}]:
            result = self.run_source(lambda *a: payload)
            self.assertEqual(result['status'], 'partial')

    def test_feed_access_denied_is_partial_no_alternate_endpoint(self):
        get = Mock(side_effect=RuntimeError('HTTP403 raw sensitive response'))
        result = self.run_source(get)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(get.call_count, 1)
        self.assertNotIn('sensitive', json.dumps(result))

    def test_bad_cache_prevents_network_and_retains_bytes(self):
        p = self.root / 'watch_cache/social/bluesky.json'
        p.parent.mkdir(parents=True)
        p.write_bytes(b'{invalid')
        get = Mock()
        self.assertEqual(self.run_source(get)['error'], 'InvalidCache')
        get.assert_not_called()
        self.assertEqual(p.read_bytes(), b'{invalid')

    def test_public_thread_reply_and_stable_first_seen(self):
        post = raw(replies=1)
        reply = raw('child', 'a reply', parent=post['uri'])
        thread = {'thread': {'$type': 'app.bsky.feed.defs#threadViewPost', 'post': post,
                             'replies': [{'$type': 'app.bsky.feed.defs#threadViewPost', 'post': reply}]}}
        def get(endpoint, params):
            return {'feed': [{'post': post}]} if endpoint == b.FEED else thread
        result = self.run_source(get)
        self.assertEqual(result['status'], 'ok')
        old = social_store.load(self.root, 'bluesky')['items']
        self.assertEqual(len(old), 2)
        self.run_source(get, now=NOW + timedelta(hours=1))
        new = social_store.load(self.root, 'bluesky')['items']
        self.assertEqual(len(new), 2)
        self.assertEqual(old[0]['first_seen_at'], new[0]['first_seen_at'])
        self.assertNotEqual(old[0]['last_seen_at'], new[0]['last_seen_at'])

    def test_nested_or_unreturned_replies_explicitly_partial(self):
        post = raw(replies=3)
        reply = raw('child', 'reply', replies=1, parent=post['uri'])
        get = lambda endpoint, params: {'feed': [{'post': post}]} if endpoint == b.FEED else {'thread': {'$type': 'app.bsky.feed.defs#threadViewPost', 'post': post, 'replies': [{'$type': 'app.bsky.feed.defs#threadViewPost', 'post': reply}]}}
        self.assertEqual(self.run_source(get)['status'], 'partial')

    def test_wrong_root_and_parent_never_saved(self):
        post = raw(replies=1)
        bad = raw('wrong')
        get = lambda endpoint, params: {'feed': [{'post': post}]} if endpoint == b.FEED else {'thread': {'$type': 'app.bsky.feed.defs#threadViewPost', 'post': bad, 'replies': []}}
        self.assertEqual(self.run_source(get)['status'], 'partial')
        self.assertEqual(len(social_store.load(self.root, 'bluesky')['items']), 1)

    def test_future_post_and_bad_counts_rejected(self):
        for key, value in [('likeCount', True), ('replyCount', -1)]:
            post = raw()
            post[key] = value
            self.assertEqual(self.run_source(lambda *a: {'feed': [{'post': post}]})['status'], 'partial')
        post = raw()
        post['record']['createdAt'] = (NOW + timedelta(seconds=1)).isoformat()
        self.assertEqual(self.run_source(lambda *a: {'feed': [{'post': post}]})['status'], 'partial')

    def test_wrong_author_does_not_enter_cohort(self):
        post = raw()
        post['author']['handle'] = 'other.example'
        self.assertEqual(self.run_source(lambda *a: {'feed': [{'post': post}]})['status'], 'partial')

    def test_cursor_and_budget_limits_stay_partial(self):
        get = Mock(return_value={'feed': [{'post': raw(replies=2)}], 'cursor': 'more'})
        result = self.run_source(get, max_requests=1)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['counts']['requests'], 1)
        self.assertEqual(get.call_count, 1)
        report = social_store.load(self.root, 'bluesky')['report']
        self.assertEqual(report['truncated_feeds'], 1)

    def test_zero_budget_makes_no_requests(self):
        get = Mock()
        self.assertEqual(self.run_source(get, max_requests=0)['status'], 'partial')
        get.assert_not_called()

    def test_only_supported_config_fields_and_bounds(self):
        self.p.stop()
        p = self.root / 'watch_cache/social/bluesky_config.json'
        p.parent.mkdir(parents=True)
        for data in [{'actors': ['https://evil.example']}, {'url': 'https://evil.example'}, {'max_threads': True}, {'terms': []}]:
            p.write_text(json.dumps(data))
            get = Mock()
            self.assertEqual(self.run_source(get)['error'], 'InvalidCache')
            get.assert_not_called()

    def test_post_uri_author_identity_must_agree(self):
        post = raw()
        post['author']['did'] = 'did:plc:' + 'b' * 24
        self.assertEqual(self.run_source(lambda *a: {'feed': [{'post': post}]})['status'], 'partial')
        self.assertEqual(social_store.load(self.root, 'bluesky')['items'], [])

    def test_thread_same_uri_cannot_change_identity_or_original_text(self):
        for changed in [raw(text='unrelated', parent=raw('other')['uri']), raw(text='changed source text')]:
            post = raw(replies=1)
            def get(endpoint, params):
                return {'feed': [{'post': post}]} if endpoint == b.FEED else {'thread': {'$type': 'app.bsky.feed.defs#threadViewPost', 'post': changed, 'replies': []}}
            self.assertEqual(self.run_source(get)['status'], 'partial')
            record = social_store.load(self.root, 'bluesky')['items'][0]
            self.assertEqual(record['kind'], 'post')
            self.assertEqual(record['text'], '台積電 TSMC')

    def test_thread_sampling_rotates_across_runs(self):
        posts = [raw('root1', replies=1), raw('root2', replies=1)]
        observed = []
        def get(endpoint, params):
            if endpoint == b.FEED:
                return {'feed': [{'post': p} for p in posts]}
            observed.append(params['uri'])
            root = next(p for p in posts if p['uri'] == params['uri'])
            reply = raw('child' + str(len(observed)), 'reply', parent=root['uri'])
            return {'thread': {'$type': 'app.bsky.feed.defs#threadViewPost', 'post': root, 'replies': [{'$type': 'app.bsky.feed.defs#threadViewPost', 'post': reply}]}}
        self.run_source(get)
        self.run_source(get, now=NOW + timedelta(hours=1))
        self.assertEqual(len(set(observed)), 2)

    def test_same_reply_id_cannot_belong_to_two_threads(self):
        self.config['max_threads'] = 2
        posts = [raw('root1', replies=1), raw('root2', replies=1)]
        def get(endpoint, params):
            if endpoint == b.FEED:
                return {'feed': [{'post': p} for p in posts]}
            post = next(p for p in posts if p['uri'] == params['uri'])
            child = raw('collision', 'reply', parent=post['uri'])
            return {'thread': {'$type': 'app.bsky.feed.defs#threadViewPost', 'post': post, 'replies': [{'$type': 'app.bsky.feed.defs#threadViewPost', 'post': child}]}}
        self.assertEqual(self.run_source(get)['status'], 'partial')
        saved = social_store.load(self.root, 'bluesky')
        self.assertFalse(saved['report']['complete'])
        self.assertGreater(saved['report']['errors'], 0)
        self.assertEqual(len([r for r in saved['items'] if r['kind'] == 'comment']), 1)

    def test_conflicting_same_post_between_actor_aliases_is_partial(self):
        self.config['actors'] = ['test.example', 'alias.example']
        def get(endpoint, params):
            post = raw(text='台股 original' if params['actor'] == 'test.example' else '台股 conflicting')
            post['author']['handle'] = params['actor']
            return {'feed': [{'post': post}]}
        self.assertEqual(self.run_source(get)['status'], 'partial')
        saved = social_store.load(self.root, 'bluesky')
        self.assertEqual(saved['items'][0]['text'], '台股 original')
        self.assertEqual(saved['report']['errors'], 1)

    def test_oversized_config_is_rejected_without_network(self):
        self.p.stop()
        p = self.root / 'watch_cache/social/bluesky_config.json'
        p.parent.mkdir(parents=True)
        p.write_bytes(b' ' * 16385)
        get = Mock()
        self.assertEqual(self.run_source(get)['error'], 'InvalidCache')
        get.assert_not_called()

    def test_failing_thread_cannot_starve_following_thread(self):
        posts = [raw('root1', replies=1), raw('root2', replies=1)]
        observed = []
        def get(endpoint, params):
            if endpoint == b.FEED:
                return {'feed': [{'post': p} for p in posts]}
            observed.append(params['uri'])
            if params['uri'] == posts[0]['uri']:
                raise RuntimeError('SourceUnavailable')
            return {'thread': {'$type': 'app.bsky.feed.defs#threadViewPost', 'post': posts[1], 'replies': []}}
        self.run_source(get)
        self.run_source(get, now=NOW + timedelta(hours=1))
        self.assertEqual(observed, [p['uri'] for p in posts])


if __name__ == '__main__':
    unittest.main()

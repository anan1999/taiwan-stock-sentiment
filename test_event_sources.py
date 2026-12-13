"""Offline regressions for official event feeds and the normalized cache."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests

from event_sources import URLS, fetch, load_events, parse_announcements, parse_news, safe_url, update


TAIPEI = timezone(timedelta(hours=8))
FIRST_FETCH = '2025-02-06T12:00:00+08:00'
SECOND_FETCH = '2025-02-06T12:30:00+08:00'
THIRD_FETCH = '2025-02-06T13:00:00+08:00'
ARTICLE = 'https://www.cna.com.tw/news/afe/202502069999.aspx'
TITLE = '合成公司公告測試'
NEWS_TITLE = '合成財經新聞測試 & 公開消息'
PRIVATE_FIELDS = {
    '發言人': 'SYNTHETIC_PERSON_SENTINEL',
    '發言人職稱': 'SYNTHETIC_ROLE_SENTINEL',
    '發言人電話': 'SYNTHETIC_PHONE_SENTINEL',
    '說明': 'SYNTHETIC_BODY_SENTINEL',
}
NEWS_BODY = 'SYNTHETIC_RSS_BODY_SENTINEL'
PUBLIC_FIELDS = {'id', 'source', 'kind', 'title', 'codes', 'published_at', 'fetched_at', 'url'}


def announcement(source='TWSE', **changes):
    keys = {
        'TWSE': ('出表日期', '公司代號', '公司名稱', '主旨 '),
        'TPEx': ('Date', 'SecuritiesCompanyCode', 'CompanyName', '主旨'),
    }[source]
    return {
        **dict(zip(keys, ('1140207', '9876' if source == 'TWSE' else '9877', '合成公司', f' {TITLE} '))),
        '發言日期': '1140206',
        '發言時間': '70910',
        '事實發生日': '1140205',
        '符合條款': '1',
        **PRIVATE_FIELDS,
        **changes,
    }


def rss(*, pub_date='Thu, 06 Feb 2025 02:09:10 +0000', link=ARTICLE):
    feed = ElementTree.Element('rss', version='2.0')
    channel = ElementTree.SubElement(feed, 'channel')
    ElementTree.SubElement(channel, 'title').text = '合成新聞來源'
    item = ElementTree.SubElement(channel, 'item')
    ElementTree.SubElement(item, 'title').text = NEWS_TITLE
    ElementTree.SubElement(item, 'link').text = link
    ElementTree.SubElement(item, 'guid', isPermaLink='false').text = 'CNA/2025-02-06/202502069999'
    ElementTree.SubElement(item, 'description').text = NEWS_BODY
    if pub_date is not None:
        ElementTree.SubElement(item, 'pubDate').text = pub_date
    return ElementTree.tostring(feed, encoding='utf-8')


class EventSourcesTest(TestCase):
    def test_announcements_use_roc_statement_date_and_zero_padded_time(self):
        for source in ('TWSE', 'TPEx'):
            with self.subTest(source=source):
                event, = parse_announcements([announcement(source)], source, FIRST_FETCH)
                self.assertEqual(set(event), PUBLIC_FIELDS)
                self.assertEqual(event['source'], source)
                self.assertEqual(event['kind'], 'announcement')
                self.assertEqual(event['title'], TITLE)
                self.assertEqual(event['codes'], ['9876' if source == 'TWSE' else '9877'])
                published = datetime.fromisoformat(event['published_at'])
                self.assertEqual(published, datetime(2025, 2, 6, 7, 9, 10, tzinfo=TAIPEI))
                self.assertEqual(event['fetched_at'], FIRST_FETCH)
                self.assertTrue(safe_url(event['url'], source))

    def test_announcements_skip_invalid_time_and_non_text_title(self):
        rows = [
            announcement(發言時間=''),
            announcement(發言時間='250000'),
            announcement(發言日期='1140229'),
            announcement(**{'主旨 ': {'html': '<script>synthetic</script>'}}),
            announcement(),
        ]
        for row in rows[:-1]:
            with self.subTest(row=row):
                with self.assertRaises(ValueError):
                    parse_announcements([row], 'TWSE', FIRST_FETCH)
        self.assertEqual(len(parse_announcements(rows, 'TWSE', FIRST_FETCH)), 1)

    def test_rss_preserves_publication_instant_and_uses_public_fields(self):
        event, = parse_news(rss(), FIRST_FETCH)
        self.assertEqual(set(event), PUBLIC_FIELDS)
        self.assertEqual(event['kind'], 'news')
        self.assertEqual(event['title'], NEWS_TITLE)
        self.assertEqual(event['codes'], [])
        self.assertEqual(event['url'], ARTICLE)
        self.assertEqual(event['fetched_at'], FIRST_FETCH)
        self.assertEqual(
            datetime.fromisoformat(event['published_at']),
            datetime(2025, 2, 6, 10, 9, 10, tzinfo=TAIPEI),
        )

    def test_rss_requires_zoned_publication_time_and_allowed_link(self):
        for raw in (
            rss(pub_date=None),
            rss(pub_date='Thu, 06 Feb 2025 02:09:10'),
            rss(pub_date='Thu, 06 Feb 2025 02:09:10 -0000'),
            rss(link='https://example.invalid/news/afe/202502069999.aspx'),
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_news(raw, FIRST_FETCH)

    def test_url_allowlist_rejects_host_confusion_and_wrong_schemes(self):
        news_path = urlsplit(ARTICLE).path
        invalid = (
            'http://www.cna.com.tw' + news_path,
            '//www.cna.com.tw' + news_path,
            'https://www.cna.com.tw.example.invalid' + news_path,
            'https://www.cna.com.tw@example.invalid' + news_path,
            'https://example.invalid@www.cna.com.tw' + news_path,
            'https://www.cna.com.tw:444' + news_path,
            'https://www.cna.com.tw/redirect.aspx',
        )
        self.assertTrue(safe_url(ARTICLE, 'NEWS'))
        for url in invalid:
            with self.subTest(url=url):
                self.assertFalse(safe_url(url, 'NEWS'))

    def test_fetch_refuses_unknown_endpoint_and_refuses_redirect(self):
        redirect = Mock(status_code=302, headers={'Location': 'https://example.invalid/'})
        with patch('event_sources.requests.get', return_value=redirect) as get:
            with self.assertRaises((ValueError, requests.RequestException)):
                fetch('https://example.invalid/')
            get.assert_not_called()
            with self.assertRaises((ValueError, requests.RequestException)):
                fetch(URLS['TWSE'])
            get.assert_called_once()
            self.assertIs(get.call_args.kwargs['allow_redirects'], False)

    def test_cache_deduplicates_and_preserves_prior_events_on_source_failure(self):
        payloads = {
            URLS['TWSE']: json.dumps([announcement(), announcement()]).encode('utf-8'),
            URLS['TPEx']: json.dumps([announcement('TPEx')]).encode('utf-8'),
            URLS['NEWS']: rss(),
        }

        def synthetic_fetch(url):
            response = payloads[url]
            if isinstance(response, Exception):
                raise response
            return response

        with (
            TemporaryDirectory() as directory,
            patch('event_sources.fetch', side_effect=synthetic_fetch),
            patch('event_sources.now_iso', return_value=FIRST_FETCH) as clock,
        ):
            root = Path(directory)
            first = update(root=root)
            clock.return_value = SECOND_FETCH
            second = update(root=root)
            self.assertEqual(len(first['items']), 3)
            self.assertEqual(second['items'], first['items'])
            self.assertTrue(all(item['fetched_at'] == FIRST_FETCH for item in second['items']))
            self.assertTrue(all(source['status'] == 'ok' for source in second['sources'].values()))

            failure_detail = 'SYNTHETIC_FAILURE_DETAIL'
            payloads[URLS['TWSE']] = requests.Timeout(failure_detail)
            payloads[URLS['TPEx']] = json.dumps([
                announcement('TPEx'),
                announcement('TPEx', SecuritiesCompanyCode='9878', 主旨='另一則合成公告'),
            ]).encode('utf-8')
            clock.return_value = THIRD_FETCH
            third = update(root=root)
            self.assertEqual(third['sources']['TWSE']['status'], 'error')
            self.assertEqual(third['sources']['TWSE']['updated_at'], SECOND_FETCH)
            self.assertEqual(third['sources']['TPEx']['status'], 'ok')
            self.assertEqual(len(third['items']), 4)
            retained = {item['id']: item for item in third['items']}
            for item in first['items']:
                self.assertEqual(retained[item['id']], item)
            self.assertEqual(load_events(root=root), third)

            raw_cache = (root / 'watch_cache' / 'events.json').read_text(encoding='utf-8')
            for marker in (*PRIVATE_FIELDS.values(), NEWS_BODY, failure_detail):
                self.assertNotIn(marker, raw_cache)


    def test_load_projects_a_legacy_cache_to_public_fields(self):
        item, = parse_announcements([announcement()], 'TWSE', FIRST_FETCH)
        cache_data = {
            'items': [
                {**item, **PRIVATE_FIELDS},
                {**item, 'url': 'https://example.invalid/'},
                {**item, 'title': ['SYNTHETIC_BAD_TITLE']},
            ],
            'sources': {
                'TWSE': {
                    'status': 'ok',
                    'updated_at': FIRST_FETCH,
                    'count': 1,
                    'error': None,
                    'raw': PRIVATE_FIELDS,
                },
            },
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / 'watch_cache' / 'events.json'
            cache.parent.mkdir()
            cache.write_text(json.dumps(cache_data), encoding='utf-8')
            public = load_events(root=root)
            self.assertEqual(public['items'], [item])
            self.assertEqual(
                set(public['sources']['TWSE']),
                {'status', 'updated_at', 'count', 'error'},
            )

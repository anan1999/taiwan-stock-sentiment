"""Offline contract tests for daily exchange sector turnover aggregation."""
import json
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import requests

import market_lens
import sector_watch


DAY = date(2026, 12, 11)
DAY_TEXT = DAY.isoformat()
DAY_COMPACT = DAY.strftime('%Y%m%d')
TWSE_FIELDS = ['證券代號', '成交金額', '成交股數']
TPEX_FIELDS = ['類股名稱', '成交金額(元)', '成交比重(%)', '成交股數', '成交比重(%)']


def twse_payload(*rows, day=DAY_COMPACT, fields=TWSE_FIELDS, stat='OK'):
    return {'stat': stat, 'date': day, 'tables': [{'fields': list(fields), 'data': list(rows)}]}


def tpex_payload(*rows, day=DAY_COMPACT, fields=TPEX_FIELDS, stat='ok'):
    return {'stat': stat, 'date': day, 'tables': [{'fields': list(fields), 'data': list(rows)}]}


def tpex_row(name='半導體業', amount='1,000', pct='100.00', shares='100', pct2='50.00'):
    return [name, amount, pct, shares, pct2]


class SectorWatchTest(TestCase):
    def test_twse_maps_current_issuers_and_counts_unmatched_separately(self):
        payload = twse_payload(
            ['2330', '10,000', '1,000'],
            ['9999', '2,500', '200'],
            ['0050', '50,000', '5,000'],
        )
        result = sector_watch.parse_twse(
            payload, DAY_TEXT, {'2330': '半導體業'}
        )
        self.assertEqual(result['day'], DAY_TEXT)
        self.assertEqual(result['sectors']['半導體業'], {'amount': 10000, 'shares': 1000, 'stocks': 1})
        self.assertEqual(result['total_amount'], 10000)
        self.assertEqual(result['total_shares'], 1000)
        self.assertEqual(result['coverage']['matched_codes'], 1)
        self.assertEqual(result['coverage']['unmatched_securities'], 2)
        self.assertEqual(result['coverage']['unmatched_amount'], 52500)
        self.assertEqual(result['coverage']['unmatched_shares'], 5200)

    def test_twse_reordered_headers_and_issuer_filter_not_code_prefix(self):
        fields = ['成交股數', '成交金額', '證券代號']
        payload = twse_payload(['678', '12,345', '1234'], fields=fields)
        result = sector_watch.parse_twse(payload, DAY_TEXT, {'1234': '食品工業'})
        self.assertEqual(result['sectors']['食品工業']['amount'], 12345)
        self.assertEqual(result['sectors']['食品工業']['shares'], 678)

    def test_twse_ignores_official_trailing_empty_table(self):
        payload = twse_payload(['2330', '10', '1'])
        payload['tables'].append({})
        result = sector_watch.parse_twse(payload, DAY_TEXT, {'2330': '半導體業'})
        self.assertEqual(result['total_amount'], 10)

    def test_twse_rejects_wrong_day_bad_status_duplicate_and_unknown_codes(self):
        for payload, mapping in (
            (twse_payload(['2330', '1', '1'], day='20261210'), {'2330': '半導體業'}),
            (twse_payload(['2330', '1', '1'], stat='error'), {'2330': '半導體業'}),
            (twse_payload(['2330', '1', '1'], fields=TWSE_FIELDS + ['證券代號']), {'2330': '半導體業'}),
            (twse_payload(['2330', '1', '1'], fields=['證券代號', '成交股數']), {'2330': '半導體業'}),
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    sector_watch.parse_twse(payload, DAY_TEXT, mapping)

    def test_twse_rejects_duplicate_issuer_rows_and_bad_amounts(self):
        duplicates = twse_payload(['2330', '1', '1'], ['2330', '1', '1'])
        with self.assertRaises(ValueError):
            sector_watch.parse_twse(duplicates, DAY_TEXT, {'2330': '半導體業'})
        for volume, amount in (('1', '--'), ('-1', '2'), ('1', '-2'), ('1.5', '2'), ('1', 'nan')):
            with self.subTest(volume=volume, amount=amount):
                with self.assertRaises(ValueError):
                    sector_watch.parse_twse(twse_payload(['2330', amount, volume]), DAY_TEXT, {'2330': '半導體業'})

    def test_zero_is_valid_and_commas_are_parsed_without_unit_scaling(self):
        result = sector_watch.parse_twse(twse_payload(['2330', '0', '0']), DAY_TEXT, {'2330': '半導體業'})
        self.assertEqual(result['sectors']['半導體業'], {'amount': 0, 'shares': 0, 'stocks': 1})
        result = sector_watch.parse_twse(twse_payload(['2330', '5,678', '1,234']), DAY_TEXT, {'2330': '半導體業'})
        self.assertEqual((result['total_shares'], result['total_amount']), (1234, 5678))

    def test_tpex_maps_aliases_and_aggregates_source_units_as_twd(self):
        result = sector_watch.parse_tpex(
            tpex_payload(
            tpex_row('生技醫療', '2,000', '40.00', '200', '99.99'),
            tpex_row('農業科技', '1,500', '30.00', '150', '88.88'),
            tpex_row('金融業', '1,500', '30.00', '300', '77.77'),
            ), DAY_TEXT
        )
        self.assertEqual(result['sectors']['生技醫療業'], {'amount': 2000, 'shares': 200, 'stocks': None})
        self.assertEqual(result['sectors']['農業科技業']['amount'], 1500)
        self.assertEqual(result['sectors']['金融保險']['shares'], 300)
        self.assertEqual((result['total_amount'], result['total_shares']), (5000, 650))
        self.assertEqual(result['coverage']['reported_sectors'], 3)

    def test_tpex_requires_date_exact_headers_and_consistent_primary_percentages(self):
        invalid = (
            tpex_payload(tpex_row(), day='20261210'),
            tpex_payload(tpex_row(), stat='資料不足'),
            tpex_payload(tpex_row(), fields=TPEX_FIELDS[:-1]),
            tpex_payload(tpex_row('未知類別')),
            tpex_payload(tpex_row('半導體業', '1,000', '40.00')),
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    sector_watch.parse_tpex(payload, DAY_TEXT)

    def test_tpex_rejects_duplicate_categories_negative_or_missing_values(self):
        with self.assertRaises(ValueError):
            sector_watch.parse_tpex(tpex_payload(tpex_row(), tpex_row()), DAY_TEXT)
        for amount, pct, shares in (('--', '100.00', '1'), ('-1', '100.00', '1'), ('1', '100.00', '-1'), ('1', '--', '1')):
            with self.subTest(amount=amount, pct=pct, shares=shares):
                with self.assertRaises(ValueError):
                    sector_watch.parse_tpex(tpex_payload(tpex_row(amount=amount, pct=pct, shares=shares)), DAY_TEXT)

    def test_empty_holiday_payload_fails_closed(self):
        for parser, payload, extra in (
            (sector_watch.parse_twse, twse_payload(), ({'2330': '半導體業'},)),
            (sector_watch.parse_tpex, tpex_payload(), ()),
        ):
            with self.subTest(parser=parser.__name__):
                with self.assertRaises(ValueError):
                    parser(payload, DAY_TEXT, *extra)

    def test_update_bounds_new_dates_and_does_not_fetch_future_dates(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            days = [date(2026, 12, n) for n in range(1, 10)]
            cache = root / 'watch_cache'
            cache.mkdir(parents=True)
            (cache / '202612.json').write_text(json.dumps({d.isoformat(): [1.0, 10, 100] for d in days}), encoding='utf-8')
            (cache / 'lens').mkdir()
            (cache / 'lens' / 'twse.json').write_text(json.dumps({'source_dates': ['1151212'], 'codes': {'2330': '24'}}), encoding='utf-8')
            replies = []
            for d in reversed(days[-6:]):
                replies.extend([twse_payload(['2330', '10', '1'], day=d.strftime('%Y%m%d')),
                                tpex_payload(tpex_row(amount='10'), day=d.strftime('%Y%m%d'))])
            with patch.object(sector_watch, 'get', side_effect=replies) as get, \
                 patch.object(sector_watch, '_now', return_value=datetime(2026, 12, 13, 17, tzinfo=sector_watch._now().tzinfo)), \
                 patch.object(sector_watch.time, 'sleep'):
                sector_watch.update(root=root, days=20, max_new_days=6)
            self.assertEqual(get.call_count, 12)
            cache = json.loads((root / 'watch_cache' / 'sectors.json').read_text(encoding='utf-8'))
            self.assertEqual(cache['schema_version'], 1)
            self.assertEqual(set(cache['days']), {d.isoformat() for d in days[-6:]})
            self.assertNotIn(date(2026, 12, 13).isoformat(), cache['days'])

    def test_update_fairly_backfills_tpex_when_new_twse_dates_keep_failing(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            watch_cache = root / 'watch_cache'
            watch_cache.mkdir(parents=True)
            dates = [date(2026, 12, n) for n in range(1, 5)]
            (watch_cache / '202612.json').write_text(json.dumps({d.isoformat(): [1.0, 10, 100] for d in dates}), encoding='utf-8')
            (watch_cache / 'lens').mkdir()
            (watch_cache / 'lens' / 'twse.json').write_text(json.dumps({'source_dates': ['1151212'], 'codes': {'2330': '24'}}), encoding='utf-8')
            calls = []

            def fake_get(url, **params):
                calls.append((url, params['date']))
                if url == sector_watch.TWSE_URL:
                    raise requests.Timeout('TWSE unavailable')
                day = params['date'].replace('/', '')
                return tpex_payload(tpex_row(), day=day)

            with patch.object(sector_watch, 'get', side_effect=fake_get), \
                 patch.object(sector_watch, '_now', return_value=datetime(2026, 12, 5, 17, tzinfo=sector_watch._now().tzinfo)), \
                 patch.object(sector_watch.time, 'sleep'):
                sector_watch.update(root=root, days=4, max_new_days=2)
                sector_watch.update(root=root, days=4, max_new_days=2)
            older_tpex = (sector_watch.TPEX_URL, '2026/12/02')
            self.assertIn(older_tpex, calls)
            self.assertGreaterEqual(sum(url == sector_watch.TWSE_URL for url, _ in calls), 4)
            cache = json.loads((watch_cache / 'sectors.json').read_text(encoding='utf-8'))
            self.assertIn('2026-12-02', cache['days'])
            self.assertIn('tpex', cache['days']['2026-12-02'])

    def test_single_market_failure_preserves_previous_source_record(self):
        old_day = '2026-12-10'
        old_record = {
            'day': old_day, 'sectors': {'半導體業': {'amount': 7, 'shares': 8, 'stocks': None}},
            'total_amount': 7, 'total_shares': 8, 'coverage': {'reported_sectors': 1},
            'classification_id': sector_watch.TPEX_CLASSIFICATION, 'classification_as_of': None,
            'fetched_at': '2026-12-11T17:00:00+08:00',
        }
        with TemporaryDirectory() as temp:
            root = Path(temp)
            watch_cache = root / 'watch_cache'
            watch_cache.mkdir(parents=True)
            (watch_cache / '202612.json').write_text(json.dumps({DAY_TEXT: [1.0, 10, 100], old_day: [1.0, 10, 100]}), encoding='utf-8')
            (watch_cache / 'lens').mkdir()
            (watch_cache / 'lens' / 'twse.json').write_text(json.dumps({'source_dates': ['1151212'], 'codes': {'2330': '24'}}), encoding='utf-8')
            cache_path = watch_cache / 'sectors.json'
            cache_path.write_text(json.dumps({'schema_version': 1, 'days': {old_day: {'tpex': old_record}}, 'sources': {}}), encoding='utf-8')
            with patch.object(sector_watch, 'get', side_effect=[twse_payload(['2330', '9', '3']), requests.Timeout('offline')]), \
                 patch.object(sector_watch, '_now', return_value=datetime(2026, 12, 12, 17, tzinfo=sector_watch._now().tzinfo)), \
                 patch.object(sector_watch.time, 'sleep'):
                sector_watch.update(root=root, days=1, max_new_days=1)
            cache = json.loads(cache_path.read_text(encoding='utf-8'))
            self.assertEqual(cache['days'][old_day]['tpex'], old_record)
            self.assertIn(DAY_TEXT, cache['days'])

    def test_load_whitelist_ignores_unrecognized_fields(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / 'watch_cache' / 'sectors.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                'schema_version': 1, 'days': {DAY_TEXT: {'twse': {'day': DAY_TEXT, 'sectors': {}}}},
                'attacker_supplied': {'private': 'do not expose'},
            }), encoding='utf-8')
            loaded = sector_watch.load(root=Path(temp))
            self.assertNotIn('attacker_supplied', loaded)
            self.assertEqual(set(loaded), {'schema_version', 'days', 'sources'})


if __name__ == '__main__':
    import unittest
    unittest.main()

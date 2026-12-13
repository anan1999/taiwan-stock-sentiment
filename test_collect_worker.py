"""Synthetic adapter boundary checks; never contact a source or run a model."""
from datetime import date
import importlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import collect_worker as worker


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.addCleanup(patch.stopall)
        patch.object(worker, 'ROOT', self.root).start()
        (self.root / 'watch_cache').mkdir()

    def write(self, name, value):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(value), encoding='utf-8')
        return p

    def module(self, name, **members):
        obj = SimpleNamespace(**members)
        patch.dict(sys.modules, {name: obj}).start()
        return obj

    def calendar(self):
        self.write('watch_cache/202501.json', {'2025-01-02': [100, 10, 1000]})

    def test_unknown_and_alternate_root_rejected(self):
        for source, root in [('threads', self.root), ('events', self.root / 'other')]:
            with self.assertRaises(ValueError):
                worker.collect(source, root)

    def test_import_is_offline_and_does_not_load_models(self):
        # This deliberately removes the module then blocks network/model packages.
        forbidden = {'requests': None, 'torch': None, 'transformers': None, 'ollama': None,
                     'watch_data': None, 'dashboard': None, 'tone': None}
        with patch.dict(sys.modules, forbidden):
            importlib.reload(worker)
        self.assertIn('events', worker.SOURCES)
        self.assertFalse((self.root / 'watch_cache/collection').exists())
        # reload restores script ROOT; subsequent tests have their own setUp.

    def test_duplicate_and_nonfinite_cache_rejected(self):
        p = self.root / 'bad.json'
        for data in ['{"a":1,"a":2}', '{"a":NaN}']:
            p.write_text(data)
            with self.assertRaises(ValueError):
                worker._read(p)

    def test_receipt_rejects_raw_errors_and_bad_counts(self):
        for kwargs in [dict(status='error', error='secret_token'), dict(records=True),
                       dict(records=-1), dict(status='ok', error='AdapterError'), dict(raw=2)]:
            with self.assertRaises(ValueError):
                worker._receipt(**kwargs)

    def test_snapshot_partial_is_not_success(self):
        self.module('snapshot_capture', capture=Mock(return_value={'status': 'partial', 'articles': 3, 'errors': ['private text']}))
        result = worker.collect('ptt_snapshot', self.root)
        self.assertEqual(result, {'status': 'partial', 'error': 'IncompleteCoverage', 'counts': {'records': 3, 'errors': 1}})

    def test_daily_existing_bad_cache_preserved_and_not_scored(self):
        p = self.write('data/20250102.json', [{}])
        with patch.object(worker, 'report_day', return_value=date(2025, 1, 2)), patch.object(worker.runpy, 'run_path', side_effect=AssertionError('must not recrawl')):
            self.assertEqual(worker.collect('ptt_daily', self.root)['error'], 'InvalidCache')
        self.assertEqual(p.read_text(), '[{}]')

    def test_daily_valid_cache_needs_no_crawl(self):
        self.write('data/20250102.json', [{'c_標題': 'synthetic', 'd_日期': 'Wed Jan 1 12:00:00 2025', 'f_內文': 'synthetic', 'g_推文': {}, 'h_推文總數': {}}])
        with patch.object(worker, 'report_day', return_value=date(2025, 1, 2)), patch.object(worker.runpy, 'run_path', side_effect=AssertionError('must not recrawl')):
            self.assertEqual(worker.collect('ptt_daily', self.root)['status'], 'ok')

    def test_backfill_last_missing_day_is_complete(self):
        self.module('crawler_automation', _backfill_start=lambda *args: date(2025, 1, 1))
        self.module('history_backfill', run=Mock(return_value={'missing': ['2025-01-01'], 'selected': ['2025-01-01'], 'results': [{'status': 'success', 'articles': 3}]}))
        result = worker.collect('ptt_backfill', self.root)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['counts']['missing'], 0)

    def test_events_failed_source_is_partial(self):
        self.module('event_sources', URLS={'A': 'https://invalid.test', 'B': 'https://invalid.test'}, update=lambda **k: {'sources': {'A': {'status': 'ok'}, 'B': {'status': 'error', 'error': 'secret'}}, 'items': [1]})
        self.assertEqual(worker.collect('events', self.root)['error'], 'SourceUnavailable')

    def test_futures_does_not_accept_inconsistent_position(self):
        self.module('futures_watch', trading_days=lambda: [date(2025, 1, 2)], update=lambda *a: {'2025-01-02': {'long': 4, 'short': 1, 'net': 0}})
        self.assertEqual(worker.collect('futures', self.root)['counts']['missing'], 1)

    def test_flows_missing_coverage_is_partial(self):
        self.calendar()
        self.write('watch_cache/flows.json', {})
        self.module('flows', update=lambda **k: None)
        self.assertEqual(worker.collect('flows', self.root)['status'], 'partial')

    def test_derivatives_nonfinite_is_not_coverage(self):
        self.calendar()
        self.module('derivatives', update=lambda: {'2025-01-02': {'pc': 1, 'oi': 2, 'vix': float('nan')}})
        self.assertEqual(worker.collect('derivatives', self.root)['status'], 'partial')

    def test_sector_partial_retained(self):
        self.module('sector_watch', update=lambda **k: {'sources': {'twse': {'status': 'ok'}, 'tpex': {'status': 'partial'}}})
        self.assertEqual(worker.collect('sector', self.root)['counts']['errors'], 1)

    def test_total_return_and_skew_busy_not_success(self):
        for name in ('total_return', 'option_skew'):
            self.module(name, update=lambda **k: {'source': {'status': 'busy'}, 'coverage': {'market_days': 20, 'missing_days': 0}})
            self.assertEqual(worker.collect(name, self.root)['error'], 'Busy')

    def test_actions_empty_coverage_not_success(self):
        self.module('corporate_actions', refresh=lambda **k: {'codes': {}, 'errors': [], 'requests': 0})
        self.assertEqual(worker.collect('corporate_actions', self.root)['status'], 'partial')

    def test_worker_cli_sanitizes_arbitrary_exception(self):
        p = self.root / 'receipt.json'
        with patch.object(worker, 'collect', side_effect=RuntimeError('private-secret-path')):
            self.assertEqual(worker.main(['--source', 'events', '--result', str(p)]), 1)
        self.assertNotIn('private-secret', p.read_text())
        self.assertEqual(json.loads(p.read_text())['error'], 'AdapterError')

    def test_issuer_failure_preserves_existing_bytes(self):
        p = self.write('watch_cache/lens/twse.json', {'old': 'safe'})
        self.module('market_watch', LISTED='https://invalid.test/a', OTC='https://invalid.test/b', get=Mock(side_effect=ValueError('private response')))
        with patch.object(worker.time, 'sleep'):
            result = worker.collect('issuers', self.root)
        self.assertEqual(result['counts']['errors'], 2)
        self.assertEqual(json.loads(p.read_text()), {'old': 'safe'})

    def test_stock_missing_latest_day_is_partial(self):
        self.calendar()
        self.module('stock_watch', refresh_stock=lambda code: None)
        self.write('watch_cache/prices/2330.json', {'2025-01-01': [100, 10, 1000]})
        self.assertEqual(worker.collect('stocks', self.root)['counts']['missing'], 1)

    def test_market_swallowed_failure_not_success(self):
        self.calendar()
        self.write('data/20250102.json', [])
        self.write('watch_cache/names.json', {str(1000+i): 'synthetic' for i in range(1100)})
        self.module('market_watch', refresh=lambda: None)
        with patch.object(worker, 'report_day', return_value=date(2025, 1, 2)):
            self.assertEqual(worker.collect('market', self.root)['status'], 'partial')


    def test_empty_snapshot_is_partial(self):
        self.module('snapshot_capture', capture=lambda **k: {'status': 'complete', 'articles': 0, 'errors': []})
        self.assertEqual(worker.collect('ptt_snapshot', self.root)['status'], 'partial')

    def test_stale_daily_date_is_rejected(self):
        self.write('data/20250102.json', [{'c_標題': 'synthetic', 'd_日期': 'Sun Jun 20 02:08:09 2021', 'f_內文': 'synthetic', 'g_推文': {}, 'h_推文總數': {}}])
        with patch.object(worker, 'report_day', return_value=date(2025, 1, 2)):
            self.assertEqual(worker.collect('ptt_daily', self.root)['error'], 'InvalidCache')

    def test_empty_event_feeds_do_not_prove_freshness(self):
        self.module('event_sources', URLS={'A': 'test', 'B': 'test'}, update=lambda **k: {'sources': {'A': {'status': 'ok', 'count': 0}, 'B': {'status': 'ok', 'count': 0}}, 'items': ['old item']})
        self.assertEqual(worker.collect('events', self.root)['status'], 'partial')

    def test_invalid_issuer_metadata_cannot_replace_cache(self):
        for industry, stamp in [('xx', '1151211'), ('24', 'bad'), ('24', '1150230'), ('24', '9991231')]:
            p = self.write('watch_cache/lens/twse.json', {'old': 'safe'})
            old = p.read_bytes()
            self.module('market_watch', LISTED='test/a', OTC='test/b', get=lambda url: [{'公司代號': '2330', '產業別': industry, '出表日期': stamp}])
            with patch.object(worker.time, 'sleep'):
                self.assertEqual(worker.collect('issuers', self.root)['status'], 'partial')
            self.assertEqual(p.read_bytes(), old)

    def test_market_missing_earlier_months_is_partial_even_if_latest_fresh(self):
        self.calendar()
        self.write('data/20250102.json', [])
        def refresh():
            self.write('watch_cache/202501.json', {'2025-01-02': [101, 10, 1010]})
            self.write('watch_cache/names.json', {str(1000+i): 'synthetic' for i in range(1100)})
        self.module('market_watch', refresh=refresh)
        with patch.object(worker, 'report_day', return_value=date(2025, 1, 2)):
            result = worker.collect('market', self.root)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['counts']['missing'], 2)

    def test_contradictory_success_receipt_is_rejected(self):
        from collect_data import _worker_result
        for counts in [{'missing': 1}, {'errors': 1}, {}, {'records': 0}, {'records': 1, 'requested': 3, 'missing': 0}, {'records': 0, 'sources': 3}, {'records': 0, 'stocks': 1}, {'requested': 0, 'records': 3}]:
            p = self.write('receipt.json', {'status': 'ok', 'error': None, 'counts': counts})
            self.assertEqual(_worker_result(p, 0)['status'], 'error')

    def test_zero_day_noop_is_limited_to_backfill(self):
        from collect_data import _worker_result
        p = self.write('receipt.json', {'status': 'ok', 'error': None, 'counts': {'days': 0}})
        self.assertEqual(_worker_result(p, 0, 'futures')['status'], 'error')
        self.assertEqual(_worker_result(p, 0, 'ptt_backfill')['status'], 'ok')


    def test_optional_youtube_requires_explicit_selection(self):
        from collect_data import _selected
        self.assertNotIn('youtube', _selected(None))
        self.assertEqual(_selected(['youtube']), ('youtube',))
        self.assertIn('bluesky', _selected(None))

    def test_social_adapters_are_dispatched_without_scoring(self):
        for source in ('bluesky', 'youtube'):
            mock = Mock(return_value={'status': 'partial', 'error': 'IncompleteCoverage', 'counts': {'missing': 1}})
            self.module(source + '_collect', update=mock)
            self.assertEqual(worker.collect(source, self.root)['status'], 'partial')
            mock.assert_called_once_with(root=self.root)

    def test_social_success_requires_observed_records_and_requests(self):
        from collect_data import _worker_result
        for source in ('bluesky', 'youtube'):
            for counts in [{'requests': 1}, {'days': 1}, {'records': 1, 'requested': 1}, {'records': 0, 'requested': 1, 'requests': 1}]:
                p = self.write('receipt.json', {'status': 'ok', 'error': None, 'counts': counts})
                self.assertEqual(_worker_result(p, 0, source)['status'], 'error')


if __name__ == '__main__':
    unittest.main()

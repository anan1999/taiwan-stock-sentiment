"""Only synthetic event/quote files enter the corporate-action report in tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

import actions_report


class ReportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        path = self.root / 'watch_cache/prices/9876.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'2025-02-06': [100, 10, 1000], '2025-02-07': [95, 20, 1900]}), encoding='utf8')
        event = {'code': '9876', 'board': 'twse', 'day': '2025-02-07', 'kind': 'dividends',
                 'pre_close': 100, 'reference': 90, 'cash': 10, 'shares': 1,
                 'unsupported_reason': None, 'source': 'twse_dividends', 'title': 'PRIVATE SOURCE TEXT'}
        self.source = {'codes': {'9876': {'board': 'twse', 'start': '2025-02-06', 'end': '2025-02-07', 'complete': True, 'missing': [], 'events': [event]}},
                       'errors': ['PRIVATE ERROR MUST NOT APPEAR']}
        self.now = datetime.fromisoformat('2025-02-07T17:00:00+08:00')

    def build(self):
        with patch.dict(sys.modules, {'corporate_actions': SimpleNamespace(load=lambda **kwargs: self.source)}):
            return actions_report.build(self.root, self.now)

    def test_separate_theoretical_and_raw_series_and_no_source_text(self):
        result = self.build()
        self.assertEqual(result['status'], 'available')
        entry = result['codes']['9876']
        self.assertEqual(entry['series']['2025-02-07'], 105)
        self.assertEqual(entry['price_series']['2025-02-07'], 95)
        self.assertEqual(entry['events'][0]['cash'], 10)
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_incomplete_source_does_not_treat_absence_as_zero_actions(self):
        self.source['codes']['9876'].update(complete=False, missing=['PRIVATE MISSING KEY'], events=[])
        result = self.build()
        self.assertEqual(result['status'], 'insufficient')
        self.assertEqual(result['codes']['9876']['series'], {})
        self.assertEqual(result['codes']['9876']['missing_count'], 1)
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_unknown_entitlements_are_visible_but_not_calculated(self):
        event = self.source['codes']['9876']['events'][0]
        event.update(cash=None, shares=None, unsupported_reason='unknown_ratio')
        result = self.build()['codes']['9876']
        self.assertEqual(result['status'], 'unsupported')
        self.assertEqual(result['series'], {})
        self.assertTrue(result['events'][0]['unsupported'])

    def test_unknown_board_missing_reason_is_not_counted_twice(self):
        self.source['codes']['9876'].update(board=None, complete=False, missing=['unknown_board'])
        entry = self.build()['codes']['9876']
        self.assertEqual(entry['reason'], 'unknown_board')
        self.assertEqual(entry['missing_count'], 1)
        self.assertEqual(entry['series'], {})

    def test_duplicate_dates_in_stock_prices_fail_closed(self):
        (self.root / 'watch_cache/prices/9876.json').write_text('{"2025-02-06":[100],"2025-02-06":[95]}', encoding='utf8')
        result = self.build()
        self.assertEqual(result['status'], 'invalid')
        self.assertEqual(result['codes'], {})

    def test_source_coverage_boolean_and_missing_list_must_agree(self):
        self.source['codes']['9876']['complete'] = 1
        self.assertEqual(self.build()['status'], 'invalid')

    def test_quote_window_change_does_not_reuse_coverage_for_an_old_range(self):
        path = self.root / 'watch_cache/prices/9876.json'
        path.write_text(json.dumps({'2025-02-05': [102], '2025-02-06': [100], '2025-02-07': [95]}), encoding='utf8')
        entry = self.build()['codes']['9876']
        self.assertEqual(entry['status'], 'insufficient')
        self.assertEqual(entry['reason'], 'price_window_changed')
        self.assertFalse(entry['source_complete'])
        self.assertEqual(entry['series'], {})
        path.write_text(json.dumps({'2025-02-06': [100], '2025-02-07': [95], '2025-02-10': [80]}), encoding='utf8')
        self.now = datetime.fromisoformat('2025-02-10T17:00:00+08:00')
        self.assertEqual(self.build()['codes']['9876']['reason'], 'price_window_changed')

    def test_optional_source_storage_failure_is_reported_without_aborting(self):
        import dashboard
        with patch.object(dashboard.corporate_actions, 'refresh', side_effect=FileExistsError('PRIVATE PATH')):
            result = dashboard.refresh_corporate_actions()
        self.assertEqual(result, {'codes': {}, 'errors': ['cache_unavailable']})
        with patch.object(dashboard, 'atomic_write'), patch.object(dashboard, 'STEPS', []):
            dashboard.run('corporate_actions', lambda: result)
            self.assertEqual(dashboard.STEPS[-1]['result'], 'SourceUnavailable')
            self.assertNotIn('PRIVATE', json.dumps(dashboard.STEPS))
        self.source['codes']['9876'].update(complete=True, missing=['unfetched'])
        self.assertEqual(self.build()['status'], 'invalid')


if __name__ == '__main__':
    unittest.main()

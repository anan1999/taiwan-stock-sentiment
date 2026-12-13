"""Offline publication and manifest checks; no private inputs or model calls."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

import research_family_runner as runner
from research_family import SIGNALS, evaluate_family


NOW = datetime.fromisoformat('2025-02-05T18:00:00+08:00')


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / 'watch_cache'
        self.pointer = self.cache / runner.LATEST
        self.prices = {'2025-02-03': [100], '2025-02-04': [101]}
        self.tr = {'2025-02-03': 200, '2025-02-04': 202}
        self.dashboard = {'rows': [], 'market': self.prices, 'options': {}}
        self.bundle = {'signal_sets': {'exploratory': {k: [] for k in SIGNALS},
                                      'point_in_time': {k: [] if k == 'a' else None for k in SIGNALS}},
                       'inputs': {'dashboard_sha256': 'd' * 64,
                                  'strict_input_sha256': runner._strict_digest(self.root)},
                       'limitations': ['synthetic']}
        patches = [patch.object(runner, 'build_bundle', return_value=self.bundle),
                   patch.object(runner, 'read_price_calendar', return_value={'prices': self.prices, 'invalid_months': []}),
                   patch.object(runner, 'load_total_return', return_value={'series': self.tr, 'source': {'error': None}}),
                   patch.object(runner, '_lexicon_digest', return_value='a' * 64),
                   patch.object(runner, 'read_dashboard', return_value=(self.dashboard, 'd' * 64))]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def _archive(self):
        return self.cache / 'research_family_runs' / runner._read(self.pointer)['run_id']

    def _replace_and_rehash(self, data):
        # Also refresh the digest so schema checks are tested independently.
        encoded = runner._json(data) + '\n'
        (self._archive() / 'result.json').write_text(encoded, encoding='utf8')
        latest = runner._read(self.pointer)
        latest['result_sha256'] = hashlib.sha256(encoded.encode('utf8')).hexdigest()
        self.pointer.write_text(runner._json(latest), encoding='utf8')

    def test_manifest_is_frozen_before_evaluation_and_projection_is_safe(self):
        def checked(signals, prices, tr, plan):
            paths = list((self.root / 'watch_cache/research_family_runs').glob('*/manifest.json'))
            self.assertEqual(len(paths), 1)
            manifest = runner._read(paths[0])
            self.assertEqual(manifest['plan'], plan)
            return evaluate_family(signals, prices, tr, plan)
        with patch.object(runner, 'evaluate_family', side_effect=checked):
            result = runner.run_research(self.root, NOW)
        self.assertEqual(result['summary']['planned'], 432)
        self.assertEqual(result['summary']['tested'], 0)
        projected = runner.load_summary(self.root, now=NOW)
        self.assertEqual(projected['status'], 'available')
        self.assertEqual(len(projected['members']), 432)
        self.assertNotIn('evaluation', json.dumps(projected))
        self.assertNotIn(str(self.root), json.dumps(projected))

    def test_corrupt_existing_manifest_stops_evaluation_and_preserves_report(self):
        result = runner.run_research(self.root, NOW)
        output = self.root / 'watch_cache/research_family.json'
        before = output.read_bytes()
        manifest = self.root / 'watch_cache/research_family_runs' / result['run_id'] / 'manifest.json'
        manifest.write_text('{"x":1,"x":2}', encoding='utf8')
        with patch.object(runner, 'evaluate_family') as evaluate:
            with self.assertRaises(ValueError):
                runner.run_research(self.root, NOW)
        evaluate.assert_not_called()
        self.assertEqual(output.read_bytes(), before)
        self.assertEqual(manifest.read_text(encoding='utf8'), '{"x":1,"x":2}')
        self.assertEqual(runner.load_summary(self.root)['status'], 'invalid')

    def test_changed_inputs_are_marked_stale_but_do_not_rewrite_results(self):
        runner.run_research(self.root, NOW)
        output = self.root / 'watch_cache/research_family.json'
        before = output.read_bytes()
        with patch.object(runner, '_lexicon_digest', return_value='b' * 64):
            projected = runner.load_summary(self.root, now=NOW)
        self.assertEqual(projected['status'], 'stale')
        self.assertEqual(output.read_bytes(), before)

    def test_projection_uses_new_dashboard_instead_of_previous_html(self):
        runner.run_research(self.root, NOW)
        changed = {**self.dashboard, 'rows': [['2025-02-04', 'synthetic', [], [0, 1, 0, 0],
                    [1, 0, 0, 0], 2, 0, 0, 'synthetic', [1, 1, 0, 0], None, {}, {}, [0, 0, 0]]]}
        self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'available')
        self.assertEqual(runner.load_summary(self.root, dashboard=changed, now=NOW)['status'], 'stale')

    def test_projection_rejects_unpaired_noncanonical_or_future_risk_window(self):
        runner.run_research(self.root, NOW)
        path = self._archive() / 'result.json'
        original = runner._read(path)
        for start, end in [(None, '2025-02-04'), ('20250203', '2025-02-04'),
                           ({'private': 'SECRET'}, '2025-02-04'), ('2025-02-04', '2025-02-03'),
                           ('2025-02-03', '2025-02-06')]:
            changed = {**original, 'risk_window_start': start, 'risk_window_end': end}
            self._replace_and_rehash(changed)
            self.assertEqual(runner.load_summary(self.root), {'status': 'invalid', 'members': []})

    def test_partial_invalid_price_cache_blocks_both_bases(self):
        with patch.object(runner, 'read_price_calendar', return_value={'prices': self.prices, 'invalid_months': ['202501']}):
            result = runner.run_research(self.root, NOW)
            self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'available')
        self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'stale')
        self.assertTrue(result['inputs']['price_input_blocked'])
        self.assertEqual(result['summary']['reasons'], {'insufficient_prices': 432})
        self.assertTrue(all(row['evaluation'] is None for row in result['members']))

    def test_projection_rejects_missing_family_member_or_altered_adjustment(self):
        runner.run_research(self.root, NOW)
        path = self._archive() / 'result.json'
        data = runner._read(path)
        self._replace_and_rehash({**data, 'members': data['members'][:-1]})
        self.assertEqual(runner.load_summary(self.root), {'status': 'invalid', 'members': []})
        data['members'][0]['holm_p'] = .01
        self._replace_and_rehash(data)
        self.assertEqual(runner.load_summary(self.root)['status'], 'invalid')

    def test_code_fingerprints_use_implementation_directory(self):
        (self.root / 'daily_common.py').write_text('synthetic', encoding='utf8')
        runner.run_research(self.root, NOW)
        sources = runner._read(self._archive() / 'manifest.json')['sources']
        for name in ('daily_common.py', 'snapshot_capture.py', 'pttcrawler(daytime).py',
                     'calulate_sentiment_scores.py', 'history_backfill.py'):
            code = Path(runner.__file__).resolve().parent / name
            self.assertEqual(sources[name], hashlib.sha256(code.read_bytes()).hexdigest())

    def test_frozen_manifest_rejects_type_alias_and_future_freeze(self):
        runner.run_research(self.root, NOW)
        path = self._archive() / 'manifest.json'
        original = path.read_text(encoding='utf8')
        for change in ('type', 'future'):
            with self.subTest(change=change):
                changed = json.loads(original)
                if change == 'type':
                    changed['plan']['members'][0]['horizon'] = True
                else:
                    changed['frozen_at'] = (NOW + timedelta(seconds=1)).isoformat()
                path.write_text(json.dumps(changed), encoding='utf8')
                with patch.object(runner, 'evaluate_family') as evaluate:
                    with self.assertRaises(ValueError):
                        runner.run_research(self.root, NOW)
                evaluate.assert_not_called()
                self.assertEqual(runner._read(path), changed)

    def test_write_failure_never_commits_partial_release(self):
        runner.run_research(self.root, NOW)
        previous = runner.load_summary(self.root, now=NOW)
        pointer = self.pointer.read_bytes()
        write = runner.atomic_write
        order = ['manifest.json', 'result.json', 'report.md', 'research_family.md',
                 'research_family.json', runner.LATEST]
        for number, target in enumerate(order, 1):
            attempts = []
            def fail_one(path, text):
                attempts.append(path.name)
                if path.name == target:
                    raise OSError('synthetic publication error')
                write(path, text)
            with self.subTest(target=target), patch.object(runner, 'atomic_write', side_effect=fail_one):
                current = NOW + timedelta(minutes=number)
                with self.assertRaises(OSError):
                    runner.run_research(self.root, current)
                self.assertEqual(attempts, order[:number])
                self.assertEqual(self.pointer.read_bytes(), pointer)
                self.assertEqual(runner.load_summary(self.root, now=current), previous)
        # Retry the last failure using its existing immutable archive.
        retried = runner.run_research(self.root, current)
        self.assertEqual(runner._read(self.pointer)['run_id'], retried['run_id'])
        self.assertEqual(runner.load_summary(self.root, now=current)['as_of'], current.isoformat())

    def test_no_pointer_never_uses_uncommitted_or_legacy_exports(self):
        self.cache.mkdir()
        (self.cache / 'research_family.json').write_text('{}', encoding='utf8')
        self.assertEqual(runner.load_summary(self.root, now=NOW), {'status': 'unchecked', 'members': []})
        self.pointer.write_text('{"run_id":"../x"}', encoding='utf8')
        self.assertEqual(runner.load_summary(self.root, now=NOW), {'status': 'invalid', 'members': []})

    def test_fabricated_but_consistent_numbers_cannot_replace_committed_result(self):
        report = runner.run_research(self.root, NOW)
        clean = runner.load_summary(self.root, now=NOW)
        report.update(risk_window_start='2025-02-03', risk_window_end='2025-02-04')
        p = 1 / 65536
        holm, by = runner.adjust_family([p] + [None] * 431)
        report['members'][0].update(status='tested', reason=None, trades=20, raw_p=p,
                                    holm_p=holm[0], by_q=by[0],
                                    evaluation={'net': 5, 'benchmark': 0})
        report['summary'].update(tested=1, untestable=431, holm_rejections=1, by_rejections=1)
        fabricated = runner._json(report)
        (self.cache / 'research_family.json').write_text(fabricated, encoding='utf8')
        self.assertEqual(runner.load_summary(self.root, now=NOW), clean)
        path = self._archive() / 'result.json'
        path.write_text(fabricated, encoding='utf8')
        self.assertEqual(runner.load_summary(self.root, now=NOW), {'status': 'invalid', 'members': []})
        with self.assertRaises(ValueError):
            runner.run_research(self.root, NOW)
        self.assertEqual(path.read_text(encoding='utf8'), fabricated)

    def test_markdown_archive_is_checked_and_export_is_not_authoritative(self):
        runner.run_research(self.root, NOW)
        (self.cache / 'research_family.md').write_text('partial export', encoding='utf8')
        self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'available')
        (self._archive() / 'report.md').write_text('altered', encoding='utf8')
        self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'invalid')

    def test_unchanged_inputs_expire_at_next_taipei_cutoff(self):
        runner.run_research(self.root, NOW)
        cutoff = NOW + timedelta(hours=15)
        before = cutoff - timedelta(microseconds=1)
        self.assertEqual(runner.load_summary(self.root, now=before)['status'], 'available')
        self.assertEqual(runner.load_summary(self.root, now=cutoff)['status'], 'stale')

    def test_payload_change_without_manifest_change_invalidates_projection(self):
        import snapshot_capture
        folder = self.root / 'snapshots' / snapshot_capture._run_id(NOW)
        folder.mkdir(parents=True)
        payload = folder / 'articles.json'
        payload.write_bytes(b'[]')
        manifest = dict(started_at=NOW.isoformat(), finished_at=NOW.isoformat(), run_id=folder.name,
                        source_type='live_snapshot', max_articles=100, window_hours=48, pages=1,
                        requested_pages=1, deleted=0, malformed_comments=0, articles=0,
                        errors=[], status='complete', sha256=hashlib.sha256(b'[]').hexdigest())
        (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf8')
        self.bundle['inputs']['strict_input_sha256'] = runner._strict_digest(self.root)
        runner.run_research(self.root, NOW)
        self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'available')
        payload.write_bytes(b'[ ]')
        self.assertEqual(runner.load_summary(self.root, now=NOW), {'status': 'invalid', 'members': []})

    def test_invalid_total_return_cache_does_not_immediately_stale(self):
        source = {'source': {'error': 'InvalidCache'}, 'series': self.tr}
        with patch.object(runner, 'load_total_return', return_value=source):
            result = runner.run_research(self.root, NOW)
            self.assertEqual(result['summary']['reasons'], {'insufficient_prices': 432})
            self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'available')
        self.assertEqual(runner.load_summary(self.root, now=NOW)['status'], 'stale')


if __name__ == '__main__':
    unittest.main()

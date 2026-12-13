"""Offline quality report tests using only synthetic crawler data."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import quality_report


AUTHOR = 'fixture_author_4br'
COMMENTER = 'fixture_commenter_7ks'
ADDRESS = '192.0.2.37'
TITLE = '合成測試標題四季氣象'
BODY = '合成正文樣本，研究資料完整性需要逐日檢查。這段文字故意超過四十個字元，以便覆蓋跨日的重複正文辨識測試。'
COMMENT = '合成留言內容樣本'


def article(number, posted, body=BODY):
    return {
        'a_ID': number,
        'b_作者': AUTHOR,
        'c_標題': TITLE,
        'd_日期': posted,
        'e_ip': ADDRESS,
        'f_內文': body,
        'g_推文': {
            '1': {
                '狀態': '推 ',
                '留言者': COMMENTER,
                '留言內容': COMMENT,
                '留言時間': f'{ADDRESS} 12/10 08:59',
            },
        },
        'h_推文總數': {'g': 1, 'b': 0, 'n': 0, 'all': 1},
    }


class QualityReportTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.data = self.root / 'data'
        self.data.mkdir()
        self.cache = self.root / 'watch_cache'
        self.cache.mkdir()

    def write_json(self, path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def test_coverage_and_file_failures(self):
        first = article(1, 'Thu Dec 10 08:59:59 2026')
        invalid = article(2, 'Thu Dec 32 08:30:00 2026')
        self.write_json(self.data / '20261210.json', [first, invalid])
        recovered = article(3, 'Sat Dec 12 09:00:00 2026', '短正文')
        truncated = '[\n' + json.dumps(recovered, ensure_ascii=False) + ',\n{"a_ID":'
        (self.data / '20261213.json').write_text(truncated, encoding='utf-8')
        self.write_json(self.data / '20261214.json', [])
        (self.data / '20261215.json').write_text(' \n\t ', encoding='utf-8')
        (self.data / '20261216.json').write_bytes(b'\xff\xfe')
        self.write_json(self.data / '20261301.json', [first])
        self.write_json(self.data / 'unrelated.json', [first])
        original_data = {path.name: path.read_bytes() for path in self.data.iterdir()}

        report = quality_report.build_report(self.root)

        self.assertEqual(report['files'], 5)
        self.assertEqual((report['start'], report['end']), ('2026-12-10', '2026-12-16'))
        self.assertEqual(report['calendar_days'], 7)
        self.assertEqual(report['missing_count'], 2)
        self.assertEqual(report['missing_dates'], ['2026-12-11', '2026-12-12'])
        self.assertEqual(report['observed_dates'], ['2026-12-10', '2026-12-13'])
        self.assertEqual(report['broken_files'], ['20261213.json', '20261216.json'])
        self.assertEqual(report['empty_files'], ['20261214.json', '20261215.json'])
        self.assertEqual(report['invalid_filenames'], ['20261301.json'])
        self.assertEqual(report['articles'], 3)
        self.assertEqual(report['comments'], 3)
        self.assertEqual(report['invalid_dates'], 1)
        self.assertEqual(report['last_run']['status'], 'missing')
        self.assertEqual({path.name: path.read_bytes() for path in self.data.iterdir()}, original_data)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_duplicate_bodies_ignore_formatting_and_exclude_short_text(self):
        # Keep punctuation the same while adding whitespace and a source URL.
        long_variant = BODY.replace('。', '。\n ') + 'https://example.invalid/synthetic'
        wrapped = (f'作者 {AUTHOR}\n標題 {TITLE}\n時間 Fri Dec 11 08:06:00 2026\n'
                   f'{BODY}\n※ 發信站: 測試資料, 來自: {ADDRESS}')
        self.write_json(self.data / '20261210.json', [
            article(1, 'Thu Dec 10 08:05:00 2026'),
            article(2, 'Thu Dec 10 08:06:00 2026', '重複但過短'),
        ])
        self.write_json(self.data / '20261211.json', [
            article(3, 'Fri Dec 11 08:05:00 2026', long_variant),
            article(4, 'Fri Dec 11 08:06:00 2026', wrapped),
            article(5, 'Fri Dec 11 08:07:00 2026', '重複但過短'),
        ])

        report = quality_report.build_report(self.root)

        self.assertEqual(report['duplicate_excess'], 2)
        self.assertEqual(len(report['duplicate_groups']), 1)
        group = report['duplicate_groups'][0]
        self.assertEqual(group['count'], 3)
        self.assertRegex(group['sha256'], r'^[0-9a-f]{64}$')

    def test_last_run_status_and_published_report_privacy(self):
        first = article(1, 'Thu Dec 10 08:59:59 2026')
        self.write_json(self.data / '20261210.json', [first])
        last_run = self.cache / 'last_run.json'
        self.write_json(last_run, [{'stage': 'quality_checks', 'result': 'ok'}])
        self.assertEqual(quality_report.build_report(self.root)['last_run']['status'], 'ok')
        last_run.write_text('[', encoding='utf-8')
        self.assertEqual(quality_report.build_report(self.root)['last_run']['status'], 'invalid')
        self.write_json(last_run, [{'result': 'ok'}])
        self.assertEqual(quality_report.build_report(self.root)['last_run']['status'], 'invalid')
        self.write_json(last_run, [
            {'stage': 'read_and_score', 'result': 'ok'},
            {'stage': f'fixture_stage_{AUTHOR}', 'result': f'fixture_error_{ADDRESS}'},
        ])
        original_run = last_run.read_bytes()

        completed = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(Path(quality_report.__file__)), '--root', str(self.root)],
            capture_output=True, check=True, encoding='utf-8',
        )

        report = json.loads((self.cache / 'quality_report.json').read_bytes())
        markdown = (self.cache / 'quality_report.md').read_text(encoding='utf-8')
        self.assertEqual(report['last_run'], {'status': 'failed', 'stages': 2, 'failed': 1})
        self.assertTrue(markdown.strip())
        self.assertEqual(last_run.read_bytes(), original_run)
        for output in (json.dumps(report, ensure_ascii=False), markdown, completed.stdout, completed.stderr):
            for private_value in (AUTHOR, COMMENTER, ADDRESS, TITLE, BODY, COMMENT):
                self.assertNotIn(private_value, output)


if __name__ == '__main__':
    unittest.main()

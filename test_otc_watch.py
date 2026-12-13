"""Offline regressions for TPEx monthly historical prices."""
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import requests

import stock_watch

from otc_watch import parse_otc, refresh_stock


MONTH = '202502'
CODE = '6488'
FIELDS = ['日 期', '成交張數', '成交仟元', '開盤', '最高', '最低', '收盤', '漲跌', '筆數']
EXPECTED = [1250.25, 2345000, 2987654000]


def otc_row(day='114/02/06', close='1,250.25'):
    return [day, '2,345', '2,987,654', '1245.00', '1255.00', '1240.00', close, '1.50', '456']


def otc_payload(*rows, month=MONTH):
    return {
        'stat': 'ok',
        'date': f'{month}01',
        'code': CODE,
        'tables': [{'date': f'{month}01', 'fields': FIELDS.copy(), 'data': list(rows)}],
    }


class OtcWatchTest(TestCase):
    def test_roc_date_quote_and_source_units(self):
        payload = otc_payload(otc_row(), otc_row('114/02/07', '--'))
        self.assertEqual(parse_otc(payload, MONTH, CODE), {'2025-02-06': EXPECTED})
        self.assertEqual(parse_otc(otc_payload(otc_row(close='--')), MONTH, CODE), {})

    def test_legacy_thousands_of_shares_header(self):
        month = '202402'
        payload = otc_payload(otc_row(day='113/02/29'), month=month)
        payload['tables'][0]['fields'][1] = '成交仟股'
        self.assertEqual(parse_otc(payload, month, CODE), {'2024-02-29': EXPECTED})

    def test_rejects_mismatched_response(self):
        for key, value in (('code', '5483'), ('date', '20250101'), ('stat', 'error')):
            with self.subTest(key=key):
                payload = otc_payload(otc_row())
                payload[key] = value
                with self.assertRaises(ValueError):
                    parse_otc(payload, MONTH, CODE)

    def test_rejects_invalid_trade_dates(self):
        for rows in (
            [otc_row('113/02/06')],
            [otc_row('114/01/06')],
            [otc_row('114/02/29')],
            [otc_row(), otc_row()],
            [otc_row(close='--'), otc_row()],
            [otc_row(), otc_row(close='--')],
        ):
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    parse_otc(otc_payload(*rows), MONTH, CODE)

    def test_rejects_missing_header_and_invalid_values(self):
        payload = otc_payload(otc_row())
        payload['tables'][0]['fields'].remove('收盤')
        with self.assertRaises(ValueError):
            parse_otc(payload, MONTH, CODE)

        for row in (otc_row()[:-1], otc_row() + ['extra']):
            with self.subTest(width=len(row)):
                with self.assertRaises(ValueError):
                    parse_otc(otc_payload(row), MONTH, CODE)

        for index, value in ((1, '1.2'), (2, '-8'), (6, 'nan'), (6, '0')):
            with self.subTest(index=index, value=value):
                row = otc_row()
                row[index] = value
                with self.assertRaises(ValueError):
                    parse_otc(otc_payload(row), MONTH, CODE)

    def test_cache_merge_preserves_prior_dates_and_source_metadata(self):
        earlier = [1234.0, 9000, 11000000]
        other_source = {'market': 'twse'}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / 'watch_cache'
            price_path = cache / 'prices' / f'{CODE}.json'
            price_path.parent.mkdir(parents=True)
            price_path.write_text(json.dumps({'2025-01-06': earlier}), encoding='utf-8')
            source_path = cache / 'price_sources.json'
            source_path.write_text(json.dumps({'2330': other_source}), encoding='utf-8')
            with (
                patch('otc_watch.report_day', return_value=date(2025, 3, 1)),
                patch('otc_watch.time.sleep'),
                patch('otc_watch.get', side_effect=[
                    otc_payload(otc_row()), requests.Timeout('synthetic timeout')
                ]),
            ):
                result = refresh_stock(CODE, months=['202501', MONTH], root=root)
            self.assertEqual(result['failed_months'], ['202501'])
            self.assertEqual(
                json.loads(price_path.read_bytes()),
                {'2025-01-06': earlier, '2025-02-06': EXPECTED},
            )
            sources = json.loads(source_path.read_bytes())
            self.assertEqual(sources['2330'], other_source)
            self.assertEqual(sources[CODE]['market'], 'tpex')
            self.assertEqual(sources[CODE]['completed_months'], [MONTH])
            self.assertEqual(sources[CODE]['volume_precision_shares'], 1000)
            self.assertEqual(sources[CODE]['amount_precision_twd'], 1000)
            self.assertIs(sources[CODE]['adjusted'], False)

    def test_stock_refresh_routes_tpex_to_otc_source(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / 'watch_cache'
            cache.mkdir()
            (cache / 'price_sources.json').write_text(
                json.dumps({CODE: {'market': 'tpex'}}), encoding='utf-8'
            )
            expected = {'code': CODE, 'dates': 1, 'failed_months': []}
            with (
                patch('stock_watch.CACHE', cache),
                patch('stock_watch.get') as twse_get,
                patch('otc_watch.refresh_stock', return_value=expected) as refresh_otc,
            ):
                self.assertEqual(stock_watch.refresh_stock(CODE), expected)
            refresh_otc.assert_called_once_with(CODE, root=root)
            twse_get.assert_not_called()

    def test_open_month_is_not_marked_complete(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            with patch('otc_watch.report_day',return_value=date(2025,2,20)),patch('otc_watch.time.sleep'),patch('otc_watch.get',return_value=otc_payload(otc_row())):
                refresh_stock(CODE,months=[MONTH],root=root)
            source=json.loads((root/'watch_cache'/'price_sources.json').read_bytes())[CODE]
            self.assertNotIn(MONTH,source['completed_months'])

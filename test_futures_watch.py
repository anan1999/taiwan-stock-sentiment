"""Offline regressions for TAIFEX TXF foreign-investor open interest."""
import csv
import io
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from futures_watch import parse_futures, update


DAY = date(2025, 2, 6)
HEADER = (
    '日期', '商品名稱', '身份別',
    '多方交易口數', '多方交易契約金額(千元)',
    '空方交易口數', '空方交易契約金額(千元)',
    '多空交易口數淨額', '多空交易契約金額淨額(千元)',
    '多方未平倉口數', '多方未平倉契約金額(千元)',
    '空方未平倉口數', '空方未平倉契約金額(千元)',
    '多空未平倉口數淨額', '多空未平倉契約金額淨額(千元)',
)
EXPECTED = {'long': 1200, 'short': 3400, 'net': -2200}


def futures_row(day=DAY, product='臺股期貨', identity='外資及陸資'):
    return [
        day.strftime('%Y/%m/%d'), product, identity,
        73, 730, 24, 240, 49, 490,
        1200, 12000, 3400, 34000, -2200, -22000,
    ]


def futures_csv(*rows, header=HEADER, encoding='cp950'):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\r\r\n')
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue().encode(encoding)


class FuturesWatchTest(TestCase):
    def test_selects_exact_product_and_identity_and_reads_open_interest(self):
        for encoding in ('cp950', 'utf-8-sig'):
            with self.subTest(encoding=encoding):
                raw = futures_csv(
                    futures_row(product='小型臺指期貨'),
                    futures_row(identity='自營商'),
                    futures_row(product='臺股期貨合計'),
                    futures_row(identity='外資及陸資合計'),
                    futures_row(),
                    encoding=encoding,
                )
                self.assertEqual(parse_futures(raw, DAY), EXPECTED)

    def test_rejects_missing_or_duplicate_target(self):
        for raw in (
            futures_csv(futures_row(product='小型臺指期貨'), futures_row(identity='自營商')),
            futures_csv(futures_row(), futures_row()),
            futures_csv(futures_row(day=date(2025, 2, 5))),
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    parse_futures(raw, DAY)

    def test_rejects_invalid_open_interest(self):
        for index, value in ((9, '-1'), (11, 'nan'), (13, '2200')):
            with self.subTest(index=index, value=value):
                row = futures_row()
                row[index] = value
                with self.assertRaises(ValueError):
                    parse_futures(futures_csv(row), DAY)

    def test_rejects_missing_header_field(self):
        row = futures_row()
        self.assertEqual(HEADER[13], '多空未平倉口數淨額')
        with self.assertRaises(ValueError):
            parse_futures(futures_csv(row[:13] + row[14:], header=HEADER[:13] + HEADER[14:]), DAY)

    def test_updates_one_date_and_preserves_existing_cache_on_failure(self):
        earlier = {'long': 1, 'short': 2, 'net': -1}
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'futures.json'
            path.write_text(json.dumps({'2025-02-05': earlier}), encoding='utf-8')
            response = Mock(content=futures_csv(futures_row()))
            with patch('futures_watch.PATH', path), patch('futures_watch.requests.get') as get:
                get.return_value = response
                update([DAY])
                get.side_effect = requests.Timeout('synthetic timeout')
                update([date(2025, 2, 7)])
            self.assertEqual(
                json.loads(path.read_bytes()),
                {'2025-02-05': earlier, '2025-02-06': EXPECTED},
            )

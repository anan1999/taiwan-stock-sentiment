"""Offline tests for paired Taiwan exchange TXO and TX closes."""
import csv
import hashlib
import io
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call

import requests

from option_skew import load, parse_futures, parse_options, update


TAIPEI = timezone(timedelta(hours=8))
DAY = date(2026, 12, 11)
OPTION_HEADER = (
    '交易日期', '契約', '到期月份(週別)', '履約價', '買賣權', '開盤價', '最高價', '最低價',
    '收盤價', '成交量', '結算價', '未沖銷契約數', '最後最佳買價', '最後最佳賣價', '歷史最高價',
    '歷史最低價', '是否因訊息面暫停交易', '交易時段', '漲跌價', '漲跌%', '契約到期日',
)
FUTURE_HEADER = (
    '交易日期', '契約', '到期月份(週別)', '開盤價', '最高價', '最低價', '收盤價', '漲跌價', '漲跌%',
    '成交量', '結算價', '未沖銷契約數', '最後最佳買價', '最後最佳賣價', '歷史最高價',
    '歷史最低價', '是否因訊息面暫停交易', '交易時段', '價差對單式委託成交量',
)


def option_row(*, day=DAY, session='一般', commodity='TXO', month='202612', expiry='20261216',
               strike='20400', kind='買權', bid='85', ask='86', volume='2345', oi='1234'):
    return [
        day.strftime('%Y/%m/%d'), commodity, month, strike, kind,
        30, 80, 29, 74, volume, 70, oi, bid, ask, 100, 20, '否', session, 30, '5%', expiry,
    ]


def future_row(*, day=DAY, session='一般', commodity='TX', month='202612', bid='20000',
               ask='20001', volume='34000', oi='89000'):
    return [
        day.strftime('%Y/%m/%d'), commodity, month,
        19000, 21000, 18500, 19900, 10, '2%', volume, 19980, oi, bid, ask,
        21000, 18000, '否', session, 20,
    ]


def csv_bytes(header, *rows, encoding='cp950', header_trailing=0, row_trailing=0):
    output = io.StringIO(newline='')
    writer = csv.writer(output, lineterminator='\r\r\n')
    writer.writerow(list(header) + [''] * header_trailing)
    writer.writerows(row + [''] * row_trailing for row in rows)
    return output.getvalue().encode(encoding)


class TaifexSkewParserTest(TestCase):
    def test_options_parse_only_monthly_txo_regular_session_and_use_quote_fields(self):
        for encoding in ('cp950', 'utf-8-sig'):
            with self.subTest(encoding=encoding):
                raw = csv_bytes(
                    OPTION_HEADER, option_row(session='盤後', bid='800'),
                    option_row(month='202612W2', expiry='20261209'),
                    option_row(commodity='TEO'), option_row(month='202612  ', strike='20400.0000'),
                    encoding=encoding, header_trailing=1,
                )

                [row] = parse_options(raw, DAY)
                self.assertEqual(row['day'], DAY.isoformat())
                self.assertEqual(row['month'], '202612')
                self.assertEqual(row['expiry'], '2026-12-16')
                self.assertEqual(row['kind'], 'C')
                self.assertEqual(row['strike'], 20400)
                self.assertEqual((row['bid'], row['ask']), (85, 86))
                self.assertEqual((row['volume'], row['open_interest']), (2345, 1234))

    def test_futures_parse_only_monthly_tx_regular_session_and_use_quote_fields(self):
        for encoding in ('cp950', 'utf-8-sig'):
            with self.subTest(encoding=encoding):
                raw = csv_bytes(
                    FUTURE_HEADER, future_row(session='盤後', bid='20200'),
                    future_row(month='202612/202701'), future_row(commodity='MTX'),
                    future_row(month='202612  '), encoding=encoding, row_trailing=1,
                )

                [row] = parse_futures(raw, DAY.isoformat())
                self.assertEqual(row['day'], DAY.isoformat())
                self.assertEqual(row['month'], '202612')
                self.assertIsNone(row.get('expiry'))
                self.assertEqual((row['bid'], row['ask']), (20000, 20001))
                self.assertEqual((row['volume'], row['open_interest']), (34000, 89000))

    def test_missing_quotes_and_liquidity_remain_unknown(self):
        [row] = parse_options(
            csv_bytes(OPTION_HEADER, option_row(bid='-', ask='', volume='-', oi='')), DAY,
        )
        for field in ('bid', 'ask', 'volume', 'open_interest'):
            self.assertIsNone(row[field])

    def test_duplicate_or_wrong_day_contracts_make_entire_response_unusable(self):
        for parse, header, fixture in (
            (parse_options, OPTION_HEADER, option_row), (parse_futures, FUTURE_HEADER, future_row),
        ):
            for invalid_row in (fixture(), fixture(day=DAY - timedelta(days=1))):
                with self.subTest(parser=parse.__name__, row=invalid_row):
                    with self.assertRaises(ValueError):
                        parse(csv_bytes(header, fixture(), invalid_row), DAY)

    def test_missing_expiry_column_and_wrong_expiry_month_fail(self):
        with self.assertRaises(ValueError):
            parse_options(csv_bytes(OPTION_HEADER[:-1], option_row()[:-1]), DAY)
        with self.assertRaises(ValueError):
            parse_options(csv_bytes(OPTION_HEADER, option_row(expiry='20270120')), DAY)

    def test_malformed_rows_do_not_silently_reduce_the_chain(self):
        for parse, header, row in (
            (parse_options, OPTION_HEADER, option_row(kind='賣權')),
            (parse_futures, FUTURE_HEADER, future_row(month='202701')),
        ):
            for invalid_row in (row[:-1], row + ['nonblank overflow']):
                with self.subTest(parser=parse.__name__, width=len(invalid_row)):
                    with self.assertRaises(ValueError):
                        parse(csv_bytes(header, invalid_row), DAY)

    def test_invalid_numeric_tokens_are_not_treated_as_missing_values(self):
        for changes in ({'bid': 'nan'}, {'ask': '1,2'}, {'oi': '1.5'}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    parse_options(csv_bytes(OPTION_HEADER, option_row(**changes)), DAY)


class OptionSkewCacheTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / 'watch_cache'
        self.cache.mkdir()
        self.skew_cache = self.cache / 'option_skew'
        self.now = datetime(2026, 12, 11, 16, tzinfo=TAIPEI)
        self.sleep = Mock()

    def calendar(self, *dates):
        month = self.cache / '202612.json'
        month.write_text(
            json.dumps({day.isoformat(): [20000, 1000, 100] for day in dates}),
            encoding='utf-8',
        )

    def path(self, day):
        return self.skew_cache / f'{day.isoformat()}.json'

    @staticmethod
    def fetch(commodity, day):
        day = date.fromisoformat(day)
        if commodity == 'TXO':
            return csv_bytes(OPTION_HEADER, option_row(day=day))
        if commodity == 'TX':
            return csv_bytes(FUTURE_HEADER, future_row(day=day))
        raise AssertionError(f'Unexpected commodity {commodity!r}')

    def refresh(self, get=None, *, now=None, max_days=2):
        return update(
            self.root, max_days=max_days, now=now or self.now,
            get=get if get is not None else self.fetch, sleep=self.sleep,
        )

    def test_bounds_work_and_excludes_incomplete_and_future_calendar_dates(self):
        yesterday = DAY - timedelta(days=1)
        two_days_ago = DAY - timedelta(days=2)
        self.calendar(DAY + timedelta(days=3), DAY, yesterday, two_days_ago, DAY - timedelta(days=3))
        get = Mock(side_effect=self.fetch)

        summary = self.refresh(get, now=self.now - timedelta(minutes=1))

        self.assertEqual(get.call_count, 4)
        self.assertEqual(get.call_args_list, [
            call('TXO', yesterday.isoformat()), call('TX', yesterday.isoformat()),
            call('TXO', two_days_ago.isoformat()), call('TX', two_days_ago.isoformat()),
        ])
        self.assertEqual(self.sleep.call_count, 3)
        for pause in self.sleep.call_args_list:
            self.assertGreaterEqual(pause.args[0], 1)
        self.assertEqual(set(summary['days']), {yesterday.isoformat(), two_days_ago.isoformat()})
        self.assertEqual(summary['coverage']['market_days'], 3)
        self.assertEqual(summary['coverage']['cached_days'], 2)
        self.assertEqual(summary['coverage']['missing_days'], 1)
        self.assertFalse(self.path(DAY).exists())
        self.assertFalse(self.path(DAY + timedelta(days=3)).exists())

    def test_complete_source_pair_without_enough_quotes_stays_cached(self):
        self.calendar(DAY)
        get = Mock(side_effect=self.fetch)

        first = self.refresh(get)
        second = self.refresh(get)
        local = load(self.root, now=self.now)

        self.assertEqual(get.call_count, 2)
        self.assertIsNotNone(first['days'][DAY.isoformat()]['fetched_at'])
        self.assertEqual(first['days'], second['days'])
        self.assertEqual(first['days'], local['days'])
        self.assertEqual(local['days'][DAY.isoformat()]['status'], 'insufficient')
        self.assertIsNone(local['days'][DAY.isoformat()]['skew_pp'])
        self.assertTrue(self.path(DAY).is_file())
        self.assertEqual(local['coverage']['insufficient_days'], 1)
        self.assertEqual(local['coverage']['ok_days'], 0)

    def test_round_trip_official_quote_fields_into_skew(self):
        self.calendar(DAY)
        # Independent Black–76 synthetic prices for annualized C=20%, P=30%.
        options = csv_bytes(
            OPTION_HEADER,
            option_row(kind='買權', strike='20250', bid='88.2700', ask='89.2700'),
            option_row(kind='買權', strike='20350', bid='62.36', ask='63.36'),
            option_row(kind='賣權', strike='19350', bid='63.54', ask='64.54'),
            option_row(kind='賣權', strike='19650', bid='136.16', ask='137.16'),
        )
        get = Mock(side_effect=[options, self.fetch('TX', DAY.isoformat())])

        self.refresh(get)
        fresh = load(self.root, now=self.now)

        self.assertEqual(fresh['coverage']['ok_days'], 1)
        report = fresh['days'][DAY.isoformat()]
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['contract'], '202612')
        self.assertEqual(report['forward'], 20000.5)
        self.assertAlmostEqual(report['call_iv25'], 0.20, places=4)
        self.assertAlmostEqual(report['put_iv25'], 0.30, places=4)
        self.assertAlmostEqual(report['skew_pp'], 10, places=2)

    def test_failed_half_pair_leaves_prior_complete_day_and_allows_retry(self):
        yesterday = DAY - timedelta(days=1)
        self.calendar(yesterday)
        self.refresh()
        previous = self.path(yesterday).read_bytes()
        self.calendar(yesterday, DAY)
        get = Mock(side_effect=[
            self.fetch('TXO', DAY.isoformat()), requests.Timeout('private fixture body'),
        ])

        summary = self.refresh(get)

        self.assertEqual(get.call_count, 2)
        self.assertFalse(self.path(DAY).exists())
        self.assertEqual(self.path(yesterday).read_bytes(), previous)
        self.assertEqual(set(summary['days']), {yesterday.isoformat()})
        self.assertNotIn('private fixture body', json.dumps(summary))
        get = Mock(side_effect=self.fetch)
        recovered = self.refresh(get)

        self.assertEqual(get.call_args_list, [call('TXO', DAY.isoformat()), call('TX', DAY.isoformat())])
        self.assertEqual(set(recovered['days']), {yesterday.isoformat(), DAY.isoformat()})
        self.assertEqual(self.path(yesterday).read_bytes(), previous)

    def test_tampered_cache_is_hidden_and_does_not_return_unknown_fields(self):
        self.calendar(DAY)
        self.refresh()
        saved = json.loads(self.path(DAY).read_bytes())
        saved['options'][0]['private_field'] = 'private fixture body'
        # Update the digest so the test exercises field validation.
        del saved['sha256']['record']
        canonical = json.dumps(saved, sort_keys=True, allow_nan=False, separators=(',', ':'))
        saved['sha256']['record'] = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
        self.path(DAY).write_text(json.dumps(saved), encoding='utf-8')

        summary = load(self.root, now=self.now)

        self.assertNotIn(DAY.isoformat(), summary['days'])
        self.assertEqual(summary['source']['error'], 'InvalidCache')
        self.assertEqual(summary['coverage']['invalid_days'], 1)
        self.assertNotIn('private fixture body', json.dumps(summary))

"""Offline checks using synthetic rows in the exchange reports' observed layouts."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import requests

from corporate_actions import load, parse_detail, parse_report, refresh


START = '2024-09-01'
END = '2024-09-30'
DAY = '2024-09-02'
CODE = '9876'
TAIPEI = timezone(timedelta(hours=8))
NOW = datetime(2024, 10, 2, 17, tzinfo=TAIPEI)
TWSE_FIELDS = [
    '資料日期', '股票代號', '股票名稱', '除權息前收盤價', '除權息參考價', '權值+息值',
    '權/息', '漲停價格', '跌停價格', '開盤競價基準', '減除股利參考價', '詳細資料',
    '最近一次申報資料 季別/日期', '最近一次申報每股 (單位)淨值',
    '最近一次申報每股 (單位)盈餘',
]
TWSE_DETAIL_FIELDS = [
    '股票代號', '股票名稱', '(每股配發現金股利)除息', '(增資配股) 除權',
    'A. 按普通股股東持股比例每千股無償配股', 'B. 員工紅利轉增資', 'C. (有償) 現金增資',
    '每股認購金額', 'a. 公開承銷', 'b. 員工認購', ' c. 原股東認購', '按股東持股比例每千股認購',
]
TPEX_FIELDS = [
    '除權息日期', '代號', '名稱', '除權息前收盤價', '除權息參考價', '權值', '息值',
    '權值+息值', '權/息', '漲停價', '跌停價', '開始交易基準價', '減除股利參考價',
    '現金股利', '每仟股無償配股', '現金增資股數', '現金增資認購價', '公開承銷股數',
    '員工認購股數', '原股東認購股數', '按持股比例仟股認購',
]
TWSE_REDUCTION_FIELDS = [
    '恢復買賣日期', '股票代號', '名稱', '停止買賣前收盤價格', '恢復買賣參考價',
    '漲停價格', '跌停價格', '開盤競價基準', '除權參考價', '減資原因', '詳細資料',
]
TWSE_REDUCTION_DETAIL_FIELDS = [
    '股票代號：', '股票名稱：', '停止買賣日期：', '每壹仟股換發新股票：', '每股退還股款：',
    '原股每股配發現金股利：', '減資並(有償)現金增資：', '每股認購金額：', 'a. 公開承銷：',
    'b. 員工認購：', 'c. 原股東認購：', '按股東持股比例每千股認購：',
]
TWSE_PAR_FIELDS = [
    '恢復買賣日期', '股票代號', '名稱', '停止買賣前收盤價格', '恢復買賣參考價',
    '漲停價格', '跌停價格', '開盤競價基準', '詳細資料',
]
TWSE_SPLIT_FIELDS = [
    '恢復買賣日期', 'ETF代號', '名稱', '分割(反分割)', '停止買賣前收盤價格',
    '恢復買賣參考價', '漲停價格', '跌停價格', '開盤競價基準',
]
TPEX_REDUCTION_FIELDS = [
    '恢復買賣日期', '股票代號', '名稱', '最後交易日之收盤價格', '減資恢復買賣開始日參考價格',
    '漲停價格', '跌停價格', '開始交易基準價', '除權參考價', '減資原因', '詳細資料',
]
TPEX_CHANGE_FIELDS = [
    '恢復買賣日期', '證券代號', '證券名稱', '最後交易日之收盤價格', '恢復買賣開始參考價',
    '漲停價格', '跌停價格', '開始交易基準價', '詳細資料',
]


def twse_table(fields, start, end, rows=()):
    span = {'startDate': start.replace('-', ''), 'endDate': end.replace('-', '')}
    if fields == TWSE_PAR_FIELDS:
        span = {'params': span}
    elif fields != TWSE_SPLIT_FIELDS:
        span['strDate'] = span.pop('startDate')
    return {'stat': 'OK', 'fields': list(fields), 'data': list(rows), **span}


def tpex_table(fields, start, end, rows=()):
    span = start.replace('-', '') + '~' + end.replace('-', '')
    return {'stat': 'ok', 'date': span, 'tables': [
        {'fields': list(fields), 'data': list(rows), 'totalCount': len(rows)},
    ]}


def twse_dividends():
    return twse_table(TWSE_FIELDS, START, END, [[
        '113年09月02日', CODE, '合成公司', '64.60', '63.10', '1.500000', '息', '69.40',
        '56.80', '63.10', '63.10', f'{CODE},20240902', '', '', '',
    ]])


def twse_detail():
    return {
        'stat': 'ok', 'fields': list(TWSE_DETAIL_FIELDS),
        'data': [[
            CODE + '  ', '合成公司  ', '1.5 元／股', '', '0 股', '0 股', '0 股', '0 元／股',
            '0 股', '0 股', '0 股', '0.00000000 股',
        ]],
    }


def tpex_dividends():
    return tpex_table(TPEX_FIELDS, START, END, [[
        '113/09/02', CODE, '合成公司', '39.50', '37.32', '0.932927', '1.250000',
        '2.182927', '除權息', '41.05', '33.60', '37.30', '37.32', '1.25000000',
        '25.00000000', '0', '0.00', '0', '0', '0', '0.00000000',
    ]])


def twse_event():
    event, = parse_report('twse_dividends', twse_dividends(), START, END)
    return event


def twse_reduction():
    return twse_table(TWSE_REDUCTION_FIELDS, START, END, [[
        '113/09/02', CODE, '合成公司', '40.15', '41.73', '45.90', '37.60', '41.75', '--',
        '退還股款', f'{CODE}  ,20240822',
    ]])


def twse_reduction_detail():
    return {
        'stat': 'OK', 'fields': list(TWSE_REDUCTION_DETAIL_FIELDS),
        'data': [[CODE + '  ', '合成公司', '113/08/23', '950.00000000 股', '0.500000 元/股',
                  '0 元/股', '0 股', '0 元/股', '0 股', '0 股', '0 股', '0 股']],
    }


REPORTS = {
    'TWT49U': TWSE_FIELDS,
    'TWTAUU': TWSE_REDUCTION_FIELDS,
    'TWTB8U': TWSE_PAR_FIELDS,
    'TWTCAU': TWSE_SPLIT_FIELDS,
    'exDailyQ': TPEX_FIELDS,
    'revivt': TPEX_REDUCTION_FIELDS,
    'pvChgRslt': TPEX_CHANGE_FIELDS,
    'etfSplitRslt': TPEX_CHANGE_FIELDS,
    'etfRvsRslt': TPEX_CHANGE_FIELDS,
}


def iso_parameter(text):
    compact = text.replace('/', '').replace('-', '')
    return f'{compact[:4]}-{compact[4:6]}-{compact[6:]}'


def synthetic_exchange(url, params):
    endpoint = urlsplit(url).path.rsplit('/', 1)[-1]
    if endpoint == 'TWT49UDetail':
        if params['STK_NO'] != CODE or params['T1'] != '20240902':
            raise ValueError('Unexpected detail identity')
        return twse_detail()
    start = iso_parameter(params['startDate'])
    end = iso_parameter(params['endDate'])
    if endpoint == 'TWT49U':
        rows = twse_dividends()['data'] if start <= DAY <= end else []
        return twse_table(REPORTS[endpoint], start, end, rows)
    if urlsplit(url).hostname == 'www.twse.com.tw':
        return twse_table(REPORTS[endpoint], start, end)
    return tpex_table(REPORTS[endpoint], start, end)


def local_quotes(root, prices=None, source=True):
    directory = root / 'watch_cache'
    (directory / 'prices').mkdir(parents=True)
    if prices is None:
        prices = {'2024-08-30': [64.6, 10, 100], DAY: [64, 20, 120],
                  '2024-09-03': [63, 10, 130]}
    (directory / 'prices' / f'{CODE}.json').write_text(json.dumps(prices), encoding='utf-8')
    if source:
        (directory / 'price_sources.json').write_text(
            json.dumps({CODE: {'market': 'twse', 'adjusted': False}}), encoding='utf-8',
        )


def local_membership(root, value, board='twse'):
    folder = root / 'watch_cache' / 'lens'
    folder.mkdir(exist_ok=True)
    payload = {'source_dates': ['1131002'], 'codes': {CODE: value}}
    (folder / f'{board}.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')


class ReportParserTests(TestCase):
    def assertFields(self, event, expected):
        for key, value in expected.items():
            self.assertEqual(event[key], value, key)

    def test_twse_list_and_detail_bind_the_trade_date_and_cash_entitlement(self):
        summary = twse_event()
        self.assertFields(summary, {
            'day': DAY, 'code': CODE, 'board': 'twse', 'kind': 'dividends',
            'pre_close': 64.60, 'reference': 63.10, 'source': 'twse_dividends',
        })
        event = parse_detail(summary, twse_detail())
        self.assertFields(event, {'cash': 1.5, 'shares': 1, 'unsupported_reason': None})

    def test_tpex_uses_cash_and_shares_per_old_share_from_entitlement_columns(self):
        event, = parse_report('tpex_dividends', tpex_dividends(), START, END)
        self.assertFields(event, {
            'day': DAY, 'code': CODE, 'board': 'tpex', 'kind': 'dividends', 'pre_close': 39.5,
            'reference': 37.32, 'cash': 1.25, 'shares': 1.025, 'unsupported_reason': None,
            'source': 'tpex_dividends',
        })

    def test_twse_requires_requested_period_and_exact_columns_on_every_row(self):
        cases = (
            ('stat', 'error'), ('strDate', '20240902'), ('endDate', '20240929'),
            ('fields', TWSE_FIELDS[:-1]), ('fields', [*TWSE_FIELDS, '額外欄位']),
            ('fields', [TWSE_FIELDS[1], TWSE_FIELDS[0], *TWSE_FIELDS[2:]]),
            ('data', [twse_dividends()['data'][0][:-1]]),
            ('data', [twse_dividends()['data'][0], ['unexpected']]),
        )
        for key, value in cases:
            with self.subTest(key=key, value=value):
                payload = twse_dividends()
                payload[key] = value
                with self.assertRaises(ValueError):
                    parse_report('twse_dividends', payload, START, END)

    def test_tpex_requires_requested_period_and_consistent_table_metadata(self):
        wrong_span = tpex_dividends()
        wrong_span['date'] = '20240801~20240930'
        wrong_count = tpex_dividends()
        wrong_count['tables'][0]['totalCount'] = 2
        wrong_field = tpex_dividends()
        wrong_field['tables'][0]['fields'][13] = '權值'
        for payload in (wrong_span, wrong_count, wrong_field):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    parse_report('tpex_dividends', payload, START, END)

    def test_malformed_values_and_duplicate_events_do_not_pass_as_coverage(self):
        original = twse_dividends()['data'][0]
        cases = (
            (0, '113年09月31日'), (0, '113年10月01日'), (1, 'ABC'),
            (3, 'nan'), (3, '18,3.0'), (3, True), (4, '0'),
            (11, '9877,20240902'), (11, '9876,20240903'),
        )
        for column, value in cases:
            with self.subTest(column=column, value=value):
                payload = twse_dividends()
                payload['data'][0][column] = value
                with self.assertRaises(ValueError):
                    parse_report('twse_dividends', payload, START, END)
        for duplicate in (deepcopy(original), [*original[:4], '62.10', *original[5:]]):
            with self.subTest(duplicate=duplicate):
                payload = twse_dividends()
                payload['data'].append(duplicate)
                with self.assertRaises(ValueError):
                    parse_report('twse_dividends', payload, START, END)

    def test_twse_detail_rejects_wrong_security_status_and_partial_rows(self):
        for key, value in (
            ('stat', 'error'), ('fields', TWSE_DETAIL_FIELDS[:-1]),
            ('data', [twse_detail()['data'][0][:-1]]),
            ('data', [['9877', *twse_detail()['data'][0][1:]]]),
            ('data', [twse_detail()['data'][0], twse_detail()['data'][0]]),
        ):
            with self.subTest(key=key, value=value):
                payload = twse_detail()
                payload[key] = value
                with self.assertRaises(ValueError):
                    parse_detail(twse_event(), payload)

    def test_twse_stock_dividend_uses_the_labeled_free_shares(self):
        source = twse_dividends()
        row = source['data'][0]
        row[3:7] = ['100.00', '80.00', '20.000000', '權息']
        row[9:11] = ['80.00', '80.00']
        event, = parse_report('twse_dividends', source, START, END)
        detail = twse_detail()
        detail['data'][0][2] = '4.00 元／股'
        detail['data'][0][4] = '200 股'
        result = parse_detail(event, detail)
        self.assertFields(result, {'cash': 4, 'shares': 1.2, 'unsupported_reason': None})

        detail['data'][0][4] = '20 股'
        with self.assertRaises(ValueError):
            parse_detail(event, detail)

    def test_twse_mixed_distribution_tolerates_observed_reference_precision(self):
        source = twse_dividends()
        source['data'][0][3:7] = ['34.50', '33.63', '0.864153', '權息']
        event, = parse_report('twse_dividends', source, START, END)
        detail = twse_detail()
        detail['data'][0][2] = '0.11009 元／股'
        detail['data'][0][4] = '22.4 股'
        result = parse_detail(event, detail)
        self.assertFields(result, {'cash': 0.11009, 'shares': 1.0224, 'unsupported_reason': None})

    def test_rights_and_employee_allocations_remain_explicitly_unsupported(self):
        for column, value in ((5, '100 股'), (6, '100 股'), (11, '25 股')):
            with self.subTest(twse_column=column):
                detail = twse_detail()
                detail['data'][0][column] = value
                event = parse_detail(twse_event(), detail)
                self.assertTrue(event['unsupported_reason'])
        for column, value in ((15, '100'), (18, '100'), (20, '25')):
            with self.subTest(tpex_column=column):
                source = tpex_dividends()
                source['tables'][0]['data'][0][column] = value
                event, = parse_report('tpex_dividends', source, START, END)
                self.assertTrue(event['unsupported_reason'])

    def test_verified_empty_span_requires_range_echo_and_schema(self):
        for feed, source in (
            ('twse_dividends', twse_table(TWSE_FIELDS, START, END)),
            ('tpex_dividends', tpex_table(TPEX_FIELDS, START, END)),
        ):
            with self.subTest(feed=feed):
                self.assertEqual(parse_report(feed, source, START, END), [])
                with self.assertRaises(ValueError):
                    parse_report(feed, {'stat': '查無資料'}, START, END)

    def test_return_of_capital_uses_twse_replacement_shares_and_cash_per_old_share(self):
        summary, = parse_report('twse_reduction', twse_reduction(), START, END)
        event = parse_detail(summary, twse_reduction_detail())
        self.assertFields(event, {
            'code': CODE, 'day': DAY, 'kind': 'reduction', 'board': 'twse',
            'pre_close': 40.15, 'reference': 41.73, 'cash': 0.5, 'shares': 0.95,
            'unsupported_reason': None,
        })

    def test_spinoff_reduction_does_not_use_only_the_original_stock(self):
        source = twse_reduction()
        source['data'][0][9] = '分割減資'
        event, = parse_report('twse_reduction', source, START, END)
        self.assertFields(event, {'cash': None, 'shares': None, 'unsupported_reason': 'complex_reduction'})

    def test_loss_offset_with_a_cash_distribution_is_not_a_simple_reduction(self):
        source = twse_reduction()
        source['data'][0][9] = '彌補虧損'
        summary, = parse_report('twse_reduction', source, START, END)
        detail = twse_reduction_detail()
        row = detail['data'][0]
        row[4], row[5] = row[5], row[4]
        event = parse_detail(summary, detail)
        self.assertFields(event, {'cash': None, 'shares': None, 'unsupported_reason': 'complex_reduction'})

    def test_return_of_capital_uses_tpex_labeled_detail_and_checks_identity(self):
        def detail(code=CODE):
            return (
                f'<table><tr><th>股票代號/股票名稱:</th><td>{code}&nbsp/&nbsp合成公司</td></tr>'
                '<tr><th>停止買賣日期:</th><td>113/09/19</td></tr>'
                '<tr><th>恢復買賣日期:</th><td>113/09/30</td></tr>'
                '<tr><th>每壹仟股換發新股票:</th><td>800.00000000&nbsp股</td></tr>'
                '<tr><th>每股退還股款:</th><td>2.00000000&nbsp元/股</td></tr>'
                '<tr><th>現金增資總股數:</th><td>NA</td></tr>'
                '<tr><th>現金增資認購價:</th><td>NA</td></tr>'
                '<tr><th>現金增資配股率:</th><td>NA</td></tr></table>'
            )

        row = ['1130930', CODE, '合成公司', '54.20', '65.25', '71.70', '58.80',
               '65.30', '0.00', '現金減資', detail()]
        source = tpex_table(TPEX_REDUCTION_FIELDS, START, END, [row])
        event, = parse_report('tpex_reduction', source, START, END)
        self.assertFields(event, {
            'code': CODE, 'day': END, 'kind': 'reduction', 'board': 'tpex',
            'pre_close': 54.2, 'reference': 65.25, 'cash': 2, 'shares': 0.8,
            'unsupported_reason': None,
        })
        row[9] = '分割減資'
        row[-1] = detail().replace('2.00000000&nbsp元/股', '0.00000000&nbsp元/股')
        blocked, = parse_report('tpex_reduction', source, START, END)
        self.assertFields(blocked, {'cash': None, 'shares': None, 'unsupported_reason': 'complex_reduction'})
        row[9] = '現金減資'
        row[-1] = detail('9877')
        with self.assertRaises(ValueError):
            parse_report('tpex_reduction', source, START, END)

    def test_price_references_do_not_establish_par_value_or_share_split_ratios(self):
        cases = (
            ('twse_par_value', TWSE_PAR_FIELDS, [
                '113/09/02', CODE, '合成公司', '885.00', '88.50', '97.30', '79.70', '88.50',
                f'{CODE},20240822,20240902',
            ], 'par_value'),
            ('twse_etf_split', TWSE_SPLIT_FIELDS, [
                '113/09/02', '00999R', '合成ETF', '反分割', '2.04', '12.23', '13.45', '11.01', '12.23',
            ], 'etf_split'),
            ('twse_etf_split', TWSE_SPLIT_FIELDS, [
                '113/09/02', '00999R', '合成ETF', '', '2.04', '12.23', '13.45', '11.01', '12.23',
            ], 'etf_split'),
        )
        for feed, fields, row, kind in cases:
            with self.subTest(feed=feed):
                event, = parse_report(feed, twse_table(fields, START, END, [row]), START, END)
                self.assertFields(event, {'day': DAY, 'kind': kind, 'unsupported_reason': 'ratio_unverified'})

    def test_tpex_par_value_uses_an_explicit_cross_checked_ratio(self):
        popup = (
            f'<table><tr><th>證券代號/證券名稱:</th><td>{CODE}&nbsp/&nbsp合成公司</td></tr>'
            '<tr><th>停止買賣日期:</th><td>113/09/19</td></tr>'
            '<tr><th>恢復買賣日期:</th><td>113/09/30</td></tr>'
            '<tr><th>變更股票面額換股率:</th><td>20.00000000</td></tr>'
            '<tr><th>變更前股票面額:</th><td>10.00</td></tr>'
            '<tr><th>變更後股票面額:</th><td>0.50</td></tr></table>'
        )
        row = ['1130930', CODE, '合成公司', '1390.00', '69.50', '76.40', '62.60', '69.50', popup]
        payload = tpex_table(TPEX_CHANGE_FIELDS, START, END, [row])
        event, = parse_report('tpex_par_value', payload, START, END)
        self.assertFields(event, {'day': END, 'kind': 'par_value', 'shares': 20, 'cash': 0,
                                  'unsupported_reason': None})
        row[-1] = popup.replace('20.00000000', '2.00000000')
        with self.assertRaises(ValueError):
            parse_report('tpex_par_value', payload, START, END)


class ActionCacheTests(TestCase):
    def test_issuer_fallback_requires_a_valid_lens_industry(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root, source=False)
            for value in (True, [1], '', ' ', 'bad'):
                with self.subTest(value=value):
                    local_membership(root, value)
                    fetch = Mock()
                    state = refresh(root, now=NOW, codes=[CODE], fetcher=fetch)
                    self.assertIsNone(state['codes'][CODE]['board'])
                    self.assertIn('unknown_board', state['codes'][CODE]['missing'])
                    fetch.assert_not_called()
            for value in ('24', '半導體業'):
                with self.subTest(value=value):
                    local_membership(root, value)
                    self.assertEqual(load(root, now=NOW, codes=[CODE])['codes'][CODE]['board'], 'twse')
            local_membership(root, True, board='tpex')
            conflicted = load(root, now=NOW, codes=[CODE])['codes'][CODE]
            self.assertIsNone(conflicted['board'])
            self.assertIn('unknown_board', conflicted['missing'])

    def test_explicit_price_metadata_must_confirm_unadjusted_quotes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root, source=False)
            local_membership(root, '24')
            metadata = root / 'watch_cache' / 'price_sources.json'
            for entry in ({'market': 'twse'}, {'market': 'twse', 'adjusted': True}):
                with self.subTest(entry=entry):
                    metadata.write_text(json.dumps({CODE: entry}), encoding='utf-8')
                    fetch = Mock()
                    state = refresh(root, now=NOW, codes=[CODE], fetcher=fetch)
                    self.assertIsNone(state['codes'][CODE]['board'])
                    self.assertIn('unknown_board', state['codes'][CODE]['missing'])
                    fetch.assert_not_called()

    def test_cache_requires_both_exchanges_and_every_required_report(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root)
            fetch = Mock(side_effect=synthetic_exchange)
            partial = refresh(root, codes=[CODE], max_requests=1, now=NOW, fetcher=fetch, sleep=Mock())
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(partial['requests'], 1)
            self.assertFalse(partial['codes'][CODE]['complete'])
            self.assertTrue(partial['codes'][CODE]['missing'])
            first_calls = list(fetch.call_args_list)

            fetch.reset_mock()
            verified = refresh(root, codes=[CODE], max_requests=30, now=NOW, fetcher=fetch, sleep=Mock())
            code = verified['codes'][CODE]
            self.assertTrue(code['complete'], code)
            self.assertEqual(code['missing'], [])
            self.assertEqual(code['start'], '2024-08-30')
            self.assertEqual(code['end'], '2024-09-03')
            event, = code['events']
            self.assertEqual((event['day'], event['cash'], event['shares']), (DAY, 1.5, 1))
            endpoints = {urlsplit(call.args[0]).path.rsplit('/', 1)[-1]
                         for call in [*first_calls, *fetch.call_args_list]}
            self.assertEqual(endpoints, set(REPORTS) | {'TWT49UDetail'})
            with patch('corporate_actions.requests.get') as get:
                self.assertEqual(load(root, now=NOW, codes=[CODE])['codes'][CODE], code)
                get.assert_not_called()

    def test_earlier_clock_withholds_newer_cache_and_cannot_downgrade_reports(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root)
            fresh = refresh(root, codes=[CODE], max_requests=30, now=NOW,
                            fetcher=synthetic_exchange, sleep=Mock())
            self.assertTrue(fresh['codes'][CODE]['complete'])
            cache = root / 'watch_cache' / 'corporate_actions'
            saved = {path.name: path.read_bytes() for path in cache.glob('*.json')}
            self.assertEqual(len(saved), 12)

            old_clock = datetime(2024, 9, 3, 17, tzinfo=TAIPEI)
            old = load(root, now=old_clock, codes=[CODE])
            self.assertFalse(old['codes'][CODE]['complete'])
            self.assertIn('future_cache:twse_dividends_202409', old['errors'])
            fetch = Mock(side_effect=synthetic_exchange)
            backdated = refresh(root, codes=[CODE], max_requests=30, now=old_clock,
                                fetcher=fetch, sleep=Mock())
            self.assertFalse(backdated['codes'][CODE]['complete'])
            self.assertIn('future_cache:twse_dividends_202409', backdated['errors'])
            self.assertEqual(backdated['repairs'], [])
            fetch.assert_not_called()
            self.assertFalse((cache / 'invalid').exists())
            self.assertEqual({path.name: path.read_bytes() for path in cache.glob('*.json')}, saved)
            self.assertEqual(load(root, now=NOW, codes=[CODE])['codes'][CODE], fresh['codes'][CODE])

    def test_corrupt_report_cannot_be_used_as_verified_coverage(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root)
            verified = refresh(root, codes=[CODE], max_requests=30, now=NOW,
                               fetcher=synthetic_exchange, sleep=Mock())
            self.assertTrue(verified['codes'][CODE]['complete'])
            path = root / 'watch_cache' / 'corporate_actions' / 'twse_dividends_202409.json'
            state = json.loads(path.read_text(encoding='utf-8'))
            state['payload']['data'][0][4] = '1.00'
            path.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            damaged = path.read_bytes()
            self.assertFalse(load(root, now=NOW, codes=[CODE])['codes'][CODE]['complete'])
            self.assertEqual(path.read_bytes(), damaged)
            archive = path.parent / 'invalid' / (sha256(damaged).hexdigest() + '.json')
            self.assertFalse(archive.exists())

            def down(url, params):
                raise requests.Timeout('synthetic outage')

            failed = refresh(root, codes=[CODE], max_requests=1, now=NOW,
                             fetcher=down, sleep=Mock())
            self.assertFalse(failed['codes'][CODE]['complete'])
            self.assertEqual(path.read_bytes(), damaged)
            self.assertFalse(archive.exists())

            later = NOW + timedelta(days=1)
            repaired = refresh(root, codes=[CODE], max_requests=1, now=later,
                               fetcher=synthetic_exchange, sleep=Mock())
            self.assertTrue(repaired['codes'][CODE]['complete'])
            self.assertEqual(repaired['repairs'], ['twse_dividends_202409'])
            self.assertEqual(repaired['errors'], [])
            self.assertEqual(archive.read_bytes(), damaged)
            self.assertNotEqual(path.read_bytes(), damaged)
            self.assertTrue(load(root, now=later, codes=[CODE])['codes'][CODE]['complete'])

    def test_missing_detail_on_first_close_does_not_block_later_wealth_coverage(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root, prices={DAY: [64, 20, 120], '2024-09-03': [63, 10, 130]})
            fetch = Mock(side_effect=synthetic_exchange)
            out = refresh(root, codes=[CODE], max_requests=30, now=NOW, fetcher=fetch, sleep=Mock())
            code = out['codes'][CODE]
            self.assertEqual(code['start'], DAY)
            self.assertTrue(code['complete'])
            endpoints = {urlsplit(call.args[0]).path.rsplit('/', 1)[-1] for call in fetch.call_args_list}
            self.assertNotIn('TWT49UDetail', endpoints)

    def test_a_tpex_failure_keeps_twse_code_incomplete(self):
        def no_tpex_dividends(url, params):
            if urlsplit(url).path.endswith('/exDailyQ'):
                return {'stat': '查無資料'}
            return synthetic_exchange(url, params)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root)
            result = refresh(root, codes=[CODE], max_requests=30, now=NOW,
                             fetcher=no_tpex_dividends, sleep=Mock())
            code = result['codes'][CODE]
            self.assertEqual(code['board'], 'twse')
            self.assertFalse(code['complete'])
            self.assertTrue(code['missing'])
            self.assertFalse(load(root, now=NOW, codes=[CODE])['codes'][CODE]['complete'])

    def test_same_code_and_day_across_venues_does_not_silently_select_one(self):
        def both_exchanges(url, params):
            if (urlsplit(url).path.endswith('/exDailyQ')
                    and params['startDate'] == '2024/09/01'):
                return tpex_dividends()
            return synthetic_exchange(url, params)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root)
            result = refresh(root, codes=[CODE], max_requests=30, now=NOW,
                             fetcher=both_exchanges, sleep=Mock())
            code = result['codes'][CODE]
            self.assertFalse(code['complete'])
            self.assertIn('conflicting_events', code['missing'])
            self.assertEqual({(event['board'], event['day']) for event in code['events']},
                             {('twse', DAY), ('tpex', DAY)})

    def test_bad_refresh_preserves_cache_and_does_not_claim_new_coverage(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local_quotes(root)
            before = datetime(2024, 9, 3, 15, 59, tzinfo=TAIPEI)
            after = datetime(2024, 9, 3, 16, tzinfo=TAIPEI)
            initial = refresh(root, codes=[CODE], max_requests=30, now=before,
                              fetcher=synthetic_exchange, sleep=Mock())
            self.assertTrue(initial['codes'][CODE]['complete'])
            self.assertEqual(initial['codes'][CODE]['end'], DAY)
            path = root / 'watch_cache' / 'corporate_actions' / 'twse_dividends_202409.json'
            saved = path.read_bytes()

            def malformed(url, params):
                if urlsplit(url).path.endswith('/TWT49U') and params['startDate'] == '20240901':
                    return twse_dividends()  # The envelope claims a different cutoff.
                return synthetic_exchange(url, params)

            result = refresh(root, codes=[CODE], max_requests=30, now=after,
                             fetcher=malformed, sleep=Mock())
            self.assertEqual(result['codes'][CODE]['end'], '2024-09-03')
            self.assertFalse(result['codes'][CODE]['complete'])
            self.assertEqual(path.read_bytes(), saved)

    def test_transport_disallows_redirects_keeps_tls_and_bounds_requests(self):
        sentinel = 'SYNTHETIC_TRANSPORT_ERROR'
        for status_code, error in ((302, None), (429, None), (None, requests.Timeout(sentinel))):
            with self.subTest(status_code=status_code), TemporaryDirectory() as directory:
                root = Path(directory)
                local_quotes(root)
                with patch('corporate_actions.requests.get') as get:
                    get.side_effect = error
                    get.return_value.status_code = status_code
                    get.return_value.content = json.dumps(twse_dividends(), ensure_ascii=False).encode('utf-8')
                    result = refresh(root, codes=[CODE], max_requests=1, now=NOW, sleep=Mock())
                    get.assert_called_once()
                    url, = get.call_args.args
                    self.assertIn(urlsplit(url).hostname, ('www.twse.com.tw', 'www.tpex.org.tw'))
                    self.assertEqual(urlsplit(url).scheme, 'https')
                    self.assertIs(get.call_args.kwargs['allow_redirects'], False)
                    self.assertIs(get.call_args.kwargs.get('verify', True), True)
                    self.assertIn('timeout', get.call_args.kwargs)
                self.assertFalse(result['codes'][CODE]['complete'])
                self.assertFalse(list((root / 'watch_cache' / 'corporate_actions').glob('*.json')))
                self.assertNotIn(sentinel, json.dumps(result))

    def test_transport_only_caches_valid_json_and_closes_the_response(self):
        body = json.dumps(twse_dividends(), ensure_ascii=False).encode('utf-8')
        with_duplicate_key = b'{"stat":"OK",' + body[1:]
        cases = ((body, True), (with_duplicate_key, False), (b'<html>proxy</html>', False))
        for data, expected in cases:
            with self.subTest(expected=expected, data_is_html=data.startswith(b'<')), TemporaryDirectory() as directory:
                root = Path(directory)
                local_quotes(root)
                with patch('corporate_actions.requests.get') as get:
                    response = get.return_value
                    response.status_code = 200
                    response.iter_content.return_value = [data[:40], data[40:]]
                    result = refresh(root, codes=[CODE], max_requests=1, now=NOW, sleep=Mock())
                    response.iter_content.assert_called_once()
                    response.close.assert_called_once()
                cache = root / 'watch_cache' / 'corporate_actions' / 'twse_dividends_202409.json'
                self.assertEqual(cache.exists(), expected)
                self.assertEqual(bool(result['errors']), not expected)

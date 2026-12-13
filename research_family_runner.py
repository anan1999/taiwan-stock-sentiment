"""Freeze an offline comparison manifest before evaluating the whole family."""
import argparse
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path

from daily_common import ROOT, atomic_write
from health_notifications import _exclusive
from research_family import default_plan, evaluate_family, plan_sha256, adjust_family, validate_plan
from research_family_data import build_bundle, dashboard_signals, read_dashboard, _pairs, _clock
from total_return import read_price_calendar, load as load_total_return

LATEST = 'research_family_latest.json'
MAX_BYTES = 64 * 1024 * 1024


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _sha(value):
    return hashlib.sha256(_json(value).encode('utf8')).hexdigest()


def _text(path):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError('Research file exceeds input limit')
    return path.read_text(encoding='utf-8-sig')


def _decode(text):
    return json.loads(text, object_pairs_hook=_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite research value')))


def _read(path):
    return _decode(_text(path))


def _sources():
    # --root selects data, never the Python implementation executing this run.
    code = Path(__file__).resolve().parent
    names = ('research_family.py', 'research_family_data.py', 'research_family_runner.py',
             'research_dataset.py', 'walkforward.py', 'research_risk.py', 'total_return.py',
             'calulate_sentiment_scores.py', 'snapshot_capture.py', 'history_backfill.py',
             'pttcrawler(daytime).py', 'daily_common.py',
             'total_return_research.py', 'watch_data.py', 'cutoff.py', 'signals.js', 'insights.js')
    return {name: hashlib.sha256((code / name).read_bytes()).hexdigest() for name in names}


def _strict_digest(root):
    # The dataset digest contains the manifests. Verify their article payloads
    # too, including missing, incomplete and linked snapshot directories.
    from snapshot_capture import load_snapshots
    load_snapshots(root)
    digest = hashlib.sha256()
    for path in sorted((root / 'snapshots').glob('*/manifest.json')):
        digest.update(path.parent.name.encode() + hashlib.sha256(path.read_bytes()).digest())
    for path in sorted((root / 'data').glob('????????.json'), reverse=True):
        digest.update(path.name.encode() + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _lexicon_digest():
    from watch_data import DICT
    digest = hashlib.sha256()
    for name in ('正面.csv', '負面.csv', '自訂義.txt', '自訂義stopwords.txt'):
        digest.update(name.encode('utf8') + hashlib.sha256((DICT / name).read_bytes()).digest())
    return digest.hexdigest()


def freeze_manifest(path, manifest):
    """Preserve an existing matching manifest; conflicting or broken files stop the run."""
    frozen_at = _clock(datetime.fromisoformat(manifest['frozen_at']))
    if frozen_at > _clock(datetime.fromisoformat(manifest['input_as_of'])):
        raise ValueError('Manifest frozen after research time')
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        saved = _read(path)
        if _json(saved) != _json(manifest):
            raise ValueError('Existing manifest differs; preserved')
        return saved
    atomic_write(path, _json(manifest) + '\n')
    return manifest


def _prices(root, current):
    raw = read_price_calendar(root, now=current)
    total = load_total_return(root, now=current)
    blocked = bool(raw['invalid_months']) or total['source'].get('error') == 'InvalidCache'
    prices = {} if blocked else raw['prices']
    tr = {} if blocked else total['series']
    inputs = {'price_sha256': _sha(prices), 'total_return_sha256': _sha(tr),
              'invalid_raw_months': raw['invalid_months'], 'price_input_blocked': blocked}
    return prices, tr, inputs


def _archive(path, text):
    if path.exists():
        if _text(path) != text:
            raise ValueError('Existing research archive differs; preserved')
    else:
        atomic_write(path, text)
        if path.stat().st_size > MAX_BYTES:
            raise ValueError('Research archive exceeds input limit')


def _publish(cache, run_path, result):
    encoded = _json(result) + '\n'
    text = markdown(result) + '\n'
    latest = {'schema_version': 1, 'run_id': result['run_id'],
              'result_sha256': hashlib.sha256(encoded.encode('utf8')).hexdigest(),
              'report_sha256': hashlib.sha256(text.encode('utf8')).hexdigest()}
    _archive(run_path / 'result.json', encoded)
    _archive(run_path / 'report.md', text)
    # These are convenience exports. Only the final pointer commits a release.
    atomic_write(cache / 'research_family.md', text)
    atomic_write(cache / 'research_family.json', encoded)
    atomic_write(cache / LATEST, _json(latest) + '\n')


def _committed(cache):
    latest = _read(cache / LATEST)
    if (not isinstance(latest, dict)
            or latest.keys() != {'schema_version', 'run_id', 'result_sha256', 'report_sha256'}
            or type(latest['schema_version']) is not int or latest['schema_version'] != 1):
        raise ValueError('Invalid research publication')
    run_id = latest['run_id']
    if not isinstance(run_id, str) or len(run_id) != 64 or any(c not in '0123456789abcdef' for c in run_id):
        raise ValueError('Invalid research identity')
    folder = cache / 'research_family_runs' / run_id
    encoded = _text(folder / 'result.json')
    text = _text(folder / 'report.md')
    if (hashlib.sha256(encoded.encode('utf8')).hexdigest() != latest['result_sha256']
            or hashlib.sha256(text.encode('utf8')).hexdigest() != latest['report_sha256']):
        raise ValueError('Research publication digest mismatch')
    report = _decode(encoded)
    if report['run_id'] != run_id:
        raise ValueError('Research publication identity mismatch')
    return report, _read(folder / 'manifest.json')


def run_research(root=ROOT, now=None):
    root = Path(root)
    current = _clock(now)
    cache = root / 'watch_cache'
    cache.mkdir(parents=True, exist_ok=True)
    with _exclusive(cache / 'research_family.lock') as acquired:
        if not acquired:
            return {'status': 'busy'}
        bundle = build_bundle(root, current)
        prices, tr, price_inputs = _prices(root, current)
        plan = default_plan()
        inputs = {**bundle['inputs'], 'signals_sha256': _sha(bundle['signal_sets']),
                  'dashboard_signal_sha256': _sha(bundle['signal_sets']['exploratory']),
                  'lexicon_sha256': _lexicon_digest(), **price_inputs}
        # These fingerprints identify the inputs and implementation used here;
        # they are not a third-party timestamp or historical version verification.
        identity = {'plan_sha256': plan_sha256(plan), 'inputs': inputs,
                    'sources': _sources(), 'input_as_of': current.isoformat()}
        run_id = _sha(identity)
        manifest = {'schema_version': 1, 'run_id': run_id, 'frozen_at': current.isoformat(),
                    'plan': plan, **identity}
        run_path = cache / 'research_family_runs' / run_id
        manifest = freeze_manifest(run_path / 'manifest.json', manifest)
        result = evaluate_family(bundle['signal_sets'], prices, tr, plan)
        result.update(run_id=run_id, as_of=current.isoformat(), manifest_sha256=_sha(manifest),
                      inputs=inputs, limitations=bundle['limitations'],
                      status='evaluated' if result['summary']['tested'] else 'insufficient')
        _publish(cache, run_path, result)
        return result


def markdown(report):
    lines = ['# 固定比較清單的樣本外研究', '',
             '這是目前432項回顧比較，並非歷史結果揭露前的事前註冊；未登記的過往實驗無法由此校正。',
             '資料不足仍計入調整分母，p值留空；空值不代表通過檢定。',
             'Holm控制家族錯誤率，BY控制假發現率；仍依賴原始區塊重抽樣檢定的假設，並非獲利保證。',
             '主指數與交易提示不使用這些事後研究結果。', '', *report['limitations'], '',
             '計畫雜湊 ' + report['plan_sha256'], '執行識別 ' + report['run_id'],
             '資料截止 ' + report['as_of'], '共同風險期間 ' + str(report['risk_window_start']) + ' 至 ' + str(report['risk_window_end']),
             '統計 ' + _json(report['summary']), '',
             '|訊號|來源資格|口徑|持有期|規則|狀態／原因|交易|原始p|Holm p|BY q|',
             '|---|---|---|---:|---|---|---:|---:|---:|---:|']
    for row in report['members']:
        values = [row[k] for k in ('signal', 'mode', 'basis', 'horizon', 'rule')]
        values.extend([row['reason'] or row['status'], row['trades'], row['raw_p'], row['holm_p'], row['by_q']])
        lines.append('|' + '|'.join('—' if v is None else str(v) for v in values) + '|')
    lines.extend(['', '各模式依當時訊號窗口執行既有purge與不重疊交易邏輯；20日持有期可能無法滿足60日訓練中的五筆交易要求。',
                  '最低有效筆數與非零日數僅為計算門檻，不等於獨立樣本數。65,535次重抽樣仍有蒙地卡羅誤差。',
                  '價格口徑與官方報酬指數都不是可直接成交商品，費率為研究假設；個股未還原權息。',
                  '方法參考：https://www.statsmodels.org/v0.14.6/generated/statsmodels.stats.multitest.multipletests.html'])
    return '\n'.join(lines)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def load_summary(root=ROOT, dashboard=None, now=None):
    """Project only safe counts and numeric results into the local dashboard."""
    root = Path(root)
    cache = root / 'watch_cache'
    try:
        if not (cache / LATEST).exists():
            return {'status': 'unchecked', 'members': []}
        current = _clock(now)
        report, manifest = _committed(cache)
        plan = validate_plan(report['plan'])
        if type(report['schema_version']) is not int or report['schema_version'] != 1 or report['plan_sha256'] != plan_sha256(plan):
            raise ValueError('Research plan mismatch')
        run_id = report['run_id']
        if (type(manifest['schema_version']) is not int or manifest['schema_version'] != 1
                or manifest['run_id'] != run_id or _sha(manifest) != report['manifest_sha256']
                or manifest['plan_sha256'] != report['plan_sha256']):
            raise ValueError('Manifest does not match research')
        identity = {key: manifest[key] for key in ('plan_sha256', 'inputs', 'sources', 'input_as_of')}
        if (_sha(identity) != run_id or _json(manifest['inputs']) != _json(report['inputs'])
                or _json(manifest['plan']) != _json(plan)):
            raise ValueError('Research inputs do not match manifest')
        as_of = _clock(datetime.fromisoformat(report['as_of']))
        if as_of > current or manifest['input_as_of'] != report['as_of'] or manifest['frozen_at'] != report['as_of']:
            raise ValueError('Invalid research timestamps')
        start, end = report['risk_window_start'], report['risk_window_end']
        if (start is None) != (end is None):
            raise ValueError('Incomplete research risk window')
        if start is not None:
            from walkforward import _day
            if not _day(start) <= _day(end) <= as_of.date():
                raise ValueError('Invalid research risk window')
        rows = report['members']
        if not isinstance(rows, list) or len(rows) != len(plan['members']):
            raise ValueError('Incomplete comparison family')
        holm, by = adjust_family([row['raw_p'] for row in rows])
        safe = []
        reasons = {'insufficient_prices', 'unavailable_signal', 'no_eligible_data',
                   'insufficient_history', 'insufficient_effective_data'}
        for spec, row, p, q in zip(plan['members'], rows, holm, by, strict=True):
            if any(type(row[k]) is not type(value) or row[k] != value for k, value in spec.items()):
                raise ValueError('Research member mismatch')
            if row['status'] not in ('tested', 'untestable') or row['reason'] not in reasons | {None}:
                raise ValueError('Unknown research status')
            tested = row['status'] == 'tested'
            if tested != (row['raw_p'] is not None) or tested != (row['reason'] is None):
                raise ValueError('Contradictory research status')
            if row['holm_p'] != p or row['by_q'] != q or type(row['trades']) is not int or row['trades'] < 0:
                raise ValueError('Research adjustment mismatch')
            net = row['evaluation']['net'] if row['evaluation'] else None
            baseline = row['evaluation']['benchmark'] if row['evaluation'] else None
            excess = row['risk']['daily_excess']['mean'] if row['risk'] else None
            if any(v is not None and not _finite(v) for v in (net, baseline, excess)):
                raise ValueError('Invalid research return')
            safe.append({**spec, 'status': row['status'], 'reason': row['reason'],
                         'trades': row['trades'], 'net': net, 'benchmark': baseline, 'mean_excess': excess,
                         'raw_p': row['raw_p'], 'holm_p': p, 'by_q': q})
        tested = sum(row['status'] == 'tested' for row in safe)
        if tested and start is None:
            raise ValueError('Missing test risk window')
        summary = {'planned': len(rows), 'tested': tested, 'untestable': len(rows) - tested,
                   'holm_rejections': sum(row['holm_p'] is not None and row['holm_p'] <= plan['alpha'] for row in safe),
                   'by_rejections': sum(row['by_q'] is not None and row['by_q'] <= plan['alpha'] for row in safe)}
        if any(type(report['summary'][key]) is not int or report['summary'][key] != value for key, value in summary.items()):
            raise ValueError('Research summary mismatch')
        if dashboard is None:
            dashboard, _ = read_dashboard(root / 'dashboard.html')
        _, _, price_inputs = _prices(root, current)
        strict_sha = _strict_digest(root)
        cutoff = timedelta(hours=9)
        stale = ((current - cutoff).date() != (as_of - cutoff).date()
                 or _sha(dashboard_signals(dashboard, current)) != report['inputs']['dashboard_signal_sha256']
                 or strict_sha != report['inputs']['strict_input_sha256']
                 or _lexicon_digest() != report['inputs']['lexicon_sha256']
                 or _json(price_inputs) != _json({k: report['inputs'][k] for k in price_inputs})
                 or _sources() != manifest['sources'])
        return {'schema_version': 1, 'status': 'stale' if stale else 'available', 'as_of': report['as_of'],
                'plan_sha256': report['plan_sha256'], 'summary': summary, 'members': safe,
                'risk_window_start': report['risk_window_start'], 'risk_window_end': report['risk_window_end']}
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return {'status': 'invalid', 'members': []}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--run', action='store_true')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    if args.plan:
        plan = default_plan()
        print(_json({'planned': len(plan['members']), 'plan_sha256': plan_sha256(plan),
                     'bootstrap': plan['bootstrap'], 'scope': plan['scope']}))
        return 0
    try:
        result = run_research(args.root)
        print(_json({'status': result['status'], 'summary': result.get('summary')}))
        return 3 if result['status'] == 'busy' else 0
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print(_json({'status': 'research_error', 'message': '研究輸入或本機紀錄無法驗證，未發布新結果。'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

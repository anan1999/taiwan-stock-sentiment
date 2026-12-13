"""Paired raw/official-total-return research. No network or individual-stock adjustments."""
import argparse
import json
import math
from datetime import date, datetime, time
from pathlib import Path

from daily_common import ROOT, TAIPEI, atomic_write
from research_dataset import build
from research_report import attach_risk
from research_risk import benjamini_hochberg
from walkforward import evaluate
import total_return


def _day(key):
    if not isinstance(key,str) or date.fromisoformat(key).isoformat()!=key:
        raise ValueError('Expected canonical ISO date')
    return key


def _positive(value):
    try:
        return type(value) in (int,float) and math.isfinite(value) and value>0
    except OverflowError:
        return False


def align_series(raw_prices,tr_series):
    if not isinstance(raw_prices,dict) or not isinstance(tr_series,dict):
        raise ValueError('Expected raw-price and total-return dictionaries')
    raw_dates=sorted(_day(key) for key in raw_prices)
    tr_dates=sorted(_day(key) for key in tr_series)
    start,end=(raw_dates[0],raw_dates[-1]) if raw_dates else (None,None)
    inside=[key for key in tr_dates if start is not None and start<=key<=end]
    calendar=sorted(set(raw_dates)|set(inside))
    price,tr={},{}
    missing_price,missing_tr,invalid_price,invalid_tr=[],[],[],[]
    for key in calendar:
        row=raw_prices.get(key)
        close=row[0] if isinstance(row,(list,tuple)) and row else None
        value=tr_series.get(key)
        if key not in raw_prices:missing_price.append(key)
        elif not _positive(close):invalid_price.append(key)
        if key not in tr_series:missing_tr.append(key)
        elif not _positive(value):invalid_tr.append(key)
        price[key]=[close if _positive(close) else None]
        tr[key]=[value if _positive(value) else None]
    complete=bool(calendar) and not (missing_price or missing_tr or invalid_price or invalid_tr)
    return {'status':'aligned' if complete else 'insufficient','price':price,'total_return':tr,
            'coverage':{'start':start,'end':end,'calendar_days':len(calendar),
                        'matched_days':sum(price[k][0] is not None and tr[k][0] is not None for k in calendar),
                        'missing_price_dates':missing_price,'missing_total_return_dates':missing_tr,
                        'invalid_price_dates':invalid_price,'invalid_total_return_dates':invalid_tr,
                        'extra_total_return_dates':[key for key in tr_dates if key not in inside]}}


LIMITATIONS=[
    '官方報酬指數反映現金股利因素；它不是可直接交易商品，也不代表個人稅後或ETF實現報酬。',
    '兩種口徑使用相同訊號及完整共同日曆，各自用過去訓練期選門檻，因此交易時程可能不同；風險曲線則延伸至共同結束日。',
    '口徑差異不是股利因素的因果估計；設定成本並非指數的實際交易費率。',
    '嚴格與探索來源資格沿用原研究，模型／詞典歷史版本及完整多重檢定家族仍未完成。',
    '未對任何個股建立還原股價，無法用本報告宣稱個股含息績效。',
]


def compare_dataset(dataset,raw_prices,tr_series,**params):
    if not isinstance(dataset,dict) or not isinstance(dataset.get('signals'),list):
        raise ValueError('Dataset signals required')
    aligned=align_series(raw_prices,tr_series)
    report={'status':'insufficient','coverage':aligned['coverage'],'bases':{},'limitations':list(LIMITATIONS)}
    if aligned['status']!='aligned':
        return report
    evaluations={basis:evaluate(dataset['signals'],aligned[basis],**params) for basis in ('price','total_return')}
    ends=[ev['folds'][-1]['test_end'] for ev in evaluations.values() if ev['folds']]
    ends.extend(t['exit_date'] for ev in evaluations.values() for t in ev['trades']+ev['benchmark_trades'])
    end=max(ends) if ends else None
    for basis,result in evaluations.items():
        report['bases'][basis]={'evaluation':result,'risk':attach_risk(result,aligned[basis],window_end=end)}
    report['risk_window_end']=end
    report['status']='compared'
    return report


def build_report(root=ROOT,now=None):
    root=Path(root)
    if now is not None and (not isinstance(now,datetime) or now.utcoffset() is None):
        raise ValueError('Expected an aware research cutoff')
    current=datetime.now(TAIPEI) if now is None else now.astimezone(TAIPEI)
    raw=total_return.read_price_calendar(root,now=current)
    prices=raw['prices']
    source=total_return.load(root,now=current)
    result={'schema_version':1,'as_of':current.isoformat(timespec='seconds'),'source':source['source'],'source_coverage':source['coverage'],
            'limitations':list(LIMITATIONS),'invalid_raw_months':raw['invalid_months'],'modes':{}}
    for mode,explore in (('point_in_time',False),('exploratory',True)):
        dataset=build(root=root,exploratory=explore,as_of=current)
        if raw['invalid_months'] or source['source'].get('error')=='InvalidCache':
            comparison={'status':'insufficient','coverage':align_series(prices,source['series'])['coverage'],
                        'bases':{},'limitations':list(LIMITATIONS),'reason':'InvalidCache'}
            comparison['coverage']['invalid_raw_months']=list(raw['invalid_months'])
        else:
            comparison=compare_dataset(dataset,prices,source['series'])
        comparison['dataset']=dataset
        result['modes'][mode]=comparison
    hypotheses=[base['risk']['daily_excess'] for mode in result['modes'].values() for base in mode['bases'].values()]
    adjusted=benjamini_hochberg([item['p_value'] for item in hypotheses])
    for stats,value in zip(hypotheses,adjusted,strict=True):stats['adjusted_p_value']=value
    return result


def markdown(report):
    lines=['# 價格與官方報酬指數研究比較','',*report['limitations'],'']
    pct=lambda value:'無樣本' if value is None else f'{100*value:.3f}%'
    for mode,data in report['modes'].items():
        lines.extend(['## '+mode,'','狀態 '+data['status'],
                      f"共同日曆 {data['coverage']['matched_days']} / {data['coverage']['calendar_days']} 日。"])
        if data.get('reason')=='InvalidCache':
            lines.append('原始月檔或來源快取未通過嚴格驗證，無效原始月份 '+str(data['coverage'].get('invalid_raw_months',[])))
        if not data['bases']:
            lines.extend(['日曆缺漏或無有效資料，未執行配對回測。',''])
        for basis,base in data['bases'].items():
            ev,risk=base['evaluation'],base['risk']
            lines.extend(['','### '+('未含息價格指數' if basis=='price' else '官方含現金股利報酬指數'),
                          f"樣本外交易 {len(ev['trades'])} 筆。",
                          '設定成本後策略 '+pct(ev['net'])+'；同口徑、同持有期基準 '+pct(ev['benchmark']),
                          '最大回撤 '+pct(risk['strategy']['max_drawdown'])+'；年化波動 '+pct(risk['strategy']['annualized_volatility']),
                          '區塊重抽樣雙尾p值 '+str(risk['daily_excess']['p_value'])+
                          '；本報告已列口徑／模式BH調整 '+str(risk['daily_excess'].get('adjusted_p_value')),''])
    return '\n'.join(lines)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    args=parser.parse_args()
    report=build_report(args.root)
    dest=args.root/'watch_cache'
    atomic_write(dest/'research_total_return.json',json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    atomic_write(dest/'research_total_return.md',markdown(report)+'\n')
    print(json.dumps({key:{'status':value['status'],'signals':len(value['dataset']['signals']),
                          'trades':{basis:len(base['evaluation']['trades']) for basis,base in value['bases'].items()}}
                      for key,value in report['modes'].items()}))


if __name__=='__main__':main()

"""Run separate strict and exploratory research reports from local snapshots."""
import json
from daily_common import ROOT,atomic_write
from research_dataset import build
from walkforward import evaluate
from research_risk import equity_curve,risk_summary,block_bootstrap,benjamini_hochberg

def attach_risk(evaluation,prices,*,window_end=None):
    params=evaluation["params"]
    costs={key:params[key] for key in ("fee_bps","tax_bps","slippage_bps")}
    trades=evaluation["trades"]
    baseline=evaluation["benchmark_trades"]
    if not evaluation["folds"]:
        return {"strategy":risk_summary([]),"benchmark":risk_summary([]),"daily_excess":{**block_bootstrap([]),"nonzero_days":0},
                "strategy_curve":[],"benchmark_curve":[]}
    start=evaluation["folds"][0]["test_start"]
    end=max([evaluation["folds"][-1]["test_end"]]+[t["exit_date"] for t in trades+baseline])
    if window_end is not None:
        from walkforward import _day
        _day(window_end)
        if window_end<end:
            raise ValueError("Common risk window cannot truncate trades or test dates")
        end=window_end
    strategy=equity_curve(trades,prices,start=start,end=end,**costs)
    benchmark=equity_curve(baseline,prices,start=start,end=end,**costs)
    if [x["date"] for x in strategy]!=[x["date"] for x in benchmark]:
        raise ValueError("Risk windows differ")
    for curve,expected in ((strategy,evaluation.get("net")),(benchmark,evaluation.get("benchmark"))):
        if expected is not None and (not curve or abs(curve[-1]["equity"]-1-expected)>1e-9):
            raise ValueError("Risk curve does not match evaluated return")
    excess=[a["return"]-b["return"] for a,b in zip(strategy,benchmark,strict=True)]
    bootstrap=block_bootstrap(excess)
    bootstrap["nonzero_days"]=sum(abs(value)>1e-12 for value in excess)
    return {"strategy":risk_summary(strategy),"benchmark":risk_summary(benchmark),
            "daily_excess":bootstrap,"strategy_curve":strategy,"benchmark_curve":benchmark}

def main():
    from total_return import read_price_calendar
    raw=read_price_calendar(ROOT)
    if raw['invalid_months']:
        raise ValueError('Invalid raw price months; existing research report preserved')
    prices=raw['prices']
    reports={}
    for mode,explore in (("point_in_time",False),("exploratory",True)):
        dataset=build(exploratory=explore)
        result=evaluate(dataset["signals"],prices)
        reports[mode]={"dataset":dataset,"evaluation":result,"risk":attach_risk(result,prices)}
    adjusted=benjamini_hochberg([v["risk"]["daily_excess"]["p_value"] for v in reports.values()])
    for report,value in zip(reports.values(),adjusted,strict=True):
        report["risk"]["daily_excess"]["adjusted_p_value"]=value
    dest=ROOT/"watch_cache"
    atomic_write(dest/"research_report.json",json.dumps(reports,ensure_ascii=False,indent=2,allow_nan=False))
    lines=["# 滾動研究結果","",
           "嚴格模式只使用截止前有擷取時間的紀錄。探索模式包括時間未知與歷史回填，不證明可交易績效。",
           "報酬僅為未還原價格，成本是設定假設。模型與詞典本身尚未做歷史版本隔離。",""]
    for mode,data in reports.items():
        ds,ev=data["dataset"],data["evaluation"]
        lines.extend(["## "+mode,"",f"訊號日 {len(ds['signals'])}，樣本外交易 {len(ev['trades'])}。",
                      "來源計數 "+json.dumps(ds["counts"],ensure_ascii=False),
                      "輸入檔案雜湊 "+ds["input_sha256"],""])
        def pct(value):
            return "無樣本" if value is None else f"{100*value:.2f}%"
        lines.extend(["未扣成本複利報酬 "+pct(ev["gross"]),
                      "設定成本後複利報酬 "+pct(ev["net"]),
                      "同持有期基準 "+pct(ev["benchmark"]),""])
        def daily_pct(value):
            return "無樣本" if value is None else f"{100*value:.4f}%"
        risk=data["risk"]
        stats=risk["strategy"]
        boot=risk["daily_excess"]
        def scalar(value):
            return "無樣本" if value is None else f"{value:.4f}"
        lines.extend(["每日收盤權益最大回撤 "+pct(stats["max_drawdown"]),
                      "每日報酬年化波動率 "+pct(stats["annualized_volatility"]),
                      "相對基準報酬差非零日數 "+str(boot.get("nonzero_days",0))+"（不等於獨立樣本數）",
                      "相對同持有期基準之每日報酬差均值 "+daily_pct(boot["mean"]),
                      "區塊重抽樣95%均值區間 "+daily_pct(boot["ci_low"])+" 至 "+daily_pct(boot["ci_high"]),
                      "零均值雙尾p值 "+scalar(boot["p_value"])+"，已報告模式BH調整 "+scalar(boot.get("adjusted_p_value")),""])
    lines.extend(["區間估計只反映區塊重抽樣假設下的樣本不確定性，不是未來報酬預測。持有期間仍有市場風險，收盤權益不反映盤中最低值。",
                  "多重調整只涵蓋本檔已報告模式，未涵蓋研究過但未登記的策略或門檻；探索資料及模型版本不構成嚴格時點績效。"])

    atomic_write(dest/"research_report.md","\n".join(lines))
    print({k:{"signals":len(v["dataset"]["signals"]),"trades":len(v["evaluation"]["trades"])} for k,v in reports.items()})

if __name__=="__main__":
    main()

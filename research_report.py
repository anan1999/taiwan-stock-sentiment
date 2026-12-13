"""Run separate strict and exploratory research reports from local snapshots."""
import json
from daily_common import ROOT,atomic_write
from research_dataset import build
from walkforward import evaluate

def main():
    prices={}
    for path in (ROOT/"watch_cache").glob("[0-9]"*6+".json"):
        prices.update(json.loads(path.read_bytes()))
    reports={}
    for mode,explore in (("point_in_time",False),("exploratory",True)):
        dataset=build(exploratory=explore)
        result=evaluate(dataset["signals"],prices)
        reports[mode]={"dataset":dataset,"evaluation":result}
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
    atomic_write(dest/"research_report.md","\n".join(lines))
    print({k:{"signals":len(v["dataset"]["signals"]),"trades":len(v["evaluation"]["trades"])} for k,v in reports.items()})

if __name__=="__main__":
    main()

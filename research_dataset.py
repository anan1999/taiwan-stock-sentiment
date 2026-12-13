"""Build research signals with explicit point-in-time eligibility."""
import argparse
from collections import Counter,defaultdict
from datetime import datetime,timedelta
import hashlib
import json
import math
from pathlib import Path
from daily_common import ROOT,TAIPEI,atomic_write
from watch_data import read_articles,parse_date,make_scorer

def classify(item,cutoff,posted=None):
    if item.get("source_type")=="historical_backfill":
        return "backfilled"
    try:
        stamp=datetime.fromisoformat(item["fetched_at"])
        if stamp.tzinfo is None:
            return "unknown"
        stamp=stamp.astimezone(TAIPEI)
        if posted is not None and stamp<posted:
            return "unknown"
        return "eligible" if stamp<=cutoff else "late"
    except (KeyError,ValueError,TypeError):
        return "unknown"

def build(root=ROOT,exploratory=False,scorer=None,snapshot_loader=None,as_of=None):
    as_of=as_of or datetime.now(TAIPEI)
    if as_of.tzinfo is None:
        raise ValueError("as_of requires a timezone")
    groups=defaultdict(lambda:[0,0,0,0])
    counts=Counter()
    seen=set()
    digest=hashlib.sha256()
    scorer=scorer or make_scorer()
    if snapshot_loader is None:
        from snapshot_capture import load_snapshots
        snapshot_loader=load_snapshots
    snapshots=snapshot_loader(root)
    records=[(item,True) for item in sorted(snapshots,key=lambda x:datetime.fromisoformat(x["fetched_at"]),reverse=True)]
    for path in sorted((root/"snapshots").glob("*/manifest.json")):
        digest.update(path.parent.name.encode()+hashlib.sha256(path.read_bytes()).digest())
    for path in sorted((root/"data").glob("????????.json"),reverse=True):
        digest.update(path.name.encode()+hashlib.sha256(path.read_bytes()).digest())
        records.extend((item,False) for item in read_articles(path,[]))
    for item,verified in records:
        try:
            posted=parse_date(item["d_日期"])
            cutoff=(posted+timedelta(hours=15)).replace(hour=9,minute=0,second=0,microsecond=0)
            if cutoff>as_of:
                counts["pending_window"]+=1
                continue
            title,body=item["c_標題"],item["f_內文"]
            identity=item.get("source_url") or (posted.isoformat(),title,item.get("b_作者"))
            if identity in seen:
                counts["duplicate"]+=1
                continue
            status=classify(item,cutoff,posted)
            if status=="eligible" and not verified:
                status="unverified"
            counts[status]+=1
            if status!="eligible" and not exploratory:
                continue
            scores=scorer(title+"\n"+body)
            if len(scores)!=4 or any(type(v) not in (int,float) or not math.isfinite(v) or v<0 for v in scores):
                raise ValueError("Invalid scores")
            seen.add(identity)
            values=groups[cutoff.date().isoformat()]
            for i,v in enumerate(scores): values[i]+=v
            counts["included"]+=1
        except (KeyError,TypeError,ValueError,OverflowError):
            counts["invalid"]+=1
    signals=[]
    for day,scores in sorted(groups.items()):
        if sum(scores):
            signals.append({"date":day,"value":100*(2*scores[0]/sum(scores)-1)})
    return {"mode":"exploratory" if exploratory else "point_in_time",
            "input_sha256":digest.hexdigest(),"counts":dict(counts),"signals":signals,
            "limitations":["嚴格模式僅使用可驗證快照，且擷取時間不晚於觀察截止。",
                           "historical_backfill 與未驗證日檔一律排除於嚴格模式。",
                           "快照雜湊可檢出意外修改，並非可信第三方時間戳。",
                           "分詞及詞典尚未完成時間外訓練與校準。"]}

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--exploratory",action="store_true")
    a=p.parse_args()
    data=build(exploratory=a.exploratory)
    dest=ROOT/"watch_cache"/("research_exploratory.json" if a.exploratory else "research_point_in_time.json")
    atomic_write(dest,json.dumps(data,ensure_ascii=False,indent=2))
    print(data["mode"],data["counts"],"signals",len(data["signals"]))

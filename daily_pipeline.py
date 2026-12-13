"""Run the daily job and always generate an aggregate quality report."""
import argparse
import json
import subprocess
import sys
from datetime import datetime
from daily_common import ROOT,TAIPEI,atomic_write
from quality_report import build_report,markdown

def execute(root=ROOT,no_local_review=False,alert_runner=None):
    steps=[]
    try:
        for name,args in [
            ("crawl",[sys.executable,str(root/"pttcrawler(daytime).py"),"--score"]),
            ("dashboard",[sys.executable,str(root/"dashboard.py"),"--refresh"]+(["--no-local-review"] if no_local_review else []))]:
            try:
                process=subprocess.run(args,cwd=root,check=False)
            except OSError as error:
                steps.append({"stage":name,"exit_code":-1,"error":type(error).__name__})
                break
            steps.append({"stage":name,"exit_code":process.returncode})
            if process.returncode:
                break
    finally:
        status={"time":datetime.now(TAIPEI).isoformat(),"steps":steps,"ok":False,"warnings":[]}
        try:
            report=build_report(root)
            status["warnings"]=report["warnings"]
            if len(steps)!=2 or any(s["exit_code"] for s in steps):
                status["warnings"].append("本次每日更新失敗，last_run 僅代表上次儀表板執行。")
            atomic_write(root/"watch_cache"/"quality_report.json",
                         json.dumps(report,ensure_ascii=False,indent=2))
            atomic_write(root/"watch_cache"/"quality_report.md",markdown(report))
            status["ok"]=len(steps)==2 and all(s["exit_code"]==0 for s in steps)
        except Exception as error:
            status["warnings"]=["品質檢查失敗："+type(error).__name__]
        finally:
            atomic_write(root/"watch_cache"/"daily_status.json",
                         json.dumps(status,ensure_ascii=False,indent=2))
    if status['ok']:
        try:
            if alert_runner is None:
                from emotion_alerts import run as alert_runner
            alert_runner(root=root)
        except Exception:
            # Alert delivery has its own receipts and cannot fail collection.
            pass
    return 0 if status["ok"] else 1

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--no-local-review",action="store_true")
    args=parser.parse_args()
    raise SystemExit(execute(no_local_review=args.no_local_review))

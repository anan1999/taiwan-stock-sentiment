"""TPEx displayed monthly prices. Volumes are converted from lots and TWD thousands."""
import json
import math
import re
import time
import requests
from datetime import datetime,timedelta
from daily_common import ROOT,atomic_write,report_day
from market_watch import get

URL="https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
FIELDS=["日 期","成交張數","成交仟元","開盤","最高","最低","收盤","漲跌","筆數"]

def parse_otc(payload,month,code):
    if not re.fullmatch("[0-9]{6}",month):
        raise ValueError("Invalid month")
    datetime.strptime(month,"%Y%m")
    if (payload.get("stat")!="ok" or payload.get("code")!=code or
        payload.get("date","")[:6]!=month):
        raise ValueError("Mismatched TPEx response")
    tables=payload.get("tables",[])
    legacy=FIELDS.copy()
    legacy[1]="成交仟股"
    if len(tables)!=1 or tables[0].get("fields") not in (FIELDS,legacy) or tables[0].get("date","")[:6]!=month:
        raise ValueError("Unexpected TPEx fields")
    out={}
    seen=set()
    for row in tables[0]["data"]:
        if not isinstance(row,list) or len(row)!=len(FIELDS):
            raise ValueError("Invalid TPEx row")
        y,m,d=map(int,row[0].split("/"))
        date=datetime(y+1911,m,d).strftime("%Y-%m-%d")
        if date.replace("-","")[:6]!=month or date in seen:
            raise ValueError("Unexpected trading date")
        seen.add(date)
        if row[6].strip() in ("--","---",""):
            continue
        close=float(row[6].replace(",",""))
        lots=int(row[1].replace(",",""))
        amount=int(row[2].replace(",",""))
        if not math.isfinite(close) or close<=0 or lots<0 or amount<0:
            raise ValueError("Invalid TPEx value")
        out[date]=[close,lots*1000,amount*1000]
    return out

def refresh_stock(code,months=None,root=ROOT):
    if not isinstance(code,str) or not re.fullmatch("[0-9]{4,6}",code):
        raise ValueError("Invalid security code")
    cache=root/"watch_cache"
    prices_path=cache/"prices"/(code+".json")
    meta_path=cache/"price_sources.json"
    prices=json.loads(prices_path.read_bytes()) if prices_path.exists() else {}
    sources=json.loads(meta_path.read_bytes()) if meta_path.exists() else {}
    prior=sources.get(code,{})
    if prior and prior.get("market")!="tpex":
        raise ValueError("Existing prices belong to another market")
    completed=set(prior.get("completed_months",[]))
    today=report_day()
    current=today.strftime("%Y%m")
    previous=(today.replace(day=1)-timedelta(days=1)).strftime("%Y%m")
    months=months if months is not None else [p.stem for p in cache.glob("[0-9]"*6+".json")]
    failures=[]
    for month in sorted(set(months),reverse=True):
        if not re.fullmatch("[0-9]{6}",month):
            raise ValueError("Invalid month")
        first=datetime.strptime(month,"%Y%m")
        if month>current or (month<previous and month in completed):
            continue
        time.sleep(1.1)
        try:
            payload=get(URL,code=code,date=first.strftime("%Y/%m/01"),response="json")
            rows=parse_otc(payload,month,code)
            if not rows:
                failures.append(month)
                continue
            prices.update(rows)
            atomic_write(prices_path,json.dumps(prices))
            if month<current:
                completed.add(month)
            else:
                completed.discard(month)
            sources[code]={"market":"tpex","url":URL,"completed_months":sorted(completed),
                           "volume_precision_shares":1000,"amount_precision_twd":1000,
                           "adjusted":False}
            atomic_write(meta_path,json.dumps(sources))
        except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
            failures.append(month)
            print("TPEx",code,month,type(exc).__name__)
        except requests.RequestException as exc:
            failures.append(month)
            print("TPEx",code,month,type(exc).__name__)
    print("TPEx",code,len(prices),"dates; failed or empty months",len(failures))
    return {"code":code,"dates":len(prices),"failed_months":failures}

if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("code")
    p.add_argument("--month",action="append")
    a=p.parse_args()
    refresh_stock(a.code,a.month)

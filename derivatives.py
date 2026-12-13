"""TAIFEX index and TXO put/call observations on locally tracked trading days."""
import csv
import json
import math
import time
from datetime import date, datetime, timedelta

import requests

from daily_common import TAIPEI, atomic_write
from market_watch import CACHE

PATH = CACHE / 'derivatives.json'
BASE = 'https://www.taifex.com.tw'
PC_URL = BASE + '/cht/3/dlPcRatioDown'
VIX_URL = BASE + '/indes/index.aspx/GetStockDayPrices'


def parse_pc(raw, start, end):
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp950')
    lines = csv.reader(text.splitlines())
    header = next(lines, [])
    if len(header) < 7 or '成交量比率' not in header[3] or '未平倉量比率' not in header[6]:
        raise ValueError('Unexpected TAIFEX CSV')
    output = {}
    for row in lines:
        if not row:
            continue
        day = datetime.strptime(row[0],'%Y/%m/%d').date()
        key = day.isoformat()
        if not start <= day <= end or key in output:
            raise ValueError('Invalid PC date '+key)
        result = {}
        for field,i in [('pc',3),('oi',6)]:
            put,call = (int(v.replace(',','')) for v in row[i-2:i])
            pct = float(row[i])
            if call <= 0 or put < 0 or not math.isfinite(pct) or abs(pct-100*put/call)>0.00501:
                raise ValueError('Unexpected '+field+' ratio '+key)
            result[field]=pct
        output[key]=result
    return output


def parse_vix(payload, start, end):
    obj = json.loads(payload['d'])
    if (obj['startDate'],obj['endDate']) != (start.strftime('%Y%m%d'),end.strftime('%Y%m%d')):
        raise ValueError('Unexpected VIX period')
    output={}
    for row in obj['TrendData']:
        day=datetime.strptime(row['Time'],'%Y%m%d').date()
        key=day.isoformat()
        value=float(row['Price'])
        if not start <= day <= end or key in output or not math.isfinite(value) or value<=0:
            raise ValueError('Unexpected VIX observation '+key)
        output[key]={'vix':value}
    return output


def windows(missing):
    pending=sorted(missing,reverse=True)
    while pending:
        end=pending[0]
        start=max(pending[-1],end-timedelta(days=29))
        yield start,end
        pending=[d for d in pending if d<start]


def update():
    cache=json.loads(PATH.read_bytes()) if PATH.exists() else {}
    now=datetime.now(TAIPEI)
    cutoff=now.date() - timedelta(days=int(now.hour<16))
    dates={date.fromisoformat(k) for p in CACHE.glob('[0-9]'*6+'.json')
           for k in json.loads(p.read_bytes()) if date.fromisoformat(k)<=cutoff}
    if not dates:
        raise ValueError('Missing TWSE trading calendar')

    def merge(rows):
        for key,values in rows.items():
            if date.fromisoformat(key) in dates:
                cache.setdefault(key,{}).update(values)
        atomic_write(PATH,json.dumps(cache,sort_keys=True,allow_nan=False))

    try:
        first=max(min(dates),now.date()-timedelta(days=1094))
        last=max(dates)
        if first<=last and any(d>=first and 'vix' not in cache.get(d.isoformat(),{}) for d in dates):
            response=requests.post(VIX_URL,json={'syid':'TAIWANVIX','flag':'MS',
                'startDate':first.isoformat(),'endDate':last.isoformat()},timeout=(5,20))
            response.raise_for_status()
            merge(parse_vix(response.json(),first,last))
    except (requests.RequestException,ValueError,TypeError,KeyError,IndexError) as e:
        print('VIX update failed:',e)
    missing=[d for d in dates if not {'pc','oi'}.issubset(cache.get(d.isoformat(),{}))]
    failures=0
    for first,last in windows(missing):
        time.sleep(0.85)
        try:
            response=requests.get(PC_URL,params={'queryStartDate':first.strftime('%Y/%m/%d'),
                'queryEndDate':last.strftime('%Y/%m/%d')},timeout=(5,15))
            response.raise_for_status()
            merge(parse_pc(response.content,first,last))
            failures=0
        except (requests.RequestException,ValueError,TypeError,KeyError,IndexError) as e:
            print('TXO update failed:',first,last,e)
            failures+=1
            if failures>=3:
                break
    print('TAIFEX coverage',len(dates),{k:sum(k in cache.get(d.isoformat(),{}) for d in dates) for k in ('pc','oi','vix')})
    return cache


if __name__=='__main__':
    update()

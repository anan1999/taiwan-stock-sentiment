"""Optional TWSE unadjusted closing prices."""
import json
import re
import sys
import time
from datetime import timedelta

from daily_common import atomic_write, report_day
from market_watch import CACHE, get


def refresh_stock(code):
    if not re.fullmatch('[0-9]{4,6}',code):
        raise ValueError(code)
    source_path=CACHE/'price_sources.json'
    source=json.loads(source_path.read_bytes()) if source_path.exists() else {}
    otc_path=CACHE/'lens'/'tpex.json'
    otc=json.loads(otc_path.read_bytes()) if otc_path.exists() else {}
    if source.get(code,{}).get('market')=='tpex' or (code not in source and code in otc.get('codes',{})):
        from otc_watch import refresh_stock as refresh_otc
        return refresh_otc(code,root=CACHE.parent)
    dest = CACHE/'prices'/f'{code}.json'
    prices = json.loads(dest.read_bytes()) if dest.exists() else {}
    previous = (report_day().replace(day=1)-timedelta(days=1)).strftime('%Y%m')
    for path in sorted(CACHE.glob('[0-9]'*6+'.json'),reverse=True):
        month = path.stem
        if month < previous and set(json.loads(path.read_bytes())).issubset(prices):
            continue
        time.sleep(2)
        try:
            info = get('https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY',
                       date=month+'01',stockNo=code,response='json')
            for r in info['data']:
                y,m,d = map(int,r[0].split('/'))
                if f'{y+1911}{m:02}'==month and r[6]!='--':
                    prices[f'{y+1911}-{m:02}-{d:02}'] = [float(r[6].replace(',','')),int(r[1].replace(',','')),int(r[2].replace(',',''))]
            atomic_write(dest,json.dumps(prices))
        except Exception as error:
            print(code,month,error)
    print(code,len(prices))


if __name__=='__main__':
    for code in sys.argv[1:] or ['2330']:
        refresh_stock(code)


"""Daily TWSE market totals. Reports dated 09:00 can only use prior closes."""
import json
import time
from bisect import bisect_left
from market_watch import CACHE, get
from daily_common import atomic_write

PATH = CACHE/'flows.json'


def integer(s):
    return int(s.replace(',', ''))


def parse(fund, margin, day):
    if any(d.get('date') != day or d.get('stat') != 'OK' for d in [fund,margin]):
        raise ValueError('Date mismatch or no data')
    traders = {r[0]:integer(r[-1]) for r in fund['data']}
    foreign = next(v for k,v in traders.items() if k.startswith('外資及陸資'))
    dealer = sum(v for k,v in traders.items() if k.startswith('自營商'))
    credit = {r[0]:[integer(r[-1]),integer(r[-1])-integer(r[-2])] for r in margin['tables'][0]['data']}
    money = credit['融資金額(仟元)']
    return [foreign,traders['投信'],dealer,money[0]*1000,money[1]*1000,*credit['融券(交易單位)']]


def update(history=False):
    dates = sorted(d for p in CACHE.glob('[0-9]'*6+'.json') for d in json.loads(p.read_bytes()))
    flows = json.loads(PATH.read_bytes()) if PATH.exists() else {}
    targets = set(dates[-20:])
    if history:
        for r in json.loads((CACHE/'summary.json').read_bytes())['rows']:
            i = bisect_left(dates,r[0])
            if i:
                targets.add(dates[i-1])
    failures = 0
    for date in sorted(targets-set(flows),reverse=True):
        day = date.replace('-','')
        try:
            time.sleep(1.1)
            fund = get('https://www.twse.com.tw/rwd/zh/fund/BFI82U',type='day',dayDate=day,response='json')
            time.sleep(1.1)
            margin = get('https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN',date=day,response='json',selectType='MS')
            flows[date] = parse(fund,margin,day)
            atomic_write(PATH,json.dumps(flows))
            failures=0
        except Exception as e:
            print(date,e)
            failures+=1
            if failures>=3:
                break
    print('TWSE flow dates:',len(flows))


if __name__=='__main__':
    import sys
    update('--history' in sys.argv)


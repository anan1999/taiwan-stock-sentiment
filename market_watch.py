"""Public issuer names and TWSE monthly market series, cached locally."""
import json
import time
from datetime import timedelta
import requests
from daily_common import ROOT, atomic_write, report_day

CACHE = ROOT / 'watch_cache'
LISTED = 'https://openapi.twse.com.tw/v1/opendata/t187ap03_L'
OTC = 'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O'
MARKET = 'https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK'


def get(url, **params):
    r = requests.get(url, params=params, timeout=(5, 15))
    r.raise_for_status()
    return json.loads(r.content)


def refresh():
    today = report_day()
    path = CACHE / 'names.json'
    try:
        names = {r['公司代號']:r['公司簡稱'] for r in get(LISTED)}
        names.update({r['SecuritiesCompanyCode']:r['CompanyAbbreviation'] for r in get(OTC)})
        if len(names) > 1000:
            atomic_write(path, json.dumps(names, ensure_ascii=False))
    except Exception as error:
        print('Issuer update failed:', error)
        if not path.exists():
            raise
    first = min(f.stem for f in (ROOT/'data').glob('????????.json') if f.stem.isdigit())
    # Bootstrap the prior close and the 20-session benchmark before a new month opens.
    first = min(first, (today-timedelta(days=60)).strftime("%Y%m%d"))
    for y in range(today.year, int(first[:4])-1, -1):
        for m in range(12,0,-1):
            month = f'{y}{m:02}'
            if not first[:6] <= month <= today.strftime('%Y%m'):
                continue
            path = CACHE / (month+'.json')
            if path.exists() and month < (today.replace(day=1) - timedelta(days=1)).strftime('%Y%m'):
                continue
            time.sleep(2)
            try:
                rows = get(MARKET,date=month+'01',response='json')['data']
                series = {}
                for row in rows:
                    year,mm,dd = map(int,row[0].split('/'))
                    key = f'{year+1911}-{mm:02}-{dd:02}'
                    if key.replace('-','')[:6]!=month:
                        raise ValueError(key)
                    series[key] = [float(row[4].replace(',','')),int(row[1].replace(',','')),int(row[2].replace(',',''))]
                if series:
                    atomic_write(path,json.dumps(series))
                    print(month,len(series))
            except Exception as error:
                print('No market update',month,error)


if __name__ == '__main__':
    refresh()


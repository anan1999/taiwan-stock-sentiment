"""Build an isolated, deterministic dashboard from invented observations only."""
from datetime import date, timedelta

from daily_common import ROOT, atomic_write
from dashboard import render_html, validate

OUTPUT = ROOT / ".ci-synthetic" / "dashboard.html"
DAYS = 22 * 7


def synthetic_data():
    names = {"T001": "合成甲", "T002": "合成乙"}
    data = {
        "synthetic": True, "updated": "synthetic · 合成測試資料",
        "files": 0, "duplicates": 0, "issues": [], "names": names,
        "sectors": {"T001": "模擬甲業", "T002": "模擬乙業"},
        "stocks": {code: {} for code in names},
        "market": {}, "options": {}, "flows": {}, "rows": [],
    }
    for i in range(DAYS):
        day = date(2024, 1, 1) + timedelta(days=i)
        key = day.isoformat()
        if day.weekday() < 5:
            price = 100 + i + i % 13
            data["market"][key] = [price, 1000000, price * 1000000]
            for offset, quotes in enumerate(data["stocks"].values()):
                close = price + offset * 20
                quotes[key] = [close, 20000, close * 20000]
            data["flows"][key] = [i * 1000, -5000, 1000, 10**9, 5000, 500, -2]
            data["options"][key] = {"vix": 15 + i % 9, "pc": 80 + i % 15, "oi": 90 + i % 20}

        # The final observation doubles volume and diverges from prior comment scores.
        final = i == DAYS - 1
        for j in range(12 if final else 6):
            code = "T001" if j % 2 == 0 else "T002"
            score = (i * 7 + j) % 101 - 50
            argument = {"kind": "模擬分類", "horizon": "短期", "confidence": "中",
                        "evidence": f"合成論點 {key} {j}，測試文字 <範例>。"}
            data["rows"].append([
                key, f"合成標題 {names[code]} {j}", [code],
                [4 + i % 4, 1, 1, 1], [0, 9, 1, 0] if final else [5, 2, 2, 1],
                10, 4, 3, "synthetic", [2 + i % 3, 5 - i % 3, 2, 1],
                score, {code: score}, argument, [2, 1, 1],
            ])
    last=data["rows"][-1][0]
    data["events"]={"items":[
        {"id":"synthetic-announcement","source":"TWSE","kind":"announcement","title":"合成事件 <範例>","codes":["T001"],
         "published_at":last+"T08:00:00+08:00","fetched_at":last+"T08:30:00+08:00","url":"https://mops.twse.com.tw/mops/#/web/t05st01"},
        {"id":"synthetic-news","source":"NEWS","kind":"news","title":"合成新聞","codes":[],
         "published_at":last+"T10:00:00+08:00","fetched_at":last+"T10:30:00+08:00","url":"https://www.cna.com.tw/news/afe/000000000000.aspx"}],
        "sources":{"TWSE":{"status":"ok","updated_at":last+"T08:30:00+08:00","count":1,"error":None},
                   "NEWS":{"status":"ok","updated_at":last+"T10:30:00+08:00","count":1,"error":None}}}
    import pattern_watch
    counts=dict.fromkeys(pattern_watch.COUNT_NAMES,0)
    limits=dict.fromkeys((*pattern_watch.LIMIT_NAMES,*pattern_watch.SOURCE_LIMIT_NAMES,'unsupported_dashboard_rows','unmatched_dashboard_rows'),0)
    data['patterns']={'schema_version':1,'counts':counts,'settings':dict(pattern_watch.DEFAULTS),
                      'limits':dict(limits,near_truncated=False),
                      'checked_rows':[str(i) for i in range(len(data['rows']))],
                      'rows':{str(len(data['rows'])-1):['near_duplicate'],str(len(data['rows'])-2):['exact_duplicate','rapid_posts']}}
    data['issuerMarkets']={'T001':'twse','T002':'tpex'}
    data['sectorTrading']={'schema_version':1,'days':{},'sources':{
        'twse':{'status':'ok','updated_at':last+'T15:00:00+08:00','error':None},
        'tpex':{'status':'ok','updated_at':last+'T15:00:00+08:00','error':None}}}
    for i,day in enumerate(sorted(data['market'])):
        pair={}
        for board,name in [('twse','模擬甲業'),('tpex','模擬乙業')]:
            pair[board]={'day':day,'classification_id':'synthetic-'+board,'total_amount':10000000000,
                         'total_shares':1000000,'coverage':({'matched_codes':1,'issuer_codes':1,'unmatched_securities':0,'unmatched_amount':0,'unmatched_shares':0,'raw_amount':10000000000,'raw_shares':1000000} if board=='twse' else {'reported_sectors':2}),'classification_as_of':day,
                         'sectors':{name:{'amount':(40+i%20)*100000000,'shares':500000,'stocks':1},
                                    '模擬共用業':{'amount':(60-i%20)*100000000,'shares':500000,'stocks':1}}}
        data['sectorTrading']['days'][day]=pair
    data['totalReturn']={'schema_version':1,'series':{day:values[0]*(2+i/10000)
        for i,(day,values) in enumerate(sorted(data['market'].items()))},
        'source':{'status':'ok','updated_at':last+'T16:00:00+08:00','error':None},
        'coverage':{'market_days':len(data['market']),'matched_days':len(data['market'])}}
    from skew_math import DEFAULTS
    data['optionSkew']={'schema_version':1,'days':{},'source':{'status':'ok','updated_at':last+'T16:00:00+08:00','error':None},'coverage':{}}
    for i,day in enumerate(sorted(data['market'])):
        node={'kind':'P','strike':100,'bid':3,'ask':3.1,'volume':100,'open_interest':200,'iv':.3,'delta':-.25}
        data['optionSkew']['days'][day]={'status':'ok','day':day,'contract':'202406','expiry':'2024-06-19',
            'days_to_expiry':10,'forward':105,'forward_bid':104.9,'forward_ask':105.1,'rate':0,
            'call_iv25':.2,'put_iv25':.3+(i%5)/100,'skew_pp':100*((.3+(i%5)/100)-.2),'call_nodes':[dict(node,kind='C',strike=110,iv=.2,delta=.25)],
            'put_nodes':[dict(node,iv=.3+(i%5)/100)],'smile':[],'counts':{'valid_quotes':30,'selected_quotes':40},'settings':dict(DEFAULTS),'reason':None}
    data['health']={'schema_version':1,'status':'attention','last_check':last+'T16:00:00+08:00','issues':[{'job':'backfill','kind':'job_failure'}],'events':[{'at':last+'T16:00:00+08:00','job':'daily','kind':'job_recovered','delivery':'accepted'}],'native_enabled':True,'native':{'status':'accepted','history_match':True,'display':'unverified'}}
    from research_family import default_plan
    members=[dict(spec,status='untestable',reason='no_eligible_data',trades=0,net=None,benchmark=None,mean_excess=None,raw_p=None,holm_p=None,by_q=None) for spec in default_plan()['members']]
    members[0].update(status='tested',reason=None,trades=12,net=.2,benchmark=.1,mean_excess=.001,raw_p=1/65536,holm_p=432/65536,by_q=.043814343695950116)
    data['researchFamily']={'schema_version':1,'status':'available','as_of':last+'T16:00:00+08:00','risk_window_start':min(data['market']),'risk_window_end':last,'summary':{'planned':432,'tested':1,'untestable':431,'holm_rejections':1,'by_rejections':1},'members':members}
    data['emotionAlerts']={'schema_version':1,'status':'attention','report_day':last,'last_check':last+'T16:00:00+08:00','native_enabled':True,'native':{'status':'accepted','history_match':True,'display':'unverified'},'events':[{'scope':'market','id':'change','day':last,'at':last+'T16:00:00+08:00','delivery':'accepted'}]}
    from actions_math import compute as compute_actions
    quote_days=sorted(data['market']);event_day=quote_days[-40];prior=quote_days[quote_days.index(event_day)-1]
    corporate_event={'day':event_day,'code':'1001','board':'twse','kind':'dividends','pre_close':data['market'][prior][0],'reference':data['market'][prior][0]-3,'cash':3,'shares':1,'unsupported_reason':None,'source':'twse_dividends'}
    theory=compute_actions(data['market'],[corporate_event],coverage_complete=True,code='1001',board='twse')
    theory.update(board='twse',source_complete=True,missing_count=0,events=[dict(corporate_event,unsupported=False)])
    data['names']['1001']='合成權息公司'
    data['corporateActions']={'schema_version':1,'as_of':last+'T16:00:00+08:00','status':'available','codes':{'1001':theory}}
    return data


if __name__ == "__main__":
    fixture = synthetic_data()
    # Exercise the real alert DTO with invented data and a transport stub only.
    import json
    from datetime import datetime
    from tempfile import TemporaryDirectory
    from emotion_alerts import DEFAULTS, run as check_emotions
    with TemporaryDirectory() as temporary:
        from pathlib import Path
        root=Path(temporary)
        stamp=fixture['rows'][-1][0]+'T16:00:00+08:00'
        atomic_write(root/'dashboard.html','<script id="data" type="application/json">'+json.dumps(fixture).replace('<',r'\u003c')+'</script>')
        atomic_write(root/'watch_cache/daily_status.json',json.dumps({'ok':True,'time':stamp,'steps':[{'stage':'crawl','exit_code':0},{'stage':'dashboard','exit_code':0}]}))
        atomic_write(root/'watch_cache/automation/emotion_config.json',json.dumps({**DEFAULTS,'native_enabled':True}))
        fixture['emotionAlerts']=check_emotions(root=root,now=datetime.fromisoformat(stamp),sender=lambda payload:{'status':'accepted','history_match':True})
        assert fixture['emotionAlerts']['status']=='attention'
        assert fixture['emotionAlerts']['native']['status']=='accepted'
        assert len(fixture['emotionAlerts']['events'])==3
    validate(fixture)
    atomic_write(OUTPUT, render_html(fixture))
    print(f"Synthetic dashboard: {OUTPUT.relative_to(ROOT)}, {DAYS} days, {len(fixture['rows'])} rows")

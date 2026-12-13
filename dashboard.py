"""Local report coordinator. Only publish a fully validated snapshot."""
import argparse
import json
from datetime import datetime
from time import perf_counter
from pathlib import Path
from daily_common import ROOT, atomic_write, TAIPEI
from market_watch import CACHE, refresh
from stock_watch import refresh_stock
import flows
import futures_watch
import event_sources
import pattern_watch
import sector_watch
import total_return
import option_skew
import health_notifications
import emotion_alerts
import actions_report
import corporate_actions
import research_family_runner
import derivatives
import market_lens
import math

STEPS=[]


def event_source_failures(data):
    sources=data.get("sources",{}) if isinstance(data,dict) else {}
    return [name for name in event_sources.URLS if sources.get(name,{}).get("status")!="ok"]


def sector_source_failures(data):
    sources=data.get('sources',{}) if isinstance(data,dict) else {}
    return [board for board in ('twse','tpex') if not isinstance(sources.get(board),dict)
            or sources[board].get('status')=='unavailable' or sources[board].get('error')]


def total_return_source_failure(data):
    source=data.get('source',{}) if isinstance(data,dict) else {}
    return not isinstance(source,dict) or source.get('status') not in ('ok','partial') or bool(source.get('error'))


def refresh_corporate_actions():
    try:
        return corporate_actions.refresh(root=ROOT,max_requests=12)
    except OSError:
        return {'codes':{},'errors':['cache_unavailable']}


def run(name,fn,*args):
    started=perf_counter()
    record={'stage':name,'time':datetime.now(TAIPEI).isoformat(timespec='seconds')}
    STEPS.append(record)
    try:
        value=fn(*args)
        record['result']='ok'
        if name=='corporate_actions' and (not isinstance(value,dict) or value.get('errors')):
            record['result']='SourceUnavailable'
            record['sources_failed']=['corporate_actions']
        if name in ('event_sources','sector_trading','total_return','option_skew'):
            failures=(event_source_failures(value) if name=='event_sources' else sector_source_failures(value) if name=='sector_trading' else (['taifex' if name=='option_skew' else 'twse'] if total_return_source_failure(value) else []))
            if failures:
                record['result']='SourceUnavailable'
                record['sources_failed']=failures
        return value
    except Exception as e:
        record['result']=type(e).__name__
        raise
    finally:
        record['seconds']=round(perf_counter()-started,2)
        atomic_write(CACHE/'last_run.json',json.dumps(STEPS,indent=2,ensure_ascii=False))


def load_issuer_markets(root=ROOT):
    root=Path(root)
    markets={}
    supported=set(market_lens.INDUSTRIES)|set(market_lens.INDUSTRIES.values())
    for board in ('tpex','twse'):
        try:
            meta=json.loads((root/'watch_cache'/'lens'/f'{board}.json').read_bytes())
            codes=meta.get('codes') if isinstance(meta,dict) else None
            if not isinstance(codes,dict):
                continue
            for code,industry in codes.items():
                if (isinstance(code,str) and len(code)==4 and code.isascii() and code.isdigit()
                        and isinstance(industry,str) and industry in supported):
                    markets[code]=board
        except (OSError,ValueError,RecursionError):
            continue
    return markets


def validate_patterns(patterns,total):
    allowed={'exact_duplicate','near_duplicate','rapid_posts','shared_burst'}
    keys={'schema_version','rows','checked_rows','counts','limits','settings'}
    if not isinstance(patterns,dict) or set(patterns)!=keys or patterns['schema_version']!=1:
        raise ValueError('Invalid pattern schema')
    if patterns['settings']!=pattern_watch.DEFAULTS:
        raise ValueError('Invalid pattern settings')
    for fields,names in ((patterns['counts'],pattern_watch.COUNT_NAMES),
                         (patterns['limits'],(*pattern_watch.LIMIT_NAMES,*pattern_watch.SOURCE_LIMIT_NAMES,
                                              'unsupported_dashboard_rows','unmatched_dashboard_rows'))):
        extra={'near_truncated'} if fields is patterns['limits'] else set()
        if (not isinstance(fields,dict) or set(fields)!=set(names)|extra
                or any(type(fields[k]) is not int or fields[k]<0 for k in names)):
            raise ValueError('Invalid pattern counts')
    if type(patterns['limits']['near_truncated']) is not bool:
        raise ValueError('Invalid pattern limits')
    checked=patterns['checked_rows']
    valid={str(i) for i in range(total)}
    if (not isinstance(checked,list) or any(not isinstance(i,str) for i in checked)
            or len(set(checked))!=len(checked) or set(checked)-valid or not isinstance(patterns['rows'],dict)):
        raise ValueError('Invalid pattern coverage')
    for index,flags in patterns['rows'].items():
        if (index not in set(checked) or not isinstance(flags,list) or not flags
                or any(not isinstance(flag,str) or flag not in allowed for flag in flags)
                or len(set(flags))!=len(flags)):
            raise ValueError('Invalid content pattern flags')


def validate(data):
    if not data['rows'] or not data['market'] or 'ids' in data:
        raise ValueError('Missing series or internal ids exposed')
    for r in data['rows']:
        if (len(r)!=14 or sum(r[9])!=r[5] or r[5]<r[6]+r[7] or
                (r[10] is not None and not -100<=r[10]<=100)):
            raise ValueError('Invalid sentiment record')
        if len(r[13])!=3 or any(type(v)!=int or v<0 for v in r[13]) or sum(r[13])>r[5]:
            raise ValueError('Invalid comment cues')
        if set(r[11])-set(r[2]) or any(x is not None and not -100<=x<=100 for x in r[11].values()):
            raise ValueError('Stock attribution mismatch')
        if not isinstance(r[12],dict) or (r[12] and not all(isinstance(r[12].get(k),str) for k in ['kind','horizon','confidence','evidence'])):
            raise ValueError('Invalid argument schema')
    if 'patterns' in data:
        validate_patterns(data['patterns'],len(data['rows']))
    for date,values in data['options'].items():
        if date not in data['market'] or any(not math.isfinite(x) or x<0 for x in values.values() if x is not None):
            raise ValueError('Invalid options row')
    if any(len(v)!=3 or min(v)<=0 for v in data['market'].values()):
        raise ValueError('Invalid price or volume')
    for day,position in data.get('futures',{}).items():
        if (day not in data['market'] or not isinstance(position,dict)
            or any(type(position.get(k)) is not int for k in ('long','short','net'))
            or min(position['long'],position['short'])<0
            or position['long']-position['short']!=position['net']):
            raise ValueError('Invalid futures position')
    if any(len(v)!=7 or k not in data['market'] for k,v in data['flows'].items()):
        raise ValueError('Flow date mismatch')


def render_html(data):
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).replace('<',r'\u003c')
    template=(ROOT/'watch.html').read_text(encoding='utf8')
    script='\n'.join((ROOT/name).read_text(encoding='utf8') for name in ('signals.js','regimes.js','watchlist.js','observation.js','events.js','patterns.js','sector_rotation.js','total_return_view.js','skew_view.js','health_view.js','family_view.js','emotion_view.js','actions_view.js'))
    html=template.replace('/*SIGNALS*/',script+'\n'+(ROOT/'insights.js').read_text(encoding='utf8')).replace('__DATA__',payload)
    return html


def publish(review=False):
    import stance,tone,aspects,arguments_local
    data=json.loads((CACHE/'summary.json').read_bytes())
    run('content_patterns',pattern_watch.enrich,data)
    data['optionSkew']=option_skew.load()
    data['health']=health_notifications.load()
    data['emotionAlerts']=emotion_alerts.load()
    data['corporateActions']=actions_report.build()
    data['totalReturn']=total_return.load()
    data['sectorTrading']=sector_watch.load()
    data['issuerMarkets']=load_issuer_markets()
    data['events']=event_sources.load_events()
    data['stocks']={p.stem:json.loads(p.read_bytes()) for p in (CACHE/'prices').glob('*.json') if p.stem.isdigit()}
    data['flows']=json.loads(flows.PATH.read_bytes()) if flows.PATH.exists() else {}
    future_path=CACHE/'futures.json'
    data['futures']=json.loads(future_path.read_bytes()) if future_path.exists() else {}
    source_path=CACHE/'price_sources.json'
    data['priceSources']=json.loads(source_path.read_bytes()) if source_path.exists() else {}
    data['options']=json.loads(derivatives.PATH.read_bytes()) if derivatives.PATH.exists() else {}
    arguments={'ids':data['ids'],'rows':[r.copy() for r in data['rows']],'names':data['names']}
    lens=run('market_lens',market_lens.enrich,data)
    data['sectors']=lens['sectors']
    run('extract_arguments',arguments_local.enrich,arguments)
    import review_arguments
    try:
        run('local_second_opinion',review_arguments.review,arguments,review)
    except (OSError,ImportError,RuntimeError,ValueError,KeyError) as exc:
        print('Optional local second opinion unavailable:',type(exc).__name__)
    run('comment_stance',stance.enrich,data)
    run('title_finbert',tone.enrich,data)
    run('stock_clauses',aspects.enrich,dict(data,ids=arguments['ids']))
    for row,source,cues in zip(data['rows'],arguments['rows'],lens['cues'],strict=True):
        if len(source)!=10 or row[:9]!=source[:9]:
            raise ValueError('Argument alignment mismatch')
        row.extend([source[9],cues])
    data['researchFamily']=research_family_runner.load_summary(dashboard=data)
    run('quality_checks',validate,data)
    html=render_html(data)
    run('publish',atomic_write,ROOT/'dashboard.html',html)
    print('Articles, comments, days, issues, flow dates:',len(data['rows']),sum(r[5] for r in data['rows']),
          len(set(r[0] for r in data['rows'])),len(data['issues']),len(data['flows']))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--refresh',action='store_true')
    parser.add_argument('--publish-only',action='store_true')
    parser.add_argument('--no-local-review',action='store_true')
    args=parser.parse_args()
    if args.refresh:
        run('market',refresh)
        event_result=run('event_sources',event_sources.update)
        run('options',derivatives.update)
        run('futures',futures_watch.update)
        run('sector_mapping',market_lens.refresh)
        sector_result=run('sector_trading',sector_watch.update)
        total_return_result=run('total_return',total_return.update)
        skew_result=run('option_skew',option_skew.update)
        for code in {'2330',*(p.stem for p in (CACHE/'prices').glob('*.json'))}:
            run('stock_'+code,refresh_stock,code)
        # Source gaps stay explicit in the action panel; collection continues.
        run('corporate_actions',refresh_corporate_actions)
    if not args.publish_only:
        from watch_data import build
        run('read_and_score',build)
    if args.refresh:
        run('flow_data',flows.update,True)
    publish(review=args.refresh and not args.no_local_review)
    if args.refresh and (event_source_failures(event_result) or sector_source_failures(sector_result) or total_return_source_failure(total_return_result) or total_return_source_failure(skew_result)):
        raise SystemExit(1)


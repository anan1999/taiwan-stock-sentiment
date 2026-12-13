"""Indicative monthly TXO 25-delta skew from paired general-session quote mids."""
import math
import re
from datetime import date, datetime, time
from daily_common import TAIPEI

DEFAULTS={'rate':0.0,'min_days':2.0,'max_days':60.0,'max_relative_spread':0.2,
          'max_future_spread':0.001,'min_volume':1,'min_open_interest':1,
          'max_delta_gap':0.15,'target_delta':0.25}


def _finite(value):
    try:return type(value) in (int,float) and math.isfinite(value)
    except OverflowError:return False


def _day(value):
    if type(value) is date:return value.isoformat()
    if not isinstance(value,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',value):
        raise ValueError('Expected an ISO date')
    return date.fromisoformat(value).isoformat()


def _model(F,K,t,vol,kind,rate):
    if (kind not in ('C','P') or not all(_finite(x) for x in (F,K,t,vol,rate))
            or F<=0 or K<=0 or not 0<t<=10 or not 0<vol<=5 or not -.25<=rate<=.25):
        raise ValueError('Invalid Black-76 model input')


def _cdf(x):return .5*math.erfc(-x/math.sqrt(2))


def black76_price(F,K,t,vol,kind,rate=0.0):
    _model(F,K,t,vol,kind,rate)
    width=vol*math.sqrt(t)
    if width==0:raise ValueError('Black-76 width outside numeric range')
    d1=(math.log(F)-math.log(K))/width+.5*width
    d2=d1-width
    undiscounted=(F*math.erf(width/(2*math.sqrt(2))) if F==K else
                  F*_cdf(d1)-K*_cdf(d2) if kind=='C' else K*_cdf(-d2)-F*_cdf(-d1))
    price=undiscounted*math.exp(-rate*t)
    if not _finite(price):raise ValueError('Black-76 price outside numeric range')
    return max(0.0,price)


def black76_delta(F,K,t,vol,kind):
    _model(F,K,t,vol,kind,0.0)
    width=vol*math.sqrt(t)
    if width==0:raise ValueError('Black-76 width outside numeric range')
    d1=(math.log(F)-math.log(K))/width+.5*width
    return _cdf(d1) if kind=='C' else -_cdf(-d1)


def implied_vol(price,F,K,t,kind,rate=0.0):
    _model(F,K,t,1.0,kind,rate)
    if not _finite(price):raise ValueError('Invalid option premium')
    discount=math.exp(-rate*t)
    lower=discount*max(F-K if kind=='C' else K-F,0)
    upper=discount*(F if kind=='C' else K)
    if not lower<price<upper:return None
    if price<=16*math.ulp(price):return None
    lo,hi=0.0,5.0
    if price>black76_price(F,K,t,hi,kind,rate):return None
    for _ in range(100):
        mid=(lo+hi)/2
        value=black76_price(F,K,t,mid,kind,rate)
        if abs(value-price)<=max(math.ulp(price)*8,abs(price)*1e-12):return mid
        if value<price:lo=mid
        else:hi=mid
    candidate=(lo+hi)/2
    return candidate if abs(black76_price(F,K,t,candidate,kind,rate)-price)<=max(math.ulp(price)*8,abs(price)*1e-10) else None


def _config(config):
    if set(config)-set(DEFAULTS):raise ValueError('Unknown skew setting')
    settings=dict(DEFAULTS,**config)
    numeric=('rate','min_days','max_days','max_relative_spread','max_future_spread','max_delta_gap','target_delta')
    if not all(_finite(settings[k]) for k in numeric):raise ValueError('Invalid skew setting')
    if not (-.25<=settings['rate']<=.25 and 0<=settings['min_days']<settings['max_days']<=365
            and 0<settings['max_relative_spread']<=1 and 0<settings['max_future_spread']<=.1
            and 0<settings['max_delta_gap']<=1 and 0<settings['target_delta']<.5):
        raise ValueError('Invalid skew setting range')
    if any(type(settings[k]) is not int or settings[k]<0 for k in ('min_volume','min_open_interest')):
        raise ValueError('Invalid liquidity threshold')
    return settings


def _month(row,day):
    if not isinstance(row,dict) or _day(row.get('day'))!=day:raise ValueError('Quote date mismatch')
    month=row.get('month')
    if not isinstance(month,str):raise ValueError('Missing contract month')
    if not re.fullmatch(r'[0-9]{6}',month):return None
    date(int(month[:4]),int(month[4:]),1)
    return month


def _mid(row,relative,settings):
    bid,ask=row.get('bid'),row.get('ask')
    if not (_finite(bid) and _finite(ask) and 0<bid<=ask):return None
    if any(type(row.get(k)) is not int or row[k]<settings[threshold]
           for k,threshold in (('volume','min_volume'),('open_interest','min_open_interest'))):return None
    mid=bid+(ask-bid)/2
    if not _finite(mid) or mid<=0:return None
    spread=(ask-bid)/mid
    return mid if spread<=relative or math.isclose(spread,relative,rel_tol=1e-12,abs_tol=1e-15) else None


def _interpolate(points,target,gap,kind):
    ordered=sorted(points,key=lambda x:(abs(x['delta']),x['strike']))
    exact=[x for x in ordered if abs(abs(x['delta'])-target)<=1e-9]
    if exact:return exact[0]['iv'],[exact[0].copy()]
    low=[x for x in ordered if abs(x['delta'])<target]
    high=[x for x in ordered if abs(x['delta'])>target]
    if not low or not high:return None,[]
    a,b=low[-1],high[0]
    da,db=abs(a['delta']),abs(b['delta'])
    if db-da>gap+1e-12:return None,[]
    if (kind=='C' and a['strike']<=b['strike']) or (kind=='P' and a['strike']>=b['strike']):return None,[]
    w=(target-da)/(db-da)
    return a['iv']*(1-w)+b['iv']*w,[a.copy(),b.copy()]


def compute_skew(options,futures,day,**config):
    day=_day(day);settings=_config(config)
    if not isinstance(options,list) or not isinstance(futures,list):raise ValueError('Expected quote lists')
    counts=dict(option_rows=len(options),future_rows=len(futures),monthly_contracts=0,
                selected_quotes=0,valid_quotes=0,rejected_quotes=0,excluded_non_otm=0,
                non_monthly_options=0,non_monthly_futures=0)
    option_months={};future_months={};seen=set()
    for row in options:
        month=_month(row,day)
        if month is None:counts['non_monthly_options']+=1;continue
        expiry=_day(row.get('expiry'))
        if expiry[:7].replace('-','')!=month:raise ValueError('Option expiry and month mismatch')
        if row.get('kind') not in ('C','P') or not _finite(row.get('strike')) or row['strike']<=0:
            raise ValueError('Invalid option identity')
        key=(month,row['kind'],row['strike'])
        if key in seen:raise ValueError('Duplicate option identity')
        seen.add(key)
        if month in option_months and option_months[month][0]!=expiry:raise ValueError('Conflicting option expiries')
        option_months.setdefault(month,(expiry,[]))[1].append(row)
    for row in futures:
        month=_month(row,day)
        if month is None:counts['non_monthly_futures']+=1;continue
        if month in future_months:raise ValueError('Duplicate futures month')
        if row.get('expiry') is not None:_day(row['expiry'])
        future_months[month]=row
    counts['monthly_contracts']=len(option_months)
    result=dict(status='insufficient',day=day,contract=None,expiry=None,forward=None,
                forward_bid=None,forward_ask=None,t_years=None,days_to_expiry=None,rate=settings['rate'],
                call_iv25=None,put_iv25=None,skew_pp=None,call_nodes=[],put_nodes=[],smile=[],
                counts=counts,settings=settings,reason='no_matching_month')
    close=datetime.combine(date.fromisoformat(day),time(13,45),TAIPEI)
    candidates=[]
    for month,(expiry,quotes) in option_months.items():
        remaining=(datetime.combine(date.fromisoformat(expiry),time(13,30),TAIPEI)-close).total_seconds()/86400
        if settings['min_days']<=remaining<=settings['max_days'] and month in future_months:
            candidates.append((expiry,month,remaining,quotes))
    if not candidates:return result
    expiry,month,remaining,quotes=min(candidates,key=lambda x:(x[0],x[1]))
    future=future_months[month]
    result.update(contract=month,expiry=expiry,days_to_expiry=remaining,t_years=remaining/365)
    if future.get('expiry') is not None and _day(future['expiry'])!=expiry:
        result['reason']='expiry_mismatch';return result
    F=_mid(future,settings['max_future_spread'],settings)
    if F is None:result['reason']='invalid_future_quote';return result
    result.update(forward=F,forward_bid=future['bid'],forward_ask=future['ask'])
    points={'C':[],'P':[]}
    for row in sorted(quotes,key=lambda x:(x['kind'],x['strike'])):
        counts['selected_quotes']+=1
        mid=_mid(row,settings['max_relative_spread'],settings)
        if mid is None:counts['rejected_quotes']+=1;continue
        K,kind=row['strike'],row['kind']
        if (kind=='C' and K<F) or (kind=='P' and K>F):
            counts['excluded_non_otm']+=1;continue
        iv=implied_vol(mid,F,K,result['t_years'],kind,settings['rate'])
        if iv is None:counts['rejected_quotes']+=1;continue
        delta=black76_delta(F,K,result['t_years'],iv,kind)
        point={key:row[key] for key in ('kind','strike','bid','ask','volume','open_interest')}
        point.update(iv=iv,delta=delta)
        points[kind].append(point);counts['valid_quotes']+=1
    result['smile']=points['P']+points['C']
    call,cn=_interpolate(points['C'],settings['target_delta'],settings['max_delta_gap'],'C')
    put,pn=_interpolate(points['P'],settings['target_delta'],settings['max_delta_gap'],'P')
    if call is None or put is None:
        result['reason']='unbracketed_delta';return result
    result.update(status='ok',call_iv25=call,put_iv25=put,skew_pp=100*(put-call),
                  call_nodes=cn,put_nodes=pn,reason=None)
    return result

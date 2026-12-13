"""Conservative target-specific scores, using explicit single-ticker clauses only."""
import hashlib
import importlib.util
import json
import re
from pathlib import Path
from daily_common import ROOT, atomic_write
from market_watch import CACHE
from watch_data import matcher, read_articles, parse_date, AMBIGUOUS
from stance import IRONY
import tone

SCORES = CACHE/'aspects_finbert_v1.json'
INDEX = CACHE/'aspects_index.json'
POSITIVE = re.compile('看好|看多|做多|作多|轉多|偏多|利多|上調評等|上修目標價|調升評等|強力買進|逢低買進')
NEGATIVE = re.compile('看壞|看空|放空|做空|作空|轉空|偏空|利空|下調評等|下修目標價|調降評等|強力賣出')
UNSURE = re.compile('不|未|沒|無法|否認|何時|怎麼|能否|是否|如果|若|假如|該買|該賣|別再|反向|不要|[?？]|比起|相比|優於|不如|相較|勝過|[多空]軍')
FINANCE = re.compile('營收|獲利|虧損|淨利|毛利|成長|衰退|市佔|訂單|股價|上漲|大漲|下跌|大跌|漲停|跌停|上修|下修|突破|創新[高低]|業績|暴跌|暴漲|崩盤|強勁|疲弱|增長|減少|年增|年減|月增|月減|反彈|財報|調高|調低|新高|新低|每股盈餘|寒冬|eps',re.I)


GENERIC = AMBIGUOUS | set('和成 資通 綠電 新產 全台 業強 台南 宏觀 信義 安心 卓越 無敵 及成 新建 和大 全國 中台 聯發 中天 東洋 建國 傳奇 穩得 橘子 冠軍 天宇 鳳凰 中電'.split())


def select(title,body,codes,find):
    """At most one model clause per stock. Explicit, unambiguous stance takes priority."""
    candidates={}
    directions={}
    for raw in (tone.normalize(title),body):
        text=re.sub(r'https?://\S+',' ',raw)
        for sentence in re.split(r'[。！!\n;；]|\s{2,}',text):
            if IRONY.search(sentence) or re.search('[?？]',sentence):
                continue
            for part in re.split(r'[，,]|(?:但是|然而|反觀|可是|不過|但)',sentence):
                part=part.strip()
                if not (4<=len(part)<=80) or UNSURE.search(part):
                    continue
                positive,negative=bool(POSITIVE.search(part)),bool(NEGATIVE.search(part))
                if not (positive or negative or FINANCE.search(part)):
                    continue
                targets=find(part)
                if len(targets)!=1 or targets[0] not in codes:
                    continue
                code=targets[0]
                if isinstance(codes,dict) and codes[code].rstrip('*') in GENERIC and code not in part:
                    continue
                if re.search('台股|美股|大盤|加權指數|那斯達克|台指期|道瓊|標普',part):
                    continue
                if positive or negative:
                    votes=directions.setdefault(code,set())
                    if positive: votes.add(100)
                    if negative: votes.add(-100)
                else:
                    candidates.setdefault(code,part)
    for code,votes in directions.items():
        candidates[code]=next(iter(votes)) if len(votes)==1 else None
    return candidates


def clauses(data):
    find=matcher(data['names'])
    cache=json.loads(INDEX.read_bytes()) if INDEX.exists() else {}
    version=hashlib.sha256(Path(__file__).read_bytes()+(ROOT/'watch_data.py').read_bytes()+
                           (ROOT/'stance.py').read_bytes()+json.dumps(data['names'],sort_keys=True).encode()).digest()
    records={}
    current={}
    for file in sorted((ROOT/'data').glob('????????.json'),reverse=True):
        digest=hashlib.sha256(version+file.read_bytes()).hexdigest()
        info=cache.get(file.name,{})
        if info.get('hash')!=digest:
            articles={}
            for item in read_articles(file,[]):
                try:
                    title=item['c_標題']
                    posted=parse_date(item['d_日期'])
                    uid=hashlib.sha256(str((posted.isoformat(),title,item.get('b_作者'))).encode()).hexdigest()[:24]
                    articles[uid]=select(title,item['f_內文'],data['names'],find)
                except (TypeError,ValueError,KeyError,AttributeError):
                    continue
            info={'hash':digest,'items':articles}
        current[file.name]=info
        records.update(info['items'])
    if cache!=current:
        atomic_write(INDEX,json.dumps(current,ensure_ascii=False))
    # The headline adapter removes ids. Recover only when the on-disk rows match.
    ids=data.get('ids')
    if ids is None and (CACHE/'summary.json').exists():
        saved=json.loads((CACHE/'summary.json').read_bytes())
        if [r[:9] for r in data['rows']]==saved['rows']:
            ids=saved.get('ids')
    imports={}
    if ids and any(isinstance(k,(tuple,list)) for k in ids):
        from social_api import batches
        for _,items in batches():
            for item in items:
                if item['source'] not in {'Threads','YouTube'}:
                    imports[item['source'],item['id']]=select(item['title'],item.get('body',''),data['names'],find)
    for row,uid in zip(data['rows'],ids or [None]*len(data['rows']),strict=True):
        if row[8] in {'Threads','YouTube'}:
            yield {}
        elif isinstance(uid,str) and uid in records:
            yield records[uid]
        else:
            if isinstance(uid,(tuple,list)) and tuple(uid) in imports:
                yield imports[tuple(uid)]
            else:
                yield select(row[1],'',data['names'],find)


def enrich(data):
    selected=list(clauses(data))
    saved=json.loads(SCORES.read_bytes()) if SCORES.exists() else {}
    needed={v for item in selected for v in item.values() if isinstance(v,str)}
    if tone.OUTPUT.exists():
        titles=json.loads(tone.OUTPUT.read_bytes())
        saved.update({v:titles[v] for v in needed if v in titles and v not in saved})
    pending=sorted(needed-saved.keys(),key=lambda x:(len(x),x))
    if pending:
        # Private module instance gives predict() a separate cache even during parallel builds.
        spec=importlib.util.spec_from_file_location('_aspects_tone',tone.__file__)
        model=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(model)
        model.OUTPUT=SCORES
        model.predict(pending,saved)
    for row,choices in zip(data['rows'],selected,strict=True):
        values={}
        for code in row[2]:
            value=choices.get(code)
            values[code]=saved[value] if isinstance(value,str) else value
        row.append(values)


if __name__=='__main__':
    data=json.loads((CACHE/'summary.json').read_bytes())
    enrich(data)
    results=[v for r in data['rows'] for v in r[-1].values() if v is not None]
    print(len(data['rows']),len(results),min(results),max(results))

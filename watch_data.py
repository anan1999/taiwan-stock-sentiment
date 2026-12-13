"""Aggregate locally. Never include authors, IPs or raw comments in the dashboard."""
import hashlib
from cutoff import eligible
import inspect
import json
import logging
import re
import runpy
from datetime import timedelta, datetime
from collections import Counter
import jieba

from daily_common import ROOT, atomic_write, TAIPEI
from calulate_sentiment_scores import EMOTIONS, DICT, load_lexicon
from market_watch import CACHE

parse_date = runpy.run_path(str(ROOT/'pttcrawler(daytime).py'))['parse_date']
EXTRA = ['看多 利多 漲停 噴出 大漲 起飛 反攻 轉強 創新高 賺錢 歐印',
         '看空 利空 跌停 崩盤 套牢 大跌 恐慌 轉弱 斷頭 破底',
         '割韭菜 坑殺 詐騙 垃圾股', '賠錢 慘賠 認賠 畢業了 虧損']
ALIASES = {'2330':['台積','臺積電','護國神山','TSMC'],'2317':['鴻海精密','富士康'],
           '2454':['發哥'],'2603':['長榮海運'],'0050':['元大台灣50'],'0056':['元大高股息'],
           '00878':['國泰永續高股息'],'00919':['群益台灣精選高息']}
AMBIGUOUS = set('至上 地球 大中 大將 幸福 互動 遠見 大華 力士 時報 正文 數字 巨大 國產 新興 國眾 新聞 聯合報 中華 世界 精華 聯合 全球 聯華 第一 國際 大眾 大同 大成 正大 振興 統一 安全 中央 系統 全新 中興 環球 方向 友好 三星 華夏 建設 經典 亞太 亞東 合作 生活 未來 新光 先進 中國 連接 台灣 台灣大 中美 亞馬遜 超級 創意 大量 亞光 東方 成功 台通 高端 中環 合一 南方 材料 中鼎'.split())


def read_articles(path, issues):
    text = path.read_text(encoding='utf-8-sig')
    try:
        items = json.loads(text)
        if isinstance(items,list) and items and all(isinstance(x,dict) for x in items):
            return items
    except ValueError:
        pass
    # Scan full article objects only, never nested comment objects.
    decoder = json.JSONDecoder()
    items = []
    end = 0
    for match in re.finditer(r'\{\s*"a_ID"\s*:',text):
        if match.start() >= end:
            try:
                row,end = decoder.raw_decode(text,match.start())
                items.append(row)
            except ValueError:
                continue
    issues.append(f'{path.name}：格式異常或空檔，取出 {len(items)} 筆完整物件')
    return items


def matcher(names):
    trie = {}
    for code,name in names.items():
        for word in [name.rstrip("*"),*ALIASES.get(code,[])]:
            if len(word)<2 or word in AMBIGUOUS:
                continue
            branch = trie
            for ch in word.upper():
                branch = branch.setdefault(ch,{})
            branch[''] = code

    def find(text):
        text = re.sub(r'https?://\S+',' ',text).upper()
        found = set()
        for m in re.finditer(r'(?<![\d.])(\d{4,6})(?![\d.%年月日元點億萬股張])',text):
            code = m[1]
            if code in names and not (1990<=int(code)<=2035 and names[code] not in text):
                found.add(code)
        skip = 0
        for i,ch in enumerate(text):
            if i < skip: continue
            if ch not in trie:
                continue
            node = trie[ch]
            best = node.get('')
            for pos,c in enumerate(text[i+1:i+24],i+1):
                if c not in node:
                    break
                node = node[c]
                if '' in node:
                    best = node['']
                    skip = pos+1
            if best:
                found.add(best)
        return sorted(found)
    return find


def make_scorer():
    jieba.setLogLevel(logging.ERROR)
    tok = jieba.Tokenizer()
    tok.cache_file = 'jieba.cache.new'
    tok.load_userdict(str(DICT/'自訂義.txt'))
    lex = load_lexicon()
    for label,words in zip(EMOTIONS,EXTRA):
        for w in words.split():
            tok.add_word(w,100000)
            lex[w] = label
    for w in (DICT/'自訂義stopwords.txt').read_text(encoding='utf-8-sig').splitlines():
        lex.pop(w,None)

    def score(text):
        tokens = tok.cut(re.sub(r'https?://\S+',' ',text))
        counts = Counter(lex[t] for t in tokens if t in lex)
        return [counts[k] for k in EMOTIONS]
    return score


def build():
    names = json.loads((CACHE/'names.json').read_bytes())
    for code,words in ALIASES.items():
        names.setdefault(code,words[0])
    find = matcher(names)
    score = make_scorer()
    version = hashlib.sha256()
    version.update((inspect.getsource(make_scorer)+repr(EXTRA)+inspect.getsource(parse_date)).encode())
    for p in [ROOT/'cutoff.py',ROOT/'calulate_sentiment_scores.py',
              DICT/'自訂義.txt',DICT/'自訂義stopwords.txt',DICT/'正面.csv',DICT/'負面.csv']:
        version.update(p.read_bytes())
    issues,rows = [],{}
    duplicates = 0
    files = sorted((ROOT/'data').glob('????????.json'),reverse=True)
    for i,file in enumerate(files):
        dest = CACHE/'scores'/file.name
        key = version.hexdigest()+hashlib.sha256(file.read_bytes()).hexdigest()
        saved = json.loads(dest.read_bytes()) if dest.exists() else {}
        # Reuse token counts if only the ticker dictionary changed.
        existing = {r[0]:r for r in saved.get('rows',[]) if saved.get('score_key')==key}
        names_key = hashlib.sha256((repr(sorted(names.items()))+repr(ALIASES)+
                                    repr(sorted(AMBIGUOUS))+inspect.getsource(matcher)).encode()).hexdigest()
        if saved.get('key')!=key+names_key:
            saved = dict(key=key+names_key,score_key=key,issues=[],rows=[])
            for item in read_articles(file,saved['issues']):
                try:
                    posted = parse_date(item['d_日期'])
                    day = ((posted-timedelta(hours=9)).date()+timedelta(days=1)).isoformat()
                    title,body = item['c_標題'],item['f_內文']
                    comments = [m for m in item['g_推文'].values() if eligible(posted,m)]
                    texts = [m['留言內容'] for m in comments]
                    votes = Counter(m['狀態'].strip() for m in comments)
                    identifier = hashlib.sha256(str((posted.isoformat(),title,item.get('b_作者'))).encode()).hexdigest()[:24]
                    if identifier in existing:
                        cached = existing[identifier]
                        cached[3] = find(title+'\n'+body)
                        saved['rows'].append(cached)
                        continue
                    saved['rows'].append([identifier,day,title,find(title+'\n'+body),score(title+'\n'+body),
                                          score('\n'.join(texts)),len(texts),votes['推'],votes['噓'],'PTT'])
                except (KeyError,AttributeError,TypeError,ValueError) as exc:
                    saved['issues'].append(f'{file.name}：略過一筆 {type(exc).__name__}')
            atomic_write(dest,json.dumps(saved,ensure_ascii=False))
        issues.extend(saved['issues'])
        for key,*row in saved['rows']:
            if key in rows:
                duplicates += 1
            rows[key] = row
        if i%20==0:
            print(i,len(rows),flush=True)
    from social_api import batches
    for file,items in batches():
        for item in items:
            timestamp = datetime.fromisoformat(item['timestamp'])
            if timestamp.tzinfo is None:
                raise ValueError('Missing timezone: '+file.name)
            day = ((timestamp.astimezone(TAIPEI)-timedelta(hours=9)).date()+timedelta(days=1)).isoformat()
            title,body = item['title'],item.get('body','')
            comments = item.get('comments',[])
            rows[(item['source'],item['id'])] = [day,title,find(title+'\n'+body),score(title+'\n'+body),
                                                score('\n'.join(comments)),len(comments),0,0,item['source']]
    market = {}
    for file in CACHE.glob('[0-9]'*6+'.json'):
        market.update(json.loads(file.read_bytes()))
    data = dict(ids=list(rows),rows=list(rows.values()),names=names,market=market,issues=issues,duplicates=duplicates,
                files=len(files),updated=datetime.now(TAIPEI).strftime('%Y/%m/%d %H:%M'))
    atomic_write(CACHE/'summary.json',json.dumps(data,ensure_ascii=False,separators=(',',':')))
    print(len(rows),len(issues),duplicates,len(names),len(market))


if __name__ == '__main__':
    build()


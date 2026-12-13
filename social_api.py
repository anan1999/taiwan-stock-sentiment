"""Opt-in, ephemeral API imports. Public CLI entry: python social_api.py --help."""
import argparse
from datetime import datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

import requests
from daily_common import ROOT, TAIPEI, atomic_write, report_day

# Register the CLI module so watch_data and stance share the same in-memory batch.
if __name__ == '__main__':
    sys.modules['social_api'] = sys.modules[__name__]

_live = []


def batches():
    for path in sorted((ROOT/'social_import').glob('*.json')):
        yield path, json.loads(path.read_bytes())
    if _live:
        yield Path('API'), _live


def fetch(url, params, headers):
    try:
        r = requests.get(url, params=params, headers=headers, timeout=(6, 20), allow_redirects=False)
        if r.status_code != 200:
            raise RuntimeError(f'API HTTP {r.status_code}，請檢查權限、配額與參數')
        return r.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError('API 網路或回應錯誤') from None


def stamp(s):
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError('Missing timezone')
    return t.astimezone(TAIPEI)


def threads(query, token, start, end, pages):
    params = dict(q=query, search_type='RECENT', fields='id,text,timestamp', limit=50,
                  since=int(start.timestamp()), until=int(end.timestamp()))
    rows = {}
    for _ in range(pages):
        data = fetch('https://graph.threads.net/keyword_search', params,
                     {'Authorization': 'Bearer '+token})
        for post in data['data']:
            text = post.get('text','')
            t = stamp(post['timestamp'])
            if text and start <= t < end:
                key = sha256(str(post['id']).encode()).hexdigest()
                rows[key] = dict(id=key, source='Threads', timestamp=t.isoformat(),
                                 title='Threads 公開貼文', body=text, comments=[])
        paging = data.get('paging', {})
        cursor = paging.get('cursors',{}).get('after')
        if not paging.get('next') or not cursor or cursor == params.get('after'):
            break
        params['after'] = cursor
    return list(rows.values())


def youtube(video, key, start, end, pages):
    params = dict(part='snippet', videoId=video, textFormat='plainText', order='time', maxResults=100,
                  fields='nextPageToken,items(snippet(topLevelComment(id,snippet(textDisplay,publishedAt))))')
    comments = {}
    for _ in range(pages):
        data = fetch('https://youtube.googleapis.com/youtube/v3/commentThreads', params,
                     {'X-Goog-Api-Key':key})
        for entry in data['items']:
            top = entry['snippet']['topLevelComment']
            comment = top['snippet']
            t = stamp(comment['publishedAt'])
            if start <= t < end and comment.get('textDisplay'):
                comments[top['id']] = comment['textDisplay']
        token = data.get('nextPageToken')
        if not token or token == params.get('pageToken'):
            break
        params['pageToken'] = token
    if not comments:
        return []
    return [dict(source='YouTube', id='video-window-'+start.date().isoformat(),
                 timestamp=start.isoformat(), title='YouTube 單片留言樣本（本機估計）',
                 body='', comments=list(comments.values()))]


def publish_live(rows):
    import dashboard
    import watch_data
    path = dashboard.CACHE/'summary.json'
    if not path.exists():
        raise RuntimeError('請先執行 python dashboard.py')
    baseline = path.read_text(encoding='utf8')
    _live.extend(rows)
    try:
        watch_data.build()
        dashboard.publish()
    finally:
        _live.clear()
        atomic_write(path, baseline)


def main():
    p = argparse.ArgumentParser(description='單次抓取最近已結束的台北時間 09:00 至 09:00 樣本')
    p.add_argument('--threads', metavar='關鍵字')
    p.add_argument('--youtube', metavar='本人影片ID')
    p.add_argument('--pages', type=int, choices=range(1,6), default=1)
    p.add_argument('--authorized', action='store_true', required=True, help='具備所需的權限與資料處理授權')
    p.add_argument('--youtube-approved', action='store_true', help='本人擁有影片且此衍生分析用途已獲准')
    args = p.parse_args()
    if not (args.threads or args.youtube):
        p.error('至少提供一個來源')
    if args.threads and not os.getenv('THREADS_ACCESS_TOKEN'):
        p.error('缺少 THREADS_ACCESS_TOKEN')
    if args.youtube:
        if not args.youtube_approved or not re.fullmatch('[A-Za-z0-9_-]{11}',args.youtube):
            p.error('需要本人影片 ID 及 --youtube-approved')
        if not os.getenv('YOUTUBE_API_KEY'):
            p.error('缺少 YOUTUBE_API_KEY')
    end = datetime.combine(report_day(), time(9), TAIPEI)
    start = end-timedelta(days=1)
    rows = []
    if args.threads:
        rows.extend(threads(args.threads,os.environ['THREADS_ACCESS_TOKEN'],start,end,args.pages))
    if args.youtube:
        rows.extend(youtube(args.youtube,os.environ['YOUTUBE_API_KEY'],start,end,args.pages))
    if not rows:
        raise RuntimeError('指定時段無合格資料，現有快照未變動')
    publish_live(rows)
    print('單次匯入完成。YouTube 衍生指標為本機估計，僅限內容擁有者檢視。')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, KeyError, ValueError) as exc:
        raise SystemExit(str(exc) if isinstance(exc,RuntimeError) else '資料格式不符') from None


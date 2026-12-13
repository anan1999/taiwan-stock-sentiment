"""Local second opinion on up to 10 popular PTT extracts per new observation day."""
from hashlib import sha256
import json
from pathlib import Path
from daily_common import atomic_write
from market_watch import CACHE
import arguments_local

OUTPUT=CACHE/'qwen_reviews.json'


def review(data,compute=False):
    saved=json.loads(OUTPUT.read_bytes()) if OUTPUT.exists() else {}
    version=sha256(Path(arguments_local.__file__).read_bytes()).digest()
    def key(item):
        return sha256(version+item['evidence'].encode('utf8')).hexdigest()
    articles=[r for r in data['rows'] if r[8]=='PTT']
    latest=max((r[0] for r in articles),default=None)
    top=sorted((r for r in articles if r[0]==latest and r[-1]),key=lambda r:-r[5])[:10]
    pending={key(r[-1]):r[-1]['evidence'] for r in top if key(r[-1]) not in saved}
    if compute and pending:
        votes=list(arguments_local.second_opinion(list(pending.values())))
        saved.update(dict(zip(pending,votes,strict=True)))
        atomic_write(OUTPUT,json.dumps(saved,ensure_ascii=False))
    for r in articles:
        if r[-1] and key(r[-1]) in saved:
            r[-1]['review']=saved[key(r[-1])]
    reviewed=[r[-1] for r in top if 'review' in r[-1]]
    print('Local Qwen review',latest,len(reviewed),'matching',sum(x['review']==x['kind'] for x in reviewed))


if __name__=='__main__':
    data=json.loads((CACHE/'summary.json').read_bytes())
    arguments_local.enrich(data)
    review(data,True)


"""Offline title tone, using yiyanghkust/finbert-tone-chinese e91b1a3."""
import hashlib
import json
import re
import sys
from daily_common import atomic_write
from market_watch import CACHE

MODEL = CACHE/'finbert'
OUTPUT = CACHE/'title_tone_v1.json'
SHA = '0c25b105902f90d1e039d511944af4f49d1490f6698e701f2704a714ca74e66b'


def normalize(text):
    return re.sub(r'^(?:Re:\s*|Fw:\s*|\[[^\]]{1,6}\]\s*)+', '', text.strip(), flags=re.I).strip()


def predict(pending, saved):
    sys.path.insert(0, str(CACHE/'ai_lib'))
    import torch
    from opencc import OpenCC
    from transformers import BertForSequenceClassification, BertTokenizerFast
    torch.set_num_threads(min(4, torch.get_num_threads()))
    with (MODEL/'model.safetensors').open('rb') as handle:
        if hashlib.file_digest(handle,'sha256').hexdigest()!=SHA:
            raise ValueError('FinBERT weights checksum failed')
    convert = OpenCC('t2s').convert
    tokenizer = BertTokenizerFast.from_pretrained(str(MODEL),local_files_only=True)
    from transformers import BertConfig
    from safetensors.torch import load_file
    model = BertForSequenceClassification(BertConfig.from_json_file(str(MODEL/'config.json'))).eval()
    model.load_state_dict(load_file(str(MODEL/'model.safetensors')))
    model = torch.ao.quantization.quantize_dynamic(model,{torch.nn.Linear},dtype=torch.qint8)
    with torch.inference_mode():
        for start in range(0,len(pending),32):
            batch=pending[start:start+32]
            inputs=tokenizer([convert(x) for x in batch],truncation=True,max_length=96,padding=True,return_tensors='pt')
            probs=model(**inputs).logits.softmax(dim=1)
            for title,score in zip(batch,(probs[:,1]-probs[:,2]).tolist()):
                saved[title]=round(score*100,3)
            if start%320==0:
                print('FinBERT',start+len(batch),len(pending),flush=True)
                atomic_write(OUTPUT,json.dumps(saved,ensure_ascii=False,allow_nan=False))
    atomic_write(OUTPUT,json.dumps(saved,ensure_ascii=False,allow_nan=False))


def enrich(data):
    saved=json.loads(OUTPUT.read_bytes()) if OUTPUT.exists() else {}
    titles=['' if row[8] in {'Threads','YouTube'} else normalize(row[1]) for row in data['rows']]
    pending=sorted(set(titles)-set(saved)-{''},key=lambda x:(len(x),x))
    if pending:
        predict(pending,saved)
    for row,title in zip(data['rows'],titles,strict=True):
        row.append(saved.get(title))


if __name__=='__main__':
    data=json.loads((CACHE/'summary.json').read_bytes())
    enrich(data)
    values=[r[-1] for r in data['rows'] if r[-1] is not None]
    print('Scores',len(values),'of',len(data['rows']),min(values),max(values))

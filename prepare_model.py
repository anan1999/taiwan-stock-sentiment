"""Download only the pinned FinBERT data files. Verify before replacing a cache file."""
import hashlib
from tempfile import NamedTemporaryFile
from pathlib import Path
import requests
from tone import MODEL,SHA

REV='e91b1a3af10e1e8c9c03429d3cd7d5e9a1c8000d'
FILES={'config.json':'4b9eb1fc46e979f0177934b4ce798591a86fb5817459854a83e0ba0517f12ec2',
       'model.safetensors':SHA,
       'vocab.txt':'45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c',
       'tokenizer_config.json':'cfcc4a4dd9757a0ebb06c5ec8056d7dd4cb1eda36ca3609e4cfa7922c3b9f003',
       'special_tokens_map.json':'b6d346be366a7d1d48332dbc9fdf3bf8960b5d879522b7799ddba59e76237ee3'}


def verified(path,expected):
    if not path.is_file():
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()==expected


def prepare():
    MODEL.mkdir(parents=True,exist_ok=True)
    for name,expected in FILES.items():
        dest=MODEL/name
        if verified(dest,expected):
            print('Verified',name)
            continue
        url=f'https://huggingface.co/yiyanghkust/finbert-tone-chinese/resolve/{REV}/{name}'
        with requests.get(url,stream=True,timeout=(10,180)) as response:
            response.raise_for_status()
            tmp=NamedTemporaryFile(dir=MODEL,delete=False)
            path=Path(tmp.name)
            try:
                with tmp:
                    for block in response.iter_content(524288):
                        tmp.write(block)
                if not verified(path,expected):
                    raise ValueError('Checksum mismatch: '+name)
                path.replace(dest)
            finally:
                path.unlink(missing_ok=True)


if __name__=='__main__':
    prepare()


"""Score only article bodies, preserving the original category priority."""
import argparse
import csv
import json
import logging
from collections import Counter
from datetime import date

import jieba

from daily_common import ROOT, atomic_write, report_day

EMOTIONS = ("happy", "fear", "angry", "sad")
DICT = ROOT / "private_lexicon"
if not DICT.is_dir():
    DICT = ROOT / "自訂義辭典"


def load_lexicon():
    words = {}
    for filename in ("負面.csv", "正面.csv"):
        raw = (DICT / filename).read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp950")
        for row in csv.reader(text.splitlines()):
            if not row or not row[0].strip():
                continue
            for i, flag in enumerate(row[1:5]):
                if flag.strip() == "v":
                    word = row[0].strip()
                    words[word] = min(i, words.get(word, i))
                    break
    return {word: EMOTIONS[i] for word, i in words.items()}


def count_words(tokens, lexicon, stopwords):
    return Counter(lexicon[w] for w in tokens if w not in stopwords and w in lexicon)


def score(articles):
    stopwords = set((DICT / "自訂義stopwords.txt").read_text(encoding="utf-8-sig").splitlines())
    lexicon = load_lexicon()
    jieba.setLogLevel(logging.WARNING)
    tokenizer = jieba.Tokenizer()
    tokenizer.cache_file = "jieba.cache.new"
    tokenizer.load_userdict(str(DICT / "自訂義.txt"))
    totals = Counter()
    for item in articles:
        totals.update(count_words(tokenizer.cut(item["f_內文"]), lexicon, stopwords))
    return {key: totals[key] for key in EMOTIONS}


def main(day, root=ROOT):
    path = root / "data" / f"{day:%Y%m%d}.json"
    articles = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(articles, list) or not articles:
        raise ValueError(f"Empty or invalid input: {path}")
    totals = score(articles)
    output = root / "sentiment scores (day)" / f"emotions_summary_{day}.txt"
    text = f"Emotions Summary ({day}):\n" + "".join(f"{k}: {v}\n" for k, v in totals.items())
    atomic_write(output, text)
    print(f"{len(articles)} articles\n{text}File saved as {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=date.fromisoformat, default=report_day())
    main(parser.parse_args().date)


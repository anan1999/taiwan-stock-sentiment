"""Prepare a private, offline human-labeling task using only PTT titles."""
import argparse
import hashlib
import html
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

from crawler_automation import _exclusive
from daily_common import ROOT, TAIPEI, atomic_write


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PREFIX = re.compile(r"^(?:(?:re|fw)\s*:\s*|\[[^\]]{1,6}\]\s*)+", re.I)
FOOTER = re.compile(r"(?:※\s*(?:發信站|文章網址|編輯|引述)|發信站\s*:|文章網址\s*:).*", re.S)
METADATA = re.compile(
    r"(?:作者|帳號|使用者|留言者|看板|時間|(?<![a-z])(?:author|user(?:name|id)?|id|ip))"
    r"\s*[:=]\s*\S+(?:\s*\([^)]*\))?|(?:推|噓|→)\s*[a-z0-9_.-]+\s*:", re.I)
CONTACT = re.compile(
    r"(?:[a-z][a-z0-9+.-]{1,15}://|www\.)\S+"
    r"|(?<![a-z0-9._%+-])[a-z0-9._%+-]*@[a-z0-9._-]+"
    r"|(?<![a-z0-9-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?"
    r"|(?:\d{1,3}\.){3}(?:\d{1,3}|x+|\*+)"
    r"|(?<![a-f0-9:])(?:[a-f0-9]{0,4}:){2,8}[a-f0-9]{0,4}(?![a-f0-9:])"
    r"|\+?\d(?:[- .()]*\d){7,}", re.I)


def _normalize(text):
    text = unicodedata.normalize("NFKC", html.unescape(text))
    return "".join(c for c in text if unicodedata.category(c) not in {"Cf", "Cs"})


def _title(row):
    value = row.get("c_標題")
    if not isinstance(value, str):
        return ""
    text = FOOTER.sub("", _normalize(value))
    text = CONTACT.sub(" ", METADATA.sub(" ", text))
    # A poster's or commenter's handle can also occur unadorned in a title.
    users = [row.get("b_作者")]
    comments = row.get("g_推文")
    if isinstance(comments, (dict, list)):
        comments = comments.values() if isinstance(comments, dict) else comments
        users.extend(c.get("留言者") for c in comments if isinstance(c, dict))
    handles = set()
    for user in users:
        if isinstance(user, str):
            handles.update(re.findall(r"[a-z0-9_.-]+", _normalize(user).casefold()))
    def mask(match):
        token = match[0].casefold()
        if token in handles or token.strip("._-") in handles:
            return " "
        return match[0]

    text = re.sub(r"[a-zA-Z0-9_.-]+", mask, text)
    return PREFIX.sub("", " ".join(text.split())).strip()


def _day(row, stem):
    value = row.get("d_日期", stem)
    if not isinstance(value, str):
        raise ValueError("Invalid date")
    value = value.strip()
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        # PTT uses English abbreviations even on a Chinese Windows installation.
        _, month, day, clock, year = value.split()
        hour, minute, second = map(int, clock.split(":"))
        moment = datetime(int(year), MONTHS.index(month) + 1, int(day), hour, minute, second)
    if moment.tzinfo:
        moment = moment.astimezone(TAIPEI)
    return moment.date().isoformat()


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dataset_hash(items):
    """Commit to the exact ordered items, including days and held-out assignments."""
    return _hash(json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _split(items):
    items.sort(key=lambda x: (x["day"], x["group_id"]))
    n = len(items)
    cuts = [i for i in range(1, n) if items[i]["day"] != items[i - 1]["day"]]
    first = last = cuts[0] if cuts else n
    if len(cuts) >= 2:
        first = min(cuts[:-1], key=lambda i: abs(5 * i - 3 * n))
        last = min((i for i in cuts if i > first), key=lambda i: abs(5 * i - 4 * n))
    for i, item in enumerate(items):
        item["split"] = "train" if i < first else "validation" if i < last else "test"


def prepare(root, limit=200, seed=2026):
    """Read complete daily arrays, group before sampling and write the private task."""
    if type(limit) is not int or limit < 1 or type(seed) is not int:
        raise ValueError("limit 須為正整數，seed 須為整數")
    root = Path(root)
    groups = {}
    counts = dict(files=0, bad_files=0, bad_rows=0, duplicates=0)
    for path in sorted((root / "data").glob("*.json")):
        counts["files"] += 1
        try:
            rows = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(rows, list):
                raise ValueError("Expected an array")
        except (OSError, ValueError, RecursionError):
            counts["bad_files"] += 1
            continue
        for row in rows:
            text = _title(row) if isinstance(row, dict) else ""
            try:
                if not text:
                    raise ValueError("No title")
                day = _day(row, path.stem)
            except (ValueError, OverflowError):
                counts["bad_rows"] += 1
                continue
            key = _hash(text.casefold())
            if key in groups:
                counts["duplicates"] += 1
            groups[key] = max(groups.get(key, ("", "")), (day, text))
    if not groups:
        raise ValueError(f"無可用標題，保留原工作檔。{counts}")
    sample = sorted(groups, key=lambda k: _hash(f"{seed}:{k}"))[:limit]
    items = [dict(id=_hash("title:" + key), group_id=key, text=groups[key][1], day=groups[key][0])
             for key in sample]
    _split(items)
    counts.update(groups=len(groups), selected=len(items))
    dataset = dict(schema_version=1, dataset_id=dataset_hash(items), items=items, counts=counts)
    folder = root / "watch_cache" / "annotations"
    with _exclusive(folder / "prepare.lock") as acquired:
        if not acquired:
            raise ValueError("標註資料正在準備中，請稍後重試。")
        _save(folder, dataset)
    return dataset


def _save(folder, dataset):
    path = folder / "dataset.json"
    if path.exists() or (folder / "index.html").exists():
        try:
            active = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            active = None
        if (not isinstance(active, dict) or active.get("schema_version") != 1
                or active.get("dataset_id") != dataset["dataset_id"] or active.get("items") != dataset["items"]):
            raise ValueError("現有標註資料不同或損壞。請封存整個 annotations 目錄與標註檔，或另用 --root。")
    page = render_html(dataset)
    atomic_write(path, json.dumps(dataset, ensure_ascii=False, indent=2))
    atomic_write(folder / "index.html", page)


def render_html(dataset):
    """Allowlist the fields, conceal chronology and keep data out of executable code."""
    items = [dict(id=x["id"], text=x["text"]) for x in dataset["items"]]
    items.sort(key=lambda x: x["id"])
    task = dict(schema_version=1, dataset_id=dataset["dataset_id"], items=items)
    payload = json.dumps(task, ensure_ascii=False).replace("&", r"\u0026")
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e")
    return PAGE.replace("__TASK__", payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(required=True).add_parser("prepare")
    cmd.add_argument("--root", type=Path, default=ROOT)
    cmd.add_argument("--limit", type=int, default=200)
    cmd.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    try:
        dataset = prepare(args.root, args.limit, args.seed)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(dataset["counts"]))
    print(args.root / "watch_cache" / "annotations" / "index.html")


PAGE = r"""<!doctype html>
<html lang="zh-Hant">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>股感觀測站 · 標題盲標</title>
<style>
* {box-sizing:border-box}
body {background:#f4f5f2;color:#173633;font:16px/1.55 system-ui,sans-serif;margin:0}
main {max-width:840px;margin:auto;padding:clamp(14px,4vw,40px) 16px}
header,footer,nav,.choices {display:flex;align-items:center;flex-wrap:wrap;gap:8px}
header,footer {justify-content:space-between}
h1 {font-size:1.2rem;margin:0}
progress {width:100%;accent-color:#14695d;height:10px}
article {background:white;border:1px solid #d5ded8;border-radius:18px;padding:clamp(14px,3vw,28px);margin:15px 0}
small,p,output {color:#44615b;font-size:.91rem}
h2 {font-size:clamp(1.28rem,3.2vw,1.65rem);margin:6px 0 20px;overflow-wrap:anywhere}
fieldset {border:0;border-top:1px solid #dce6df;margin:0;padding:6px 0 18px}
legend {font-weight:650;padding:0 12px 0 0}
button,input,span {font:inherit;border-radius:8px;border:1px solid #bdcbc6;background:white;color:inherit;padding:7px 13px}
button,span {cursor:pointer}
span {display:inline-block;min-width:4em;text-align:center}
.choices input {position:absolute;opacity:0;width:1px;height:1px;padding:0}
input:checked + span,button.primary {background:#14695d;color:white;border-color:#14695d}
input:focus-visible + span,button:focus-visible {outline:3px solid #db9352;outline-offset:2px}
button:disabled {opacity:.44;cursor:default}
nav {margin-top:6px}
#next {margin-left:auto}
#alias {width:10em}
</style>
<main>
<header><h1>股感觀測站 · 標題盲標</h1><output id="count" aria-live="polite"></output></header>
<progress id="progress" aria-label="已完成題數"></progress>
<article>
<small id="position"></small>
<h2 id="title" aria-live="polite"></h2>
<div id="fields"></div>
<nav aria-label="題目切換">
<button id="prev">上一題</button><button id="clear">清除本題</button>
<button id="next" class="primary">略過</button>
</nav>
</article>
<footer>
<label>標註代號 <input id="alias" maxlength="32" autocomplete="off" placeholder="例 A01"></label>
<button id="save" class="primary" disabled>下載完整作答 JSON</button>
</footer>
<p id="status" role="status"></p>
<small>只依標題獨立判斷。主情緒或方向難分高下時可選「混合」，線索不足選「不明」。
每題三欄都選好才列入下載。作答只留在本頁記憶體，重新整理前請先下載。檔案限本機使用。</small>
</main>
<script id="task" type="application/json">__TASK__</script>
<script>
'use strict';
const byId = id => document.getElementById(id);
const {dataset_id, items} = JSON.parse(byId('task').textContent);
const tasks = {
  emotion: ['主要情緒', {happy:'喜悅', fear:'恐懼', angry:'憤怒', sad:'悲傷', neutral:'中性', mixed:'混合', unclear:'不明'}],
  stance: ['市場立場', {long:'看多', short:'看空', neutral:'中性', mixed:'混合', unclear:'不明'}],
  irony: ['是否反串或諷刺', {yes:'是', no:'否', unclear:'不明'}]
};
const answers = items.map(() => ({}));
let index = 0, dirty = false;
const fields = byId('fields');
for (const [key, [name, options]] of Object.entries(tasks)) {
  const group = document.createElement('fieldset'), legend = document.createElement('legend');
  legend.textContent = name;
  const choices = document.createElement('div');
  choices.className = 'choices';
  for (const [value, text] of Object.entries(options)) {
    const label = document.createElement('label'), radio = document.createElement('input');
    radio.type = 'radio'; radio.name = key; radio.value = value;
    radio.onchange = () => { answers[index][key] = value; dirty = true; update(); };
    const caption = document.createElement('span');
    caption.textContent = text;
    label.append(radio, caption); choices.append(label);
  }
  group.append(legend, choices); fields.append(group);
}
const completed = row => Object.keys(tasks).every(key => row[key]);
const alias = () => byId('alias').value.trim();
function update() {
  const n = answers.filter(completed).length;
  const valid = /^[A-Za-z0-9_-]{1,32}$/.test(alias());
  byId('progress').max = items.length;
  byId('progress').value = n;
  byId('count').textContent = '已完成 ' + n + ' / ' + items.length;
  byId('position').textContent = '第 ' + (index + 1) + ' 題';
  byId('prev').disabled = index === 0;
  byId('clear').disabled = !Object.keys(answers[index]).length;
  byId('next').textContent = index === items.length - 1 ? '回到第一題' :
      completed(answers[index]) ? '下一題' : '略過';
  byId('save').disabled = !valid || !n;
  byId('status').textContent = !valid ? '代號限 1 到 32 個英文字母、數字、底線或連字號，請勿使用真名或帳號。' :
      !n ? '請先完成至少一題。' : '本次將下載 ' + n + ' 題，略過 ' + (items.length - n) + ' 題。';
}
function show(i) {
  index = i;
  byId('title').textContent = items[index].text;
  for (const input of fields.querySelectorAll('input')) input.checked = answers[index][input.name] === input.value;
  update();
}
byId('prev').onclick = () => show(index - 1);
byId('next').onclick = () => show((index + 1) % items.length);
byId('clear').onclick = () => { answers[index] = {}; dirty = true; show(index); };
byId('alias').oninput = update;
byId('save').onclick = () => {
  update();
  if (byId('save').disabled) return;
  const labels = items.map(({id}, i) => ({id, ...answers[i]})).filter(completed);
  const payload = {schema_version:1, dataset_id, annotator:alias(), labels};
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(payload)], {type:'application/json'}));
  link.download = 'labels-' + alias() + '.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  dirty = false;
};
window.addEventListener('beforeunload', event => {
  if (dirty) { event.preventDefault(); event.returnValue = true; }
});
show(0);
</script>
</html>"""


if __name__ == "__main__":
    main()

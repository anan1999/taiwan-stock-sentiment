# 標題盲標與離線評估

每題只讀一則去識別後的 PTT 標題，與目前 FinBERT 的標題分析單位一致。正文、推文與後續股價都不提供給標註者。結果只能用來評估標題任務，無法據此判斷整篇文章、留言情緒或交易績效。

## 準備同一批題目

在專案目錄用 PowerShell 執行。準備與評估使用 Python 3.12 標準函式庫及專案的 daily_common.py、crawler_automation.py，不連網。寫入期間會鎖定本機工作目錄，同時執行的第二個準備程序若無法取得鎖定，會停止並提示稍後重試。

```powershell
python -B -X utf8 annotation_workbench.py prepare --root . --limit 200 --seed 2026
$dir = ".\watch_cache\annotations"
Start-Process "$dir\index.html"
```

成功後，`dataset.json` 供研究者保管，兩位標註者各自在本機開啟同一份 `index.html`。頁面只包含資料集版本、雜湊識別碼和標題，依題號雜湊排序，不顯示日期、資料切分、預測或他人的答案。標註期間保留此版本。重跑若題目、日期或切分不同，程式會拒絕覆寫。需要另一批時，請先在本機封存整個 `annotations` 目錄與已下載的答案，或改用另一個含 `data` 的 `--root`。

## 獨立標註

1. 請兩位真人各用不同代號，例如 A01、B01。代號限 1 至 32 個英文字母、數字、底線或連字號。先獨立完成，不看模型答案、不討論個別題目、不以規則或模型代填。
2. 對每個標題分開判斷三欄。先判斷作者主要表達的情緒，再看是否表達對標的或市場的多空方向。不要把漲跌報導直接當成作者偏好。反串需有上下文或用詞上的矛盾線索，單看標題難以辨別時可選「不明」。

| 欄位 | 選項與匯出值 |
| --- | --- |
| 主要情緒 emotion | 喜悅 happy、恐懼 fear、憤怒 angry、悲傷 sad、中性 neutral、混合 mixed、不明 unclear |
| 市場立場 stance | 看多 long、看空 short、中性 neutral、混合 mixed、不明 unclear |
| 反串或諷刺 irony | 是 yes、否 no、不明 unclear |

3. 有主次之分時只選主標籤。語意清楚但無明顯情緒或方向選「中性」。相反方向或不同情緒同樣明顯選「混合」。缺少線索選「不明」。若去識別破壞語意或發現個資，略過並通知本機管理者。略過的題目不視為中性或不明。
4. 三欄全選才算完成。可用「上一題」修正，或「清除本題」後略過。輸入代號並完成至少一題才可下載。頁面只用記憶體，重新整理或關閉前務必下載，重新開啟無法接續。請將兩份 JSON 私下保存在本機，以下指令假設已放入 `$dir`。

匯出檔含 `schema_version` 1、`dataset_id`、`annotator` 和 `labels` 陣列，每個答案只有 `id`、`emotion`、`stance`、`irony`，不含標題。即使代號不同，程式仍無法證明是真人獨立作答。

## 一致性與模型評估

先保存兩份原始答案，再計算重疊題目的逐欄一致率和 Cohen’s κ。若分歧需要裁決，請另行保留人工裁決紀錄，另存符合相同結構的參考答案 `reference.json`。一致率不能證明標註正確。

```powershell
python -B -X utf8 annotation_eval.py agreement --dataset "$dir\dataset.json" --labels "$dir\labels-A01.json" --second-labels "$dir\labels-B01.json" --split test --output "$dir\agreement.json"
```

評估需要另備參考答案與獨立模型預測。本工具不訓練模型，也不會產生預測。預測檔為 JSON 物件，每個鍵是資料集內的實際題號，值必須同時包含三項合法類別。以下僅示範格式。

```json
{"<id>":{"emotion":"neutral","stance":"unclear","irony":"no"}}
```

```powershell
python -B -X utf8 annotation_eval.py evaluate --dataset "$dir\dataset.json" --labels "$dir\reference.json" --predictions "$dir\predictions.json" --split test --output "$dir\evaluation.json"
```

模型只用 train 學習、validation 選參數，規格固定後才看 test。先讀報告中的總題數、參考題數、匹配數與覆蓋率。覆蓋率以該切分中有參考答案的題目為分母，低覆蓋可能造成偏誤。準確率、固定類別 macro F1 與混淆矩陣都只計算匹配題目。缺席類別的 F1 計零，混淆矩陣各列是參考答案，各欄是模型預測。沒有匹配題目時顯示 `insufficient`，評分留空。模型間應比較同一批保留題目。合成測試只能驗證程式運作，不能當成模型準確率或真實標註品質。

## 可重現性與限制

- 逐檔讀取 `data/*.json` 的 UTF-8 陣列，僅採用 `c_標題`，不需要 `f_內文`。缺少 `d_日期` 時以日檔檔名推定日期，可能與實際發文日不同。損壞檔整檔略過，無標題或日期無效的列也略過。終端與資料集的 counts 記錄檔數、壞檔數、略過列數、重複數、群組數與入選數，略過資料可能造成抽樣偏誤。
- 先統一全半形與空白，移除常見回覆、轉寄與分類前綴，再忽略英文字母大小寫分組。相同標題只留一題，採最近日期。相似但改寫的標題仍可能漏合併。以種子及群組雜湊排序，抽取至多指定題數。按日期先後切為約 60%、20%、20%，同一天不拆開。只有一天時全部納入 train，兩天時只有 train 與 test。
- 題號與群組由正規化文字衍生，資料集識別碼為題目內容、順序、日期和切分的 SHA-256。雜湊可供比對版本，無法保證匿名。程式排除結構化作者與留言資料，過濾常見帳號、聯絡資訊、網址和 PTT 頁尾，仍可能遺漏姓名或誤刪相鄰股票代號。資料集、盲標頁、答案與報告限本機使用，請勿上傳、提交或貼出原文。

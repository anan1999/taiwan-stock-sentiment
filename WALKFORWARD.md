# 滾動樣本外研究

在專案目錄執行 `python -B -X utf8 research_report.py`，讀取現有文章與本機月行情，結果寫到 `watch_cache/research_report.json` 與 `watch_cache/research_report.md`。JSON 內的 `point_in_time`、`exploratory` 各自保留資料與評估結果。前者按擷取時間篩選，排除時間未知、逾時與歷史回填。後者可檢視舊文與回填樣本，存在事後編輯與存活偏誤。兩者都須另行核對詞典與來源的歷史版本。

只測試交易邏輯時，從標準函式庫即可執行以下範例。以下均為合成數字。

```python
from datetime import date, timedelta
from walkforward import evaluate

days = [(date(2025, 1, 6) + timedelta(days=i)).isoformat() for i in range(28)]
signals = [{"date": day, "value": -25} for day in days[:24]]
prices = {day: [100 + i] for i, day in enumerate(days)
          if date.fromisoformat(day).weekday() < 5}
result = evaluate(signals, prices, train_size=10, test_size=5,
                  min_train_trades=2, horizon=1)
print(result["folds"][0])
print(result["trades"][0])
```

## 如何重算

1. `signals` 每筆為訊號日 `date` 和數值 `value`。日期用 YYYY-MM-DD，程式按日排序，每日僅一筆。輸入者須確保訊號在當時可得。直接呼叫 `evaluate` 不會查核原文或擷取時間。
2. `prices` 為單一標的的日期字典，各值第一欄是收盤價。進場採訊號日**之後**第一筆交易日收盤，出場採進場後第 `horizon` 筆交易日收盤，預設再過 5 個交易日。多個訊號指向同一天時，先符合條件者優先。新進場日必須晚於上一筆出場日，跨測試段也沿用。交易歸入發出訊號的測試段，即使出場在該段結束之後。
3. 每段取前 `train_size` 筆訊號訓練，預設 60 筆，往後取 `test_size` 筆測試，預設 20 筆。每次向前移動一個測試段，尾段可較短。切分依輸入的觀察日，缺訊號的整天不補列。訓練只納入出場日**早於**測試首個訊號日的完整交易。原訓練窗口邊界見 `train_start`、`train_end`，篩選後最後可用出場日見 `train_last_exit`。
4. 對固定門檻序列 `(-20, 0, 20)` 分別模擬。僅在 `value < threshold` 時全額作多，空手期間收益設為零。各候選訓練達 `min_train_trades` 筆（預設 5 筆）才列入比較。選扣成本後複利報酬最高者，平手取先列者，即使全部為負也照規則選取。當段固定此門檻。無合格門檻時跳過整段，基準同步跳過。
5. 基準在可評估測試段遇到有效訊號日便嘗試作多，忽略門檻。持有期、成本及不重疊規則相同，持倉獨立，進場日期和筆數可不同。此基準用來比較定期持有同一標的的結果。

## 成本與數值

`fee_bps` 預設 14.25、`slippage_bps` 預設 5，均雙邊計收。另加賣方 `tax_bps` 預設 30。全部是可調研究假設，1 基點等於 0.01%。未模擬最低手續費、整股限制、委託成交量或實際稅務情境。

- 買方成本率 = (fee_bps + slippage_bps) / 10000
- 賣方成本率 = (fee_bps + slippage_bps + tax_bps) / 10000
- 單筆 `gross` = 出場收盤價 / 進場收盤價 − 1
- 單筆 `net` = 出場收盤價 × (1 − 賣方成本率) / [進場收盤價 × (1 + 買方成本率)] − 1

`gross`、`net` 與基準扣成本的 `benchmark` 均以小數表示，0.05 代表 5%。各段與全期分別按各自逐筆報酬複利計算，無交易時為空值。未還原權息行情只反映價格變動，不能作為含息總報酬。指數收盤價只供研究，不代表可按該價成交。

## 稽核與限制

- `params` 保留參數。`folds` 逐段記錄窗口、候選分數 `candidates`、入選門檻及交易筆數。`train_eligible`、`test_eligible` 是門檻與排除重疊之前的有效筆數。`trades`、`benchmark_trades` 逐筆記錄所屬段號、訊號、進出日期、價格與報酬。
- 缺失或非有限訊號值保留窗口位置並略過交易。價格須為有限正數，進出場與中間缺值均略過，尾端尚未出場者也略過。若日期格式不合法、訊號日重複或參數不合法，程式拋出 `ValueError`。
- 沒有另接交易所日曆。從訊號到進場、進場到出場之間缺任何週一至週五行情便排除該筆。此保守規則也會排除跨平日休市的樣本。週末正常可跨過，資料如有週末行情則照列計算。結果依賴行情完整度，正式評估前須核對交易日曆、停牌與公司行動。
- 先固定候選門檻、窗口、費率與持有期，再檢視樣本外結果。看過測試結果後修改參數須另留未使用的新時段驗證。樣本稀少、缺價篩選與事後資料都可能使結果偏誤。

現有每日爬蟲在九點窗口結束後抓取，fetched_at 用於證明實際擷取時間，無法自然產生截止前快照。嚴格模式另需盤前持續快照收集及不可變版本保存，或改以實際資訊可得後的決策時點設計評估。未取得前不產生嚴格績效。

## 固定比較清單

舊 `research_report.py` 與 `total_return_research.py` 的BH調整只涵蓋其已列模式或口徑。完整列出目前九訊號、持有期與規則的432項回顧比較，另用 [RESEARCH_FAMILY.md](RESEARCH_FAMILY.md) 的執行器及Holm／BY校正。新報告仍不涵蓋未登記的歷次試驗；缺資料不解讀為沒有差異。

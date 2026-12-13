# 公司行動與個股含息試算

`corporate_actions.py` 只整理交易所公告及查詢覆蓋，`actions_math.py` 以原始收盤價和核對過的權益計算，`actions_report.py` 離線重建個股報表。原始股價、成交量與既有回測資料都維持原樣。

## 本機操作

在專案目錄執行。第一行僅讀取本機，第二行允許有限次對外查詢，第三行重建 `watch_cache/stock_action_report.json`。省略 `--codes` 時採用本機已有原始價格檔的 4 至 6 位數字代號。

```powershell
python -B -X utf8 corporate_actions.py --status --codes 2330
python -B -X utf8 corporate_actions.py --update --max-requests 12 --codes 2330
python -B -X utf8 actions_report.py
```

更新預設最多 8 次請求，可設為 0 到 400 次。一個新收盤日可能涉及 9 張報表及若干明細。初次回補 30 個月、跨 3 個曆年時，基本報表共 81 次，再加上所選代號的上市除權息、減資明細及必要的擴大查詢。可分次執行，已驗證到所需日期的檔案會直接沿用。請求間隔至少 1.1 秒，僅連線到下表的交易所 HTTPS 端點，禁止重新導向。只有上市明細查詢會帶出所需代號與事件日期或公告檔案日期。

沒有本機價格檔、覆蓋不全或發生讀寫與查詢錯誤時，來源檢查指令結束碼為 1。結束碼 0 代表所需報表和明細齊備。若遇到不支援的權益組合，仍須查看計算結果的 `status`、`reason` 和 `problems`。

## 查詢範圍

依 `watch_cache/prices/<代號>.json` 的首末已收盤日期規劃。台北時間 16 時以前只計到前一個日曆日，實際最後日期受原始價格檔限制。因上市 ETF 分割歷史表始於 2024 年，首日早於 2024-01-01 的整段試算標為 `outside_history`。

`watch_cache/price_sources.json` 若已登錄該代號，須明載 `market` 為 `twse` 或 `tpex`，且 `adjusted` 必須是布林值 `false`。已登錄但欄位缺漏、型別錯誤或價格已還原者，標示 `unknown_board`。只有未登錄的四位數代號才查 `watch_cache/lens/{twse,tpex}.json`，且限單一市場、產業代號或名稱符合 `market_lens.INDUSTRIES` 的紀錄。

每檔都核對上市及上櫃兩市場，以涵蓋過去的轉板。一般除權息按月，其他報表按年。當期只查到資料截止日。每個回應都須有正確的查詢區間、狀態、完整欄位、合法日期、代號與價格。櫃買另核對 `totalCount`。市場大表可含英文的 ETF 代號。本機選股代號格式仍沿用股價工具。

| 類別 | 上市 | 上櫃 |
| --- | --- | --- |
| 除權息 | [TWT49U](https://www.twse.com.tw/zh/announcement/ex-right/twt49u.html) 與 TWT49UDetail | [exDailyQ](https://www.tpex.org.tw/zh-tw/announce/market/ex/cal.html) |
| 減資恢復買賣 | [TWTAUU](https://www.twse.com.tw/zh/announcement/reduction/twtauu.html) 與 TWTAVUDetail | [revivt](https://www.tpex.org.tw/zh-tw/announce/market/reduction/reference.html) |
| 變更面額 | [TWTB8U](https://www.twse.com.tw/zh/announcement/change/twtb8u.html) | [pvChgRslt](https://www.tpex.org.tw/zh-tw/announce/market/change/reference.html) |
| ETF 分割及反分割 | [TWTCAU](https://www.twse.com.tw/zh/announcement/split/twtcau.html) | [etfSplitRslt](https://www.tpex.org.tw/zh-tw/announce/market/etf-split/reference.html)、[etfRvsRslt](https://www.tpex.org.tw/zh-tw/announce/market/etf-rev-split/reference.html) |

只有帶完整欄位和區間的空表才可證實該區間沒有公告。上市除權息或減資查詢若只傳回官方「沒有符合條件的資料」訊息，預算足夠時會多查前一個月或前一年，核對擴大區間及較早的實際紀錄，再截取所需區間。缺欄、日期不符、同表重複、官方明細未取得或同一代號在持有期間同日出現多筆事件，都會留下缺口。此覆蓋只及於上表所列回應，無法排除來源漏列、未公告的截斷或日後更正。

## 權益與資料限制

- `cash` 是每股舊股的現金權益，`shares` 是每股舊股換得的股數。現金股利加無償配股時，`shares = 1 + 每千股無償配股 / 1000`。上市明細以主表代號、日期選取且須核對代號與權益金額。明細不一定回傳日期，快取另保存實際查詢鍵。
- 減資依每千股換發新股數除以 1000，上市退還股款另加原股現金股利。上市彌補虧損若同時列有非零股利，標為複合減資，暫停試算。上櫃減資依逐欄核對的明細換算，若退還金額和比例無法解釋參考價則保留為複合事件。上櫃變更面額需同時核對明列的換股率與前後面額比。
- 以 `(前收盤價 − 每股現金權益) / 每舊股換發股數` 核對恢復買賣或除權息參考價，容許顯示截位造成約一分錢差距。上市無償配股率有顯示精度限制。試算依官方明列數字，忽略可能存在的更細小數。開盤競價基準及近期財報欄位不參與計算。
- 現金增資認購、員工紅利轉增資、無法核實比例的上市變更面額及兩市場 ETF 分割、複合減資等，保留事件與 `unsupported_reason`，不推算比例。企業分割取得其他資產、合併換股及下市清算等未由這九張表完整涵蓋。不得據此宣稱所有企業行動都已還原。
- 首日按收盤價建立部位，當日事件保留供查閱，無首日權益，也不補查首日明細。其後若某事件沒有當日收盤價、前收盤價無法與前一筆原始收盤價核對，或權益未核實，整條含息曲線暫停輸出。
- 試算以首日 100 起算，單日財富倍數為 `(當日收盤價 × shares + cash) / 前一筆收盤價`。假設在除權息或恢復買賣當日按收盤價將現金權益再投入，可持有零碎股。實際發放日、交易限制、稅費與滑價皆未模擬。歷史資料為事後查得，無法據此證明當時已可取得資訊或實現交易，亦不直接套用到主回測。

## 快取與驗收

`load()` 僅讀取本機。回傳 `as_of`、`codes`、`requests`、`errors`、`repairs`。各代號的 `start` 與 `end` 為實際價格首末日，`complete` 表示所需報表及明細是否齊備，`missing` 列出待處理項目。個別事件的 `board` 是當時的公告市場，可以和目前市場不同。

快取限本機 `watch_cache/corporate_actions/`。每份原始 JSON 與查詢參數、截止區間、檢查時間、版本一同存放，並檢查 SHA-256。每次讀取重解報表與明細。摘要能發現意外損壞，無法驗證惡意竄改者重算過的檔案。外部 HTML 只在本機依固定欄位讀取，輸出事件不含原始 HTML 或公司名稱。

更新有互斥鎖與原子寫入。目錄或鎖檔無法建立時，回報 `cache_unavailable` 並離線檢查。若快取的檢查時間晚於本次查詢時間，回報 `future_cache`。本次不採用該檔案，也不重新抓取或覆寫該項目。失敗保留前次合格檔案，同一資料截止日不重複請求失敗項目。

已完整覆蓋所需日期的歷史報表和明細不自動重查，可能未反映後續更正。增補時若既有事件變動，保留舊檔並回報缺口。損壞的快取離線時不可採信。明確更新取得合格回應後，會先把原檔逐位元組保存至 `invalid/<原檔 SHA-256>.json` 並驗證備份，再寫入新檔，修復鍵列在 `repairs`。備份失敗則保留原檔。

離線測試使用合成報表與暫存目錄。

```powershell
python -B -X utf8 -m unittest -v test_corporate_actions test_actions_math
```

## 本機圖表與驗收

`python -B -X utf8 actions_report.py` 離線核對原始行情與事件，輸出 `watch_cache/stock_action_report.json`。圖表依觀察日前已收盤的20／90／250個有價日，分別將原價與理論權息設100；引用目前取得的歷史資料，並非當時保存版本。不修改原始行情、量能、提示或既有回測。

`python -B -X utf8 verify_actions_math.py --holdout-seed 446712901` 可重算合成持股／現金帳，與獨立帳本及原價比較；僅驗證計算，不驗證投資效果。來源快取與個股行情皆只保留本機，公開程式不附真實原始資料。

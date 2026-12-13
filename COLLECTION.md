# 資料採集

`collect_data.py` 以腳本所在的專案目錄為工作目錄。預設只讀本機採集狀態。`--plan` 同樣離線，會列出哪些來源已到期、尚未到期、正在退避或留有執行中的紀錄。兩種查詢都不建立採集檔案。只有 `--run` 允許來源連網與更新快取。

```powershell
python -B -X utf8 collect_data.py --status
python -B -X utf8 collect_data.py --plan --sources ptt_snapshot market futures
python -B -X utf8 collect_data.py --run --sources ptt_snapshot market futures --max-jobs 2
python -B -X utf8 collect_data.py --run --sources events --force
```

省略 `--sources` 時會選取下表預設啟用來源（YouTube需明確選取），包括可能需要較長時間的個股價格。來源依表內順序個別執行，`--max-jobs` 限制本次啟動的工作數。`--force` 略過來源間隔與重試等待時間，仍須取得執行鎖。查詢結果的 `interval_seconds` 和 `timeout_seconds` 會列出各來源的設定。

採集使用現有資料介面與快取，省略模型呼叫、情緒計算、儀表板更新和通知。即時快照每次建立新批次，歷史補抓只處理缺檔。工具與現有 Windows 爬蟲定時工作共用執行鎖。鎖已被取用時，`--run` 回傳 `busy: true`。

需要週期採集時，可在排程器指定要定期呼叫的 `--run --sources ...` 指令。每次呼叫只執行一輪，完成本輪後結束。既有 Windows 爬蟲定時工作另由 `crawler_automation.py` 執行。

## 可採集來源

| 來源 | 名稱 | 作業範圍與前置資料 |
| --- | --- | --- |
| `ptt_snapshot` | PTT Stock 即時快照 | 讀取最新兩頁索引，保留時間與篇數上限。快照採樣範圍見 [SNAPSHOTS.md](SNAPSHOTS.md)。 |
| `ptt_daily` | PTT Stock 日檔 | 以台北時間 09:00 為窗口邊界，驗證最近已結束窗口的日檔。缺檔時才採集。 |
| `market` | TWSE 大盤與公司簡稱 | 依本機日檔決定月份區間。更新月度指數、成交資料與上市櫃公司簡稱。 |
| `issuers` | TWSE／TPEx 產業分類 | 更新上市櫃公司代碼、產業分類與發布日期。 |
| `stocks` | TWSE／TPEx 個股價格 | 更新 2330 和本機個股快取已有的代碼。使用未還原收盤價，需要本機市場日期。 |
| `events` | 公開公告及財經新聞索引 | 更新 TWSE、TPEx 公告與中央社財經 RSS。公告與 RSS 範圍見 [EVENTS.md](EVENTS.md)。 |
| `futures` | TAIFEX 外資臺指期部位 | 依最近 20 個本機市場交易日核對外資多空部位。 |
| `flows` | TWSE 法人及信用交易 | 依最近 20 個本機市場交易日核對法人、融資及融券資料。 |
| `derivatives` | TAIFEX 衍生指標 | 核對本機市場日期的買賣權比、未平倉量及波動率指標。 |
| `sector` | TWSE／TPEx 產業交易 | 使用本機市場日期與公司分類，單次更新至多六個日期。 |
| `total_return` | TWSE 大盤報酬指數 | 單次至多補四個缺失月份。 |
| `option_skew` | TAIFEX 臺指期與選擇權結算資料 | 單次至多補兩個本機交易日的期貨與選擇權資料。 |
| `corporate_actions` | TWSE／TPEx 公司行動 | 依本機研究代碼更新，單次至多十二個請求。 |
| `ptt_backfill` | PTT Stock 歷史缺日 | 從現有日檔或資料品質報告辨識起點，補至台北時間前一日，單次至多兩天。依各日期的重試紀錄安排，見 [HISTORY.md](HISTORY.md)。 |
| `bluesky` | 公開帳號關鍵字樣本 | 預設兩個帳號、近7日、第一層回覆；不使用被拒絕的全站搜尋，覆蓋不全回 partial。 |
| `youtube` | 高觀看數影片與公開留言（選配） | 預設不啟動；需本機金鑰並明確指定來源。近7日搜尋樣本、最多5片。 |

Threads、Mobile01、Dcard、CMoney 和 Google Trends 會列在 `blocked`。YouTube是需設定金鑰並明確選取的選配來源。須有對應的許可來源、驗證過的存取方式與必要設定才可納入採集。

## 判讀採集狀態

狀態存在 `watch_cache/collection/state.json`。各來源保存本次嘗試時間、最近成功時間、結果、計數和重試時間。終端輸出只有來源資料、時間、狀態、安全的錯誤代碼與計數。各工作最近一次的本機執行紀錄位於同一目錄的 `<source>.log`。

- `ok` 表示通過該來源對本次所需快取及範圍的檢查。部分來源可沿用已有快取，資料實際日期仍依各來源的檔案。
- `partial` 表示已有部分資料，或目前範圍仍有缺項。可沿用各來源寫入的可用資料。
- `error` 表示本次未能驗證或完成工作。其他到期來源會繼續執行。兩種未完成結果都保留前次成功時間，重試由 15 分鐘起逐次加倍，最長等待 24 小時。

`counts` 的欄位依來源而異。以期貨為例，`requested` 和 `missing` 計算本次要求的交易日與其中的缺日，`records` 則可包含較早的合格快取紀錄。

每個子程序啟動前先原子保存 `phase: running`。程序中斷留下的執行紀錄，會在下一次取得鎖時標為 `Interrupted` 並安排重試。無法驗證的狀態檔會保留原始內容，時鐘落後於已有紀錄時也會停止採集。`--run` 遇到狀態錯誤，或選定來源仍有未完成結果時會回傳非零結束碼，包含尚在等待重試的來源。尚未到期或本次達到工作上限的來源，仍可能在等待下一次執行。


## 定期執行

這是可重複呼叫的一次性命令，不會自行安裝新排程。若安排定時工作，工作目錄設為專案目錄，程式設為 Python，參數為 `-B -X utf8 collect_data.py --run`；每次只執行到期來源。既有 Windows 爬蟲工作仍使用原流程，沒有自動改成這個純收集入口。

空快照、來源回應筆數為零及日期不符的日檔不視為已驗證成功；空回應可能有合理原因，但此工具保留為待核對。大盤核對所有要求月份是否存在，公司產業及出表日期不合法時保留舊快取。來源成功時間代表本次檢查通過，不代表每筆資料都重新下載。


新增 Bluesky 指定公開帳號樣本與 YouTube 高觀看數影片／留言收集，兩者均保持來源隔離；來源範圍與未接通項目詳見 [SOCIAL_COLLECTION.md](SOCIAL_COLLECTION.md)。

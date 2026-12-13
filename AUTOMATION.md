# PTT Stock 爬蟲排程

建議在 Windows 工作排程器建立 `TaiwanStockSentimentCrawler` 工作，在每個整點與每天 09:05 執行專案的 `crawler_automation.py --run`。此公開程式庫不會自行註冊排程。排程需要電腦開機與使用者登入，工作時間以台北時間計算。

- 每小時嘗試擷取 PTT Stock 最新兩頁的快照。
- 每天 09:05 起執行每日情緒統計、儀表板更新與品質報告。同一報表日期成功後就停止重跑，遇到失敗則在下次觸發時重試。自動執行沿用儀表板的分類流程，停用 Qwen 第二意見的新推論。
- 每次觸發依品質報告與 `data/YYYYMMDD.json` 判斷歷史範圍，回補至台北時間前一日，單次最多處理兩個日期。回補啟用 `--retry-aware`，失敗日期按紀錄退避，並保留新缺日的處理名額，避免永久失敗日阻擋其他缺日。缺少可辨識的歷史起點，或已經沒有缺檔時，會略過回補。

每項工作有 30 分鐘執行上限。個別工作失敗後，仍會執行其他到期的工作。同一專案的兩次 `--run` 重疊時，由先取得檔案鎖的程序繼續執行。

在專案目錄查詢排程與最近的工作結果：

```powershell
schtasks /Query /TN TaiwanStockSentimentCrawler
python crawler_automation.py --status
```

狀態保存在 `watch_cache/automation/state.json`。輸出包含最近嘗試時間、結束代碼或例外類型。每日工作另記錄最近成功的報表日期。子程序的標準輸出與錯誤訊息存在同目錄的 `snapshot.log`、`daily.log` 與 `backfill.log`，各自保留最近一次執行的內容。要手動觸發同一套到期判斷，可執行 `python crawler_automation.py --run`。

停用後續觸發：

```powershell
schtasks /Change /TN TaiwanStockSentimentCrawler /Disable
```

重新啟用：

```powershell
schtasks /Change /TN TaiwanStockSentimentCrawler /Enable
```

## 更新監看

子程序啟動前先保存 `phase: running`，結束後保存 `phase: finished`，最後獨立執行健康檢查。監看失敗不影響爬取；另以本機工作每 30 分鐘檢查，即使爬蟲未啟動也可發現延遲。規則、回執限制與設定見 [NOTIFICATIONS.md](NOTIFICATIONS.md)。

## 情緒門檻通知

每日成功更新並保存 `daily_status.json` 後，獨立檢查情緒通知；交付失敗不影響爬蟲完成結果。既有 `TaiwanStockSentimentHealth` 工作的 `health_notifications.py --check` 也會巡檢情緒門檻，不新增模型排程。使用當期成功日報與本機設定；公開程式預設不啟用。設定、去重及資料不足處理見 [EMOTION_ALERTS.md](EMOTION_ALERTS.md)。

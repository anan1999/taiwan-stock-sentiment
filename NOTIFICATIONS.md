# 排程健康通知

健康檢查只讀取 `watch_cache/automation/state.json` 的排程紀錄。它不執行爬蟲、不接觸社群原文、不呼叫模型。儀表板使用的欄位限於固定作業名稱、健康狀態、時間、報表日期與通知回執。子程序原始錯誤、作業紀錄中的其他內容及本機路徑不會寫入健康回執或通知。

| 檢查 | 預設條件 |
| --- | --- |
| 執行失敗 | 最近一輪完成紀錄含非零結束碼或錯誤。歷史回補列為警告。 |
| 尚無完成紀錄 | 作業標記執行中超過 35 分鐘。 |
| 社群快照延遲 | 超過 2 小時未有執行紀錄。首次啟用後從啟用時間開始計算。 |
| 每日日報延遲 | 台北時間 11:00 起，欠缺當期 09:00 切換後應完成的報表日期。 |
| 狀態異常 | 排程狀態無法讀取、格式錯誤、含重複鍵或時間超出可用範圍。 |

尚無首次執行紀錄的快照與日報有 2 小時寬限。監看器優先採用設定中的啟用時間，未設定時採用已保留的首次檢查時間或更早的既有作業紀錄。當作業紀錄仍空白且尚在寬限內，狀態顯示「尚未檢查」。已有失敗紀錄時，該作業優先顯示失敗。

每輪檢查最多送出一則通知。Windows 接受該輪失敗或未完成的通知後，同一輪執行不會再發出失敗通知。各作業的失敗通知預設間隔 6 小時，冷卻中觀察到的新失敗會保留到冷卻結束，作業恢復後依然沿用該間隔。延遲與狀態異常持續存在時，依冷卻間隔提醒。Windows 回報交付失敗時，預設至少等 15 分鐘再試。監看器在交付前寫入本機回執，若中途狀態不明，同一失敗紀錄不會立即重送。Windows 曾接受該作業的異常通知時，恢復後會以「這一輪已正常結束」通知。

## 本機設定

原生通知預設關閉。啟用時，在私有的 `watch_cache/automation/health_config.json` 設定 `native_enabled` 為 `true`，並將 `enabled_at` 設為當時具有 UTC 偏移的 ISO 時間。可選欄位為 `cooldown_minutes`、`error_retry_minutes`、`snapshot_stale_minutes`、`daily_late_hour` 和 `running_limit_minutes`。設定與回執屬本機資料。格式損壞或含重複鍵時，健康檢查保留原檔並回報監看異常。

```powershell
python -B health_notifications.py --status
python -B health_notifications.py --check
python -B health_notifications.py --native-demo
```

`--status` 讀取最近一輪檢查結果。`--check` 執行單次健康檢查，並在啟用且符合條件時交付通知。`--native-demo` 主動交付一則診斷通知，更新原生通知回執並保留排程健康狀態。這些命令可帶 `--root` 指定專案目錄。監看器保留最近 200 筆事件於 `watch_cache/automation/health_receipts.json`。定時檢查可在 Windows 工作排程器以登入使用者的互動工作階段執行。

## Windows 通知回執

通知透過現有的 Windows PowerShell 開始功能表項目交付，因此 Windows 可能顯示 Windows PowerShell 作為來源。通知標題是「股感觀測站」，且沒有提示音。監看器沿用系統通知與勿擾設定。

`accepted` 表示 Windows 接受交付，`history_match` 表示 Windows 通知歷程找到本次標籤。系統橫幅是否出現與使用者是否看到通知無法由回執判定。若 Windows 無法提供通知設定，回執的 `setting` 欄位為空，交付仍由 Windows 依系統政策處理。交付狀況可以是 `disabled`、`not_attempted`、`accepted`、`failed`、`uncertain` 或 `unavailable`。

## 安裝獨立監看工作

`install_health_watchdog.ps1` 預設只顯示預覽；加 `-Apply` 才建立或更新 `TaiwanStockSentimentHealth`。它每 30 分鐘與目前使用者登入時執行 `pythonw.exe -B health_notifications.py --check`，不透過 Codex 排程，也不呼叫模型。請指定同一 Python 環境的 `pythonw.exe`，先核對預覽的專案目錄。腳本不更改通知設定，公開程式碼預設不啟用原生通知。同名但不屬於本專案的工作會保留並回報錯誤。

```powershell
$pythonw = python -B -c "import sys;from pathlib import Path;print(Path(sys.executable).with_name('pythonw.exe'))"
.\install_health_watchdog.ps1 -Pythonw $pythonw
.\install_health_watchdog.ps1 -Pythonw $pythonw -Apply
Get-ScheduledTaskInfo -TaskName TaiwanStockSentimentHealth
Disable-ScheduledTask -TaskName TaiwanStockSentimentHealth
```

電腦關機或未登入時無法即時通知。啟動後的錯過檢查可由 Windows 補跑，無法補出當時螢幕提示。這是同機監看，無法偵測本機整體停機或替代遠端監控。

健康工作現在會獨立巡檢情緒通知；一邊失敗不會跳過另一邊。`--status` 與 `--native-demo` 維持只讀健康紀錄或測試健康傳輸，不會順便送情緒通知。情緒門檻與紀錄使用另一份本機設定，詳見 [EMOTION_ALERTS.md](EMOTION_ALERTS.md)。

# PTT Stock 每日情緒統計

先依 README.md 安裝依賴及模型後，雙擊 ptt.bat。預設讀取自訂義辭典資料夾，CSV 支援 CP950 或 UTF-8。

以台北時間最近已到的上午 9 點為報表日期，涵蓋前一天 09:00（含）至當天 09:00（不含）。早上 9 點前執行會更新昨天的檔案。依發文時間篩選，推文及編輯內容為下載時的版本。

- data/YYYYMMDD.json 保存文章及推文。a_ID 只在當次檔案內有效。
- sentiment scores (day)/emotions_summary_YYYY-MM-DD.txt 計算正文的詞彙命中次數，保留正文引用，不另計標題與推文。重複詞逐次累加，分類衝突順序為 happy、fear、angry、sad。舊版 sad 每篇最多一次，跨版本比較前建議重算。
- 同日重跑會分別替換當日 JSON 和摘要。爬取失敗或沒有文章時不更新，不接著計分。若計分失敗，修正後可單獨重算。已刪除或回傳 404、410 的文章會略過。
- 預設最多 80 頁。以網址時間加前後一小時篩選候選文章，再核對內文發文時間。若達上限仍未涵蓋區間，請提高上限。

在專案資料夾執行以下指令，分別可提高頁數上限、重算指定日期（覆寫該份摘要）、離線測試。

```
python "pttcrawler(daytime).py" --max-pages 120 --score
python calulate_sentiment_scores.py --date 2026-12-13
python -m unittest test_daily
```


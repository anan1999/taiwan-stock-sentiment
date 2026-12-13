# YouTube 台股影片與公開留言收集

收集程序讀取自身環境中的 `YOUTUBE_API_KEY`。先在 Google Cloud 專案啟用 YouTube Data API v3 並建立限制用於該 API 的金鑰，再把金鑰提供給執行收集的程序。排程程序也需要能讀到該環境變數。沒有金鑰時會回報 `MissingPrerequisite`，HTTP 請求次數為零。金鑰透過 `X-Goog-Api-Key` 標頭傳送。[YouTube API 驗證方式](https://developers.google.com/youtube/data/guides/authentication) [Google Cloud API 金鑰](https://docs.cloud.google.com/docs/authentication/api-keys-use)

## 探索範圍

每次執行搜尋近七天的「台股」、「台積電」、「ETF」關鍵字。每組最多讀取十筆搜尋結果，搜尋條件採台灣區域、繁體中文相關性、影片類型及觀看數排序。合併並移除重複影片後，以 `videos.list` 核對公開狀態、發布時間與觀看數，依實際觀看數選取至多五支影片。同觀看數時按影片 ID 排序。報告中的名次只適用於本次搜尋取樣。[搜尋參數](https://developers.google.com/youtube/data/reference/rest/v3/search/list) [影片欄位](https://developers.google.com/youtube/data/reference/rest/v3/videos/list)

可在私有快取目錄建立 `watch_cache/social/youtube_config.json` 選配探索條件。所有欄位都可省略。查詢詞最多三組，回溯天數介於 1 到 30 天，每組結果上限介於 1 到 10 筆，選片上限介於 1 到 5 支。

```json
{
  "queries": ["台股", "台積電", "ETF"],
  "lookback_days": 7,
  "results_per_query": 10,
  "max_videos": 5
}
```

## 留言覆蓋

每次收集優先讀取各支影片的最新公開純文字留言，再以剩餘配額輪流續抓先前分頁。每頁最多 20 個頂層留言串。續抓游標與首頁邊界隨資料原子寫入，供下次選到相同影片時繼續。留言異動會改變分頁。首頁邊界移動或從更深的舊分頁續抓時，報告會記錄 `pagination_gap`，表示本輪無法驗證首頁至續抓頁之間的覆蓋。即使走到舊分頁末端，該輪仍會回報部分覆蓋，下一輪可從最新首頁重新走訪。游標失效時，報告會記錄重整狀態。[公開留言串](https://developers.google.com/youtube/data/reference/rest/v3/commentThreads/list)

收集保存 API 隨留言串附回的回覆。當 API 宣告的回覆數大於內嵌回覆數，`missing_embedded_replies` 記錄本輪已觀測的單頁最大缺口，續抓中會保留已知缺口作為下限。其他回覆可透過 `comments.list` 取得，目前這部分維持明確的未完整覆蓋狀態。[留言串回覆欄位](https://developers.google.com/youtube/data/reference/rest/v3/commentThreads) [個別回覆方法](https://developers.google.com/youtube/data/reference/rest/v3/comments/list)

預設每次最多嘗試 12 個 HTTP 請求。搜尋、影片資訊、留言與重試都計入同一上限。單次暫時性傳輸錯誤至多重試一次。Google Cloud 配額依專案及端點管理。[API 配額](https://developers.google.com/youtube/data/guides/quota_and_compliance_audits)

- `ok` 代表該輪有限搜尋與所選影片的留言頁面已完成。有效的空留言頁記為 `observed_empty`。
- `IncompleteCoverage` 表示探索無候選、請求預算用盡、留言停用、回覆缺漏、分頁缺口、游標重整，或 API 回傳的資料不足以確認覆蓋。
- 同一輪若出現內容或所屬影片互相衝突的 ID，會回報 `AdapterError` 並停止寫入該批資料。
- `SourceUnavailable` 表示探索或影片資訊無法取得，先前未到期的資料繼續保留。

## 本地保存與政策

資料與最近一次成功驗證所選影片的覆蓋報告保存在 `watch_cache/social/youtube.json`。報告保留查詢開始與資料觀測完成時間。同一 ID 更新時保留首次觀測時間，新資料以收集完成時間記錄首次觀測。欄位僅含影片或留言的來源連結、文字、發布時間、父層 ID、觀測時間與 API 原始數量欄位。收集不擷取作者帳號欄位、私人資料、社群貼文或直播聊天室訊息。

每次執行連線前清理已 29 天未更新的 YouTube API 資料，金鑰缺少時也會執行此步驟。存有資料的環境需要定期執行清理，並在停用收集時移除到期資料。此收集僅提供 YouTube API 來源資料，不對 YouTube 留言執行情緒分析，也不從 YouTube API 資料產生衍生指標。[YouTube 開發者政策 III.E.4](https://developers.google.com/youtube/terms/developer-policies)

可使用以下離線測試驗證探索排序、預算、續抓與資料保存。

```powershell
python -B -X utf8 -m unittest -v test_youtube_collect
```

# 社群資料收集

本輪參考成熟研究工具的資料來源分工，沿用現有 collect_data.py 的獨立程序、預算、去重與重試。僅收集資料，不做模型推論、不把新來源併入既有情緒指數。各平台資料分開保存。

## 參考與取捨

- [4CAT](https://github.com/digitalmethodsinitiative/4cat)：資料來源與分析處理分開，可依平台選擇參數及匯入資料。我們沿用分平台收集、保存方法與時間的概念，沒有安裝整套服務或複製 MPL 程式。
- [Zeeschuimer](https://github.com/digitalmethodsinitiative/zeeschuimer)：在正常瀏覽時記錄平台送到瀏覽器的內容，再匯出供分析。它適合補充有來源界定的人工樣本，不視為無人值守、全站完整收集器。本輪未安裝擴充套件或取得瀏覽器權限。
- [YouTube Data Tools](https://ytdt.digitalmethods.net/) 與 [Facepager](https://github.com/strohne/Facepager)：可參考依官方 API 分頁取得影片及留言的流程。本專案用既有 requests 介面封裝必要查詢，避免額外 GUI 或服務依賴。
- [AT Protocol Python SDK](https://github.com/MarshalX/atproto)：提供 Bluesky 的型別與完整協定介面。本輪只需兩個固定公開端點，採官方格式直接讀取；若未來接登入或串流再評估 SDK。

以上是架構與介面參考，不代表這些專案的全部功能都已整合或實測。

## Bluesky：已提供有限樣本收集器

```powershell
python -B -X utf8 collect_data.py --plan --sources bluesky
python -B -X utf8 collect_data.py --run --sources bluesky
```

預設從 Bloomberg 和 Reuters 公開帳號各讀最多100筆，篩選近7日含台股、台積電、Taiwan、TSMC、半導體、NVIDIA、ETF等字詞的原始貼文。這是指定新聞帳號及相關回覆的樣本，不是台灣使用者全體，也不是全站關鍵字搜尋。來源實際有效性與代表性應分開評估。

[公開 AppView API 說明](https://bsky.network/docs/rate-limits/)建議公開讀取使用 public.api.bsky.app。本機實測公開作者貼文端點可取得內容，searchPosts 則回403；程式不呼叫被拒絕的搜尋，不改拼法、切換主機或繞過限制。只呼叫 getAuthorFeed 與 getPostThread。

單次預算最多8次、預設檢查最多5個有回覆貼文的第一層討論。超過篇數／請求上限、有未展開的回覆、封鎖／刪除項目或其他來源錯誤時回 partial，工作結束碼1代表覆蓋不全；已驗證的部分資料仍保存。缺漏是檢查旗標之和，不能解讀成精確遺失留言總數。當頁有後續 cursor 且尚未跨過時間窗口時，保留截斷標記。不持續分頁或回補全站；已選貼文的討論採輪替抽樣，避免每輪只看最熱門幾篇。

私有設定檔 watch_cache/social/bluesky_config.json 可包含 actors、terms、max_posts_per_actor、max_threads、lookback_days；有型別、數量與大小上限。HTTPS網域固定、禁止重新導向、限制回應大小，請求間隔至少1.1秒；失敗交由既有收集器退避。

## YouTube：近期高觀看數影片

YouTube 是需明確選取的選配來源，預設 --run 不會啟動；程式已具備搜尋、統計排序與公開留言收集，真正連線需要本機環境變數 YOUTUBE_API_KEY。不要把金鑰寫入公開原始碼或對話。詳見 [YOUTUBE_COLLECTION.md](YOUTUBE_COLLECTION.md)。

```powershell
python -B -X utf8 collect_data.py --plan --sources youtube
python -B -X utf8 collect_data.py --run --sources youtube
```

沒有金鑰時回 MissingPrerequisite，不發API請求；不宣稱已抓到YouTube資料。資料不接入主情緒評分，且有本機快取期限要求。

## Mobile01：未接通

2026-12-13對理財公開列表的直接HTTP請求回403，目前列在 blocked，沒有啟用爬蟲。[robots.txt](https://www.mobile01.com/robots.txt)對部分路徑與機器人另有限制；公開頁面存在不等於授權大量複製。先確認可用的許可或官方途徑，不繞過拒絕或登入限制。

## 本機資料格式

watch_cache/social/<來源>.json 僅留本機，不進Git。每筆保存來源、公開貼文／留言ID、原網址、發布時間、文字、父項目及來源提供的計數。另記首次與最近實際觀察時間、文字SHA-256。沒有作者暱稱、留言者名稱、IP或金鑰欄位；公開貼文ID／網址可能包含必要的平台帳號識別片段，仍只留本機。

同ID去重並保留first_seen_at；只有本輪實際觀察到的項目更新last_seen_at。資料取得後才記觀察時間，不能當成過去已知的訊號。未知欄位、矛盾時間、跨來源網址、重鍵、壞檔或不一致雜湊會停止寫入，不以空檔覆蓋舊資料。最多50000筆與64MiB，達上限不默默刪除。

本輪不安裝新Windows排程、不改原來排程動作；工具仍是可供定時呼叫的一次性命令。

預設 --status 也顯示選配來源的前次狀態；預設 --plan／--run 排除 YouTube，必須用 --sources youtube 明確選取。

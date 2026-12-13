# 官方社群 API 單次抽樣

本功能預設關閉，不會變更帳號或代為同意條款。僅限本人在本機使用。先完成各平台的開發者設定、權限審查與用途核准，再於本機設定環境變數，勿將憑證填入原始碼、聊天或命令列引數。

- Threads 使用 THREADS_ACCESS_TOKEN，須具備公開關鍵字搜尋權限。要求最近貼文，每頁上限 50 筆，略過無文字貼文。沒有抓回覆。參閱 [Meta Threads 官方 API 文件](https://www.postman.com/meta/threads/documentation/dht3nzz/threads-api)。
- YouTube 使用 YOUTUBE_API_KEY，限單部本人擁有的公開影片，須先確認該用途符合 [開發者政策](https://developers.google.com/youtube/terms/developer-policies) 並獲准適用 [衍生指標修訂條款](https://developers.google.com/youtube/terms/derived-metrics-policy)。僅限該內容擁有者檢視。每頁最多 100 則頂層留言，略過後續回覆。[Google API 規格](https://developers.google.com/youtube/data/reference/rest/v3/commentThreads/list)

在專案資料夾執行以下命令，將 VIDEO_ID 換成自己的影片 ID。可在同一命令搭配兩個來源的選項。--authorized 與 --youtube-approved 僅是本機用途確認，不會自動取得任何授權。

```
python social_api.py --threads 台積電 --pages 2 --authorized
python social_api.py --youtube VIDEO_ID --pages 2 --authorized --youtube-approved
python -m unittest test_social_api
```

統計最近已結束的台北時間上午九點至次日上午九點，前含後不含。預設每來源 1 頁，最多 5 頁，樣本不足時無法代表平台。YouTube 請求依最新留言排序，若截止後留言已超過頁數上限，可能找不到樣本。每部影片在本時段以一筆留言集合呈現，請看留言情緒。Threads 依貼文內文配對公司並計分。兩個來源的標題都是固定標籤，標題搜尋不會查詢原文。各平台計量單位不同，請分來源檢視，別將合計篇數解讀為獨立人數。

API 原文僅在本機記憶體處理，不寫入 social_import。只保留合成標題和衍生計數快照。重新執行 python dashboard.py 可還原一般資料並移除單次分析。常規更新、第二次單次匯入會取代前次結果。不要與其他更新同時執行，請勿分享或永久保存快照。授權撤回、收到移除要求或分析完成後立即重建，最遲 30 天內重建並清理另存的副本。若過程異常中止，請重新執行 python dashboard.py，恢復摘要快取。情緒與多空評分均為本機自行估計，未經平台認可。


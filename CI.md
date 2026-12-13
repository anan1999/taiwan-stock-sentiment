# 公開版離線測試

[GitHub Actions](.github/workflows/ci.yml) 在推送、提出合併請求或手動執行時，分別使用 Windows 和 Ubuntu、Python 3.12、Node.js 22。工作流程僅授予 `contents: read`，無須設定密鑰，也不會上傳報表、截圖或原始資料。安裝套件及瀏覽器需要網路。測試不抓取社群或行情、不呼叫外部 API，也不下載模型。

## 本機重現

建議在全新簽出的公開版目錄和獨立 Python 環境中執行。既有的 Python 測試會在找到本機快取時額外檢查快取內容，乾淨目錄中會跳過這些案例。

```sh
python -m pip install "requests>=2.32.3,<3" beautifulsoup4==4.12.3 jieba==0.42.1
python -B -X utf8 -m unittest discover -v
node test_regimes.cjs
node test_watchlist.cjs
node test_observation.cjs
python -B -X utf8 ci_fixture.py
node test_ci_dashboard.cjs
```

`ci_fixture.py` 利用正式的 `dashboard.validate` 和 `dashboard.render_html` 產生合成報表，固定寫到 `.ci-synthetic/dashboard.html`，保留根目錄的正式報表。頁首有 `synthetic` 標示，154 個觀察日與 930 篇資料全部由程式產生，含虛構個股、行情、籌碼、選擇權及文字分數。Node 測試透過簡化的 DOM 執行內嵌腳本，核對各面板、文字跳脫及查無結果的狀態。請只在可信任的程式碼上執行。

## 瀏覽器驗收

先產生上面的合成報表，再執行以下命令。Linux 若缺少瀏覽器系統套件，可將第二行改為 `npx playwright install --with-deps chromium`。

```sh
npm install --ignore-scripts --no-save --no-package-lock --no-audit --no-fund playwright@1.56.1
npx playwright install chromium
node test_ci_dashboard.cjs --browser
```

已安裝 Chrome 的電腦可省略第二行，並於最後一行前設定環境變數 `PLAYWRIGHT_CHANNEL=chrome`。PowerShell 使用 `$env:PLAYWRIGHT_CHANNEL = 'chrome'`。

Playwright 開啟獨立離線瀏覽器環境，以本機檔案載入合成報表。桌面視窗為 1440 × 900，手機模擬為 390 × 844。驗收項目包括圖表可見、熱力圖展開時頁面寬度、自選股新增與移除、重新載入後保留清單及提示去重、切換歷史觀察日和近七日篩選。遇到頁面例外或 HTTP 請求會失敗。

這些結果只涵蓋合成資料的介面與流程。真實手機、使用者的本機報表、即時來源可用性和模型品質均在驗收範圍之外。

Linux runner 固定使用 Ubuntu 24.04，配合 Playwright 1.56.1 的系統相依支援，避免 latest 升版至不相容的發行版。

標註工具新增 Python 合成測試與 test_annotation_ui.cjs。後者以生產模板產生合成題本，在全新桌面及手機尺寸 Chromium 測試三欄必填、略過、導覽、清除、JSON 下載與惡意標題跳脫，不讀取真實題本或作答。

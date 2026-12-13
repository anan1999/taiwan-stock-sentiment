# 臺指選擇權觀察資料

在專案目錄執行 `python derivatives.py` 或從 Python 呼叫 `derivatives.update()`。程式以本機已下載的 TWSE 交易日為基準，只補缺漏欄位。台北時間 16 時前排除當日。連線失敗時保留已驗證資料，再次執行會補抓。測試指令為 `python -m unittest test_derivatives`。

## 資料來源與單位

- [臺灣期貨交易所 TXO Put/Call 比](https://www.taifex.com.tw/cht/3/dlPcRatio)提供成交量比 `pc` 與未平倉量比 `oi`。均為賣權除以買權乘 100，83.91 即 83.91%。官方表合併一週到期與各到期月份契約。程式按最多 30 個日曆日分段下載，以原始口數驗證百分比與日期。
- [期交所指數專區](https://www.taifex.com.tw/indes/index.aspx)提供近三年的 TAIWAN VIX 收盤指數 `vix`。其意義是市場對未來 30 天台股波動的預期，以年化波動率乘 100 表達。[期交所指標說明](https://www.taifex.com.tw/cht/9/tradersQAProducts)可查計算概念。使用收盤指數，不取收盤前 1 分鐘平均。
- 快取 `watch_cache/derivatives.json` 以 ISO 交易日為鍵，未取得的欄位留缺。針對上午 09:00 報表請匹配嚴格早於觀察日的最近交易日，若該日缺漏則顯示無資料。盤後結果不可拿來解釋同日上午已知的資訊。程式未填補舊值，也未推估未來日期。
- 選擇權部位包含避險和價差策略，波動預期也沒有漲跌方向。指標僅供市場背景比較。此接入僅用期交所公開資料，若要轉發或商用，應另確認授權條件。

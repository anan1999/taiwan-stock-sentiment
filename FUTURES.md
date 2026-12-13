# 臺股期貨外資及陸資未平倉

在專案目錄執行 `python futures_watch.py`，或在 Python 呼叫 `futures_watch.update()`。兩者只補最近 20 個本機 TWSE 交易日中的缺漏。交易日取自 `watch_cache/YYYYMM.json`，台北時間 16 時前排除當日。若尚未建立日曆，先執行 `python market_watch.py`。

需要補歷史時，手動執行 `python futures_watch.py --history` 檢查全部本機交易日。也能用 `update(days=[date(2026, 12, 11)])` 指定要檢查的交易日，`date` 來自 `datetime`。每批涵蓋最多 30 個日曆日，按日期由新往舊查詢，批次間至少等一秒。連續失敗三批即停止。每批驗證成功後以原子寫入保存，未取得的日期留缺，下次在同一範圍重新執行即可補抓。已存日期不重抓。

## 資料和單位

從[期交所三大法人依日期區分各期貨契約](https://www.taifex.com.tw/cht/3/futContractsDateView)的 CSV 下載功能取得。公開下載路徑為 `/cht/3/futContractsDateDown`，查詢參數為 `queryStartDate`、`queryEndDate`（西元 YYYY/MM/DD）和 `commodityId=TXF`。只取「臺股期貨」及「外資及陸資」同一列，排除小型、微型契約與其他法人。

`watch_cache/futures.json` 以 ISO 交易日為鍵。每筆均為收盤後的未平倉口數，單位為口。

| 欄位 | CSV 欄名 |
| --- | --- |
| `long` | 多方未平倉口數 |
| `short` | 空方未平倉口數 |
| `net` | 多空未平倉口數淨額 |

`parse_futures(raw, day)` 讀取單日 CSV 位元組與指定交易日，檢查日期、唯一性、多空口數非負及 `long - short == net`。例如 [2026-12-11 官方查詢頁](https://www.taifex.com.tw/cht/3/futContractsDate?queryDate=2026%2F12%2F11&commodityId=TXF)的外資列與 CSV 相符。多方 11,818 口減空方 108,471 口，等於淨額 −96,653 口。當天的交易口數淨額 +3,386 口屬另一欄。

上午 09:00 的觀察應對齊嚴格早於觀察日的最近一個 TWSE 交易日。該日缺資料時留空。部位可能反映避險與套利，單憑淨額無法判斷後市方向。

## 初次核對

2024-07-01 至 2026-12-11 共 596 個本機交易日，596 筆均通過多空口數及淨額核對。另抽查 [2024-07-01](https://www.taifex.com.tw/cht/3/futContractsDate?queryDate=2024%2F07%2F01&commodityId=TXF)、[2025-06-18](https://www.taifex.com.tw/cht/3/futContractsDate?queryDate=2025%2F06%2F18&commodityId=TXF) 和上列 2026-12-11 的官方查詢頁，三個欄位均與 CSV 一致。可執行 `python -B -X utf8 -m unittest test_futures_watch` 進行離線測試。

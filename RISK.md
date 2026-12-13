# 樣本外權益與風險

`research_risk.py` 使用標準函式庫和本專案的 `walkforward.py`，不讀寫行情或報告。可用下列合成範例離線重算。

```python
from datetime import date, timedelta
from walkforward import evaluate
from research_risk import equity_curve, risk_summary, block_bootstrap, benjamini_hochberg

days = [(date(2025, 1, 6) + timedelta(days=i)).isoformat() for i in range(42)]
prices = {d: [100 + i % 7] for i, d in enumerate(days) if date.fromisoformat(d).weekday() < 5}
signals = [{"date": d, "value": -25} for d in days[:35]]
ev = evaluate(signals, prices, train_size=10, test_size=5, min_train_trades=2, horizon=1)
costs = {k: ev["params"][k] for k in ("fee_bps", "tax_bps", "slippage_bps")}
curve = equity_curve(ev["trades"], prices, start=ev["folds"][0]["test_start"],
                     end=max(prices), **costs)
print(risk_summary(curve))
print(block_bootstrap([r["return"] for r in curve]))
print(benjamini_hochberg([0.03, None, 0.01]))
```

## 曲線與統計

- `equity_curve` 預設涵蓋所有行情日。`start`、`end` 用 YYYY-MM-DD，包含兩端。比較策略和基準時使用相同的樣本外期間，延伸至兩者最後出場，避免納入訓練期或無關的尾端空倉日。每筆交易都須完整落在所選區間內。
- 依日期遞增提供 `walkforward.evaluate` 的 `trades` 或 `benchmark_trades`。每筆須有 `entry_date`、`exit_date`、`entry_price`、`exit_price`、`gross`、`net`。程式核對進出價與報酬，拒絕持倉重疊、同日進出或出場當日再進場。費率應與評估設定相同，預設雙邊手續費 14.25 基點、雙邊滑價 5 基點、賣方稅 30 基點。
- 期初現金 1，空倉利息為零。以「現金 ÷〔進場收盤價 × (1 + 買方成本率)〕」計算可持有的零碎單位。每日權益為單位數乘收盤價，出場日再乘 (1 − 賣方成本率)。程式先算價格比率，避免零成本同價交易產生捨入損益。報酬以小數表示，每日 `return` 為當日權益除以前一日權益再減 1，首日以 1 為分母，含進場成本。
- 每個行情鍵對應一列 `date`、`equity`、`return`，空倉日也保留。窗口內已提供的行情首欄須為正且有限的收盤價。持有期間缺任何週一至週五行情會拋出 `ValueError`，沿用 [滾動評估的日曆規則](WALKFORWARD.md)，因此平日休市也可能遭排除。週末若有報價照列。空倉時不補缺日，資料不完整會影響樣本日數和波動率。
- `risk_summary` 回傳日數 `n_days`、終值減 1 的 `total_return`、相對歷史最高權益（含期初 1）的最小跌幅 `max_drawdown`（零或負值），以及全部日算術報酬的樣本標準差乘 √252 的 `annualized_volatility`。少於兩日不估波動率，空曲線日數為 0，其餘皆為空值。若有行情但無交易，直接呼叫曲線函式會得到全現金路徑，這與評估器的無交易績效空值意義不同。

## 重抽樣與多重比較

`block_bootstrap` 按輸入順序計算樣本數 `n` 及算術均值 `mean`。預設固定亂數種子 2026，重抽 1,000 次。每次均勻抽取起點，連取 5 筆，越過尾端時繞回開頭。重複抽區塊至原樣本長度，截去多餘部分。樣本少於兩個完整區塊時，區間和 p 值均為空值。空樣本均值也是空值。

- `ci_low`、`ci_high` 為重抽均值的第 2.5 與 97.5 百分位，按排序位置 (樣本個數 − 1) × 分位數線性內插。這是歷史平均報酬的估計區間，無法預測未來報酬範圍。
- `p_value` 的雙尾檢定假設均值為零。將每次重抽均值減去觀察均值，計算絕對值至少等於觀察均值絕對值的次數，回傳 (次數 + 1) ÷ (重抽次數 + 1)。零均值假設是否適合該市場需另行判斷。欲研究相對基準的差異，可先對齊同日，再逐日相減後重抽。
- `benjamini_hochberg` 對同一組檢定的有效 p 值由小到大排序，從尾端取「p 值 × 有效筆數 ÷ 名次」的累積最小值，上限為 1，還原輸入順序。空值保留且不計入筆數。應預先定義整組檢定並納入所有有效結果，任意相依的檢定無法保證控制錯誤發現率。

區塊重抽保留部分短期相依，不假定每日報酬獨立同分布。區塊長度、樣本稀少、極少交易、結構改變與事後挑參數都會影響可信度。此程序沒有在每次重抽中重新訓練策略。未還原價格、成本假設和資料時點的侷限仍適用，任何區間或調整後 p 值都無法單獨證明策略有效。

## 圖表與稀疏差異

可選安裝 matplotlib 後執行 python research_plot.py，從既有聚合研究報告產生 watch_cache/research_equity.png。圖僅標記探索性資料，不載入文章或帳號。

報告會列出相對基準每日報酬差非零的天數。大量零值與少數非零日會影響區間及p值的穩定性；非零日數也不等於獨立樣本數，不能只按行情日數推定證據充分。

p值計數保留大於等於比較，另以相對容差1e-12、絕對容差0辨認數值同值，避免浮點求和次序排除理論同值。亂數種子固定，p值最小解析度仍受重抽次數限制。

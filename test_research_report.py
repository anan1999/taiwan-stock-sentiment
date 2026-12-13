import unittest
from research_report import attach_risk

class ReportRiskTest(unittest.TestCase):
    def test_daily_path_uses_intraholding_drawdown(self):
        prices={"2025-01-01":[100],"2025-01-02":[100],"2025-01-03":[50],"2025-01-06":[100]}
        trade={"signal_date":"2025-01-01","entry_date":"2025-01-02","exit_date":"2025-01-06",
               "entry_price":100,"exit_price":100,"gross":0,"net":0}
        evaluation={"params":{"fee_bps":0,"tax_bps":0,"slippage_bps":0},
                    "trades":[trade],"benchmark_trades":[trade.copy()],
                    "folds":[{"test_start":"2025-01-01","test_end":"2025-01-06"}],"net":0,"benchmark":0}
        report=attach_risk(evaluation,prices)
        self.assertEqual(report["strategy"]["total_return"],0)
        self.assertEqual(report["strategy"]["max_drawdown"],-0.5)
        self.assertEqual(report["daily_excess"]["mean"],0)
        self.assertIsNone(report["daily_excess"]["p_value"])

    def test_empty_mode_has_unavailable_risk(self):
        evaluation={"params":{"fee_bps":0,"tax_bps":0,"slippage_bps":0},
                    "trades":[],"benchmark_trades":[],"folds":[]}
        result=attach_risk(evaluation,{})
        self.assertIsNone(result["strategy"]["total_return"])
        self.assertIsNone(result["daily_excess"]["p_value"])

    def test_flat_strategy_keeps_live_benchmark(self):
        prices={"2025-01-01":[100],"2025-01-02":[100],"2025-01-03":[110]}
        benchmark={"signal_date":"2025-01-01","entry_date":"2025-01-02","exit_date":"2025-01-03",
                   "entry_price":100,"exit_price":110,"gross":0.1,"net":0.1}
        data={"params":{"fee_bps":0,"tax_bps":0,"slippage_bps":0},"trades":[],
              "benchmark_trades":[benchmark],"folds":[{"test_start":"2025-01-01","test_end":"2025-01-03"}],
              "net":None,"benchmark":0.1}
        report=attach_risk(data,prices)
        self.assertEqual(len(report["strategy_curve"]),3)
        self.assertEqual(report["strategy"]["total_return"],0)
        self.assertAlmostEqual(report["benchmark"]["total_return"],0.1)

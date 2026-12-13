import math
import unittest
import skew_math as model
from test_skew_math import option,future,DAY

class SkewBoundaryTests(unittest.TestCase):
    def test_exact_relative_spread_boundary_and_subnormal_mid(self):
        quote={'bid':.9,'ask':1.1,'volume':1,'open_interest':1}
        self.assertEqual(model._mid(quote,.2,model.DEFAULTS),1)
        self.assertIsNone(model._mid(dict(quote,ask=1.100001),.2,model.DEFAULTS))
        tiny=math.ulp(0.0)
        self.assertEqual(model._mid(dict(quote,bid=tiny,ask=tiny),.2,model.DEFAULTS),tiny)

    def test_exact_delta_gap_boundary_and_actual_outside(self):
        for low,expected in ((.15,'ok'),(.14999,'insufficient')):
            rows=[option(kind,delta,.2) for kind in ('C','P') for delta in (low,.30)]
            report=model.compute_skew(rows,[future()],DAY)
            self.assertEqual(report['status'],expected)
            if expected=='ok':self.assertAlmostEqual(report['skew_pp'],0,places=6)

    def test_tiny_atm_volatility_is_not_replaced_by_solver_floor(self):
        premium=7.978845608028654e-6
        iv=model.implied_vol(premium,20000,20000,1,'C')
        self.assertAlmostEqual(iv/1e-9,1,places=9)
        self.assertAlmostEqual(model.black76_price(20000,20000,1,iv,'C')/premium,1,places=10)

    def test_small_premiums_tolerate_final_double_precision_cancellation(self):
        cases=[(2.8555730662779587e-6,36551.,38013.04,2/365,'C'),
               (.15,40000.,39900.,5/365,'P'),
               (.1,36549.5,36550.,(5-1/96)/365,'C')]
        for premium,F,K,t,kind in cases:
            with self.subTest(premium=premium,F=F,K=K):
                iv=model.implied_vol(premium,F,K,t,kind)
                self.assertIsNotNone(iv)
                self.assertLessEqual(abs(model.black76_price(F,K,t,iv,kind)/premium-1),1e-10)
        self.assertAlmostEqual(model.implied_vol(*cases[0]),.1,places=10)

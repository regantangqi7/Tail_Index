"""成交金额折算整数指数份数，不将计划份数当作成交。"""
from decimal import Decimal
import unittest
import pandas as pd
from tail_index.fills import infer_index_price


class FillConfirmationTests(unittest.TestCase):
    def sample(self, a_qty=140, b_qty=60, side='买入'):
        basket = pd.DataFrame({'证券代码':['A','B'], '交易市场':['X','X'], '每份股数':[2,1]})
        fills = pd.DataFrame({'证券代码':['A','B'], '交易市场':['X','X'],
            '委托方向':[side]*2, '委托数量':[200,100],
            '成交数量':[a_qty,b_qty], '成交均价':[10,20]})
        return fills,basket

    def test_partial_execution_confirms_cash_equivalent_units_and_stock_gaps(self):
        fills,basket = self.sample()
        detail,summary = infer_index_price(fills,basket,100)
        self.assertEqual(summary.get('成交点位_USD'),Decimal(40))
        self.assertEqual(summary.get('成交份数'),65)
        self.assertIsInstance(summary['成交份数'],int)
        self.assertEqual(summary['原计划指数份数'],100)
        self.assertEqual(summary['成交与计划份数差'],-35)
        self.assertEqual(summary['指数名义成交金额_USD'],2600)
        self.assertFalse(summary['原委托全部成交'])
        self.assertEqual(detail['股数偏差'].tolist(),[10,-5])
        self.assertEqual(detail['偏差金额_USD'].sum(),0)

    def test_half_unit_rounds_up_instead_of_bankers_rounding(self):
        fills,basket = self.sample(a_qty=138)
        _,summary = infer_index_price(fills,basket,100)
        self.assertEqual(summary.get('取整前成交份数'),Decimal('64.5'))
        self.assertEqual(summary.get('成交份数'),65)
        self.assertEqual(summary['名义与股票成交金额差_USD'],20)

    def test_below_half_unit_rounds_down_and_retains_cash_difference(self):
        fills,basket = self.sample(a_qty=137)
        _,summary = infer_index_price(fills,basket)
        self.assertEqual(summary.get('成交份数'),64)
        self.assertEqual(summary['指数名义成交金额_USD'],2560)
        self.assertEqual(summary['实际成交金额_USD'],2570)
        self.assertEqual(summary['名义与股票成交金额差_USD'],-10)

    def test_planned_units_do_not_cap_confirmation_and_sell_is_positive(self):
        fills,basket = self.sample(side='卖出')
        _,summary = infer_index_price(fills,basket,10)
        self.assertEqual(summary.get('成交份数'),65)
        self.assertEqual(summary['成交与计划份数差'],55)

    def test_missing_price_leaves_price_units_and_notional_blank(self):
        fills,basket = self.sample(b_qty=0)
        detail,summary = infer_index_price(fills,basket,100)
        for field in ['成交点位_USD','成交份数','取整前成交份数','指数名义成交金额_USD',
                      '名义与股票成交金额差_USD']:
            self.assertIn(field,summary)
            self.assertIsNone(summary[field])
        self.assertIn('B',summary['未成交成分'])
        self.assertTrue(detail['股数偏差'].isna().all())

    def test_tiny_trade_shows_zero_units_without_fabricating_one(self):
        fills,basket = self.sample(a_qty=1,b_qty=1)
        basket['每份股数'] = [20,10]
        _,summary = infer_index_price(fills,basket,100)
        self.assertEqual(summary.get('成交份数'),0)
        self.assertIn('不足',summary['反算状态'])

    def test_original_cash_amount_and_repeating_average_preserve_exact_half(self):
        # 3股共13美元，每份2股：成交均价13/3，准确份数为1.5，须得到2份。
        basket = pd.DataFrame({'证券代码':['A'],'交易市场':['X'],'每份股数':[2]})
        fills = pd.DataFrame({'证券代码':['A'],'交易市场':['X'],'委托方向':['买入'],
            '委托数量':[4],'成交数量':[3], '成交均价':[Decimal(13)/3],
            '成交金额':[Decimal(13)]})
        _,summary = infer_index_price(fills,basket,2)
        self.assertEqual(summary['实际成交金额_USD'],13)
        self.assertEqual(summary.get('成交份数'),2)

    def test_original_amount_must_agree_with_quantity_and_price(self):
        fills,basket = self.sample()
        fills['成交金额'] = [1401,1200]
        with self.assertRaisesRegex(ValueError,'成交金额'):
            infer_index_price(fills,basket)


if __name__=='__main__': unittest.main()

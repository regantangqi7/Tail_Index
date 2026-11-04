from decimal import Decimal
import unittest
import pandas as pd
from tail_index.orders import calculate_orders
from tail_index.fills import infer_index_price
from tail_index.indexdata import latest_file as common_latest_file
def latest_file(files,folder,prefix,as_of):
    return common_latest_file({'files':files},folder,prefix,as_of)
class TradingTests(unittest.TestCase):
    def setUp(self):
        self.basket = pd.DataFrame({'证券代码':['AAA UW Equity','BBB UN Equity'],
            '清单股数':[1.25, .25], '调整后开盘参考价':[50,50]})
        # 清单基准价值75，当前篮子95；指数报价100仅供对照，金额190应得到2份。
        self.quotes = pd.DataFrame({'PX_LAST':[100,60,80,7], 'CRNCY':['USD','USD','USD','CNY']},
            index=['TEST Index','AAA UW Equity','BBB UN Equity','USDCNY Curncy'])
        self.quotes['EQY_PRIM_EXCH_SHRT']=[None,'UW','UN',None]
        self.quotes['ID_MIC_PRIM_EXCH']=[None,'XNGS','XNYS',None]

    def calc(self, kind='金额', value=190, currency='USD', quotes=None):
        return calculate_orders(self.basket, self.quotes if quotes is None else quotes,
            'TEST Index', kind, value, currency,usd_cny=7 if currency=='CNY' else None)

    def test_amount_uses_current_basket_reference_and_half_up(self):
        detail, summary = self.calc()
        self.assertEqual(summary['指数份数'], Decimal('2'))
        self.assertEqual(detail['委托数量'].tolist(), [3,1])  # 2.5 -> 3, 0.5 -> 1
        self.assertEqual(detail['参考金额_USD'].sum(), 260)

    def test_amount_floors_index_units_and_preserves_original_target(self):
        detail,summary = self.calc(value=250)
        self.assertEqual(summary['指数份数'],2)
        self.assertIsInstance(summary['指数份数'],int)
        self.assertEqual(summary['目标金额_USD'],Decimal(250))
        self.assertEqual(summary['整数份数对应金额_USD'],Decimal(190))
        self.assertEqual(summary['份数取整差额_USD'],Decimal(-60))
        self.assertEqual(detail['委托数量'].tolist(),[3,1])

    def test_cny_target_uses_same_index_floor(self):
        a,sa = self.calc(value=250)
        b,sb = self.calc(value=1750,currency='CNY')
        self.assertEqual(sb['指数份数'],2)
        self.assertEqual(sa['目标金额_USD'],sb['目标金额_USD'])
        pd.testing.assert_frame_equal(a,b)

    def test_explicit_fractional_index_units_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'整数'):self.calc(kind='份数',value=2.5)

    def test_amount_below_one_index_unit_is_not_rounded_up(self):
        with self.assertRaisesRegex(ValueError,'不足1份|零份'):self.calc(value=94)

    def test_cny_and_usd_equivalent(self):
        a,_ = self.calc()
        b,_ = self.calc(value=1330, currency='CNY')
        pd.testing.assert_frame_equal(a,b)

    def test_units_do_not_depend_on_input_currency(self):
        detail, summary = self.calc(kind='份数', value=2, currency='')
        self.assertEqual(detail['委托数量'].tolist(), [3,1])
        self.assertEqual(summary['目标金额_USD'], Decimal('190'))

    def test_missing_price_stops(self):
        q = self.quotes.drop('AAA UW Equity')
        with self.assertRaises(ValueError): self.calc(quotes=q)

    def test_non_usd_stock_stops(self):
        q = self.quotes.copy(); q.loc['BBB UN Equity','CRNCY']='HKD'
        with self.assertRaises(ValueError): self.calc(quotes=q)

    def test_unknown_market_stops(self):
        self.basket.loc[0,'证券代码']='AAA ZZ Equity'
        q=self.quotes.rename(index={'AAA UW Equity':'AAA ZZ Equity'})
        with self.assertRaises(ValueError): self.calc(quotes=q)

    def test_invalid_amount_stops(self):
        for value in [0,-1,float('nan'),float('inf')]:
            with self.subTest(value=value), self.assertRaises(ValueError): self.calc(value=value)

    def test_future_and_verification_files_excluded(self):
        files=[{'dir':'MSCI/AugmentedData/csv/指数计算清单','name':f'TEST_指数计算清单_{d}.csv','date':d,'path':f'MSCI/AugmentedData/csv/指数计算清单/TEST_指数计算清单_{d}.csv'} for d in ['20261023','20261026','20261027']]
        files.append(dict(files[2],dir='MSCI/AugmentedData/csv/指数计算清单验证'))
        result=latest_file(files,'msci/augmenteddata/csv/指数计算清单','TEST_指数计算清单_','20261026')
        self.assertEqual(result['date'],'20261026')

    def test_ambiguous_date_stops(self):
        f={'dir':'x','name':'TEST_20261026.csv','date':'20261026','path':'x/TEST_20261026.csv'}
        with self.assertRaises(ValueError): latest_file([f,f],'x','TEST_','20261026')


class InverseTests(unittest.TestCase):
    def setUp(self):
        self.basket = pd.DataFrame({'证券代码':['AAA','BBB'], '交易市场':['纳斯达克','纽交所'],
                                    '每份股数':[2,.5]})
        self.fills = pd.DataFrame({'证券代码':['AAA','AAA','BBB'],
            '交易市场':['纳斯达克','纳斯达克','纽交所'], '委托方向':['买入']*3,
            '委托数量':[6,4,5], '成交数量':[6,4,5], '成交均价':[100,110,40]})

    def calc(self): return infer_index_price(self.fills,self.basket,Decimal('5'))

    def test_quantity_weighted_price_and_per_unit_formula(self):
        detail, summary=self.calc()
        self.assertEqual(summary['成交点位_USD'],Decimal('228'))
        self.assertEqual(detail.loc[0,'成交均价_USD'],104)
        self.assertEqual(summary['实际成交金额_USD'],Decimal('1240'))
        self.assertEqual(summary['成交份数'],5)
        self.assertEqual(summary['指数名义成交金额_USD'],Decimal('1140'))
        self.assertEqual(summary['名义与股票成交金额差_USD'],Decimal('-100'))

    def test_missing_constituent_does_not_publish_complete_price(self):
        self.fills=self.fills.iloc[:2]
        _,summary=self.calc()
        self.assertIsNone(summary['成交点位_USD'])
        self.assertEqual(summary['未成交成分'],['BBB'])

    def test_zero_fill_with_blank_price_is_allowed(self):
        self.fills.loc[2,['成交数量','成交均价']]=[0,None]
        _,summary=self.calc()
        self.assertIsNone(summary['成交点位_USD'])

    def test_partial_fill_all_constituents_can_provide_reference(self):
        self.fills.loc[2,'成交数量']=2
        _,summary=self.calc()
        self.assertEqual(summary['成交点位_USD'],Decimal('228'))
        self.assertFalse(summary['原委托全部成交'])

    def test_blank_fill_quantity_is_not_assumed_full(self):
        self.fills.loc[0,'成交数量']=None
        with self.assertRaises(ValueError): self.calc()

    def test_filled_quantity_cannot_exceed_order_quantity(self):
        self.fills.loc[0,'成交数量']=7
        with self.assertRaises(ValueError): self.calc()

    def test_missing_positive_fill_price_stops(self):
        self.fills.loc[0,'成交均价']=None
        with self.assertRaises(ValueError): self.calc()

    def test_mixed_directions_stops(self):
        self.fills.loc[0,'委托方向']='卖出'
        with self.assertRaises(ValueError): self.calc()

    def test_sell_reference_point_stays_positive(self):
        self.fills['委托方向']='卖出'
        _,summary=self.calc()
        self.assertEqual(summary['成交点位_USD'],Decimal('228'))

    def test_unknown_stock_and_market_stops(self):
        self.fills.loc[0,'交易市场']='纽交所'
        with self.assertRaises(ValueError): self.calc()



from pathlib import Path
import sys,unittest
from decimal import Decimal
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
try:
    from tail_index.index_reference import calculate_index_reference,validate_quote_dates
except ImportError:
    calculate_index_reference=validate_quote_dates=None

class FormulaTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(callable(calculate_index_reference),'缺少独立参考点位计算模块')
        self.basket=pd.DataFrame({'证券代码':['AAA UW Equity','BBB UN Equity'],
            '清单股数':[1.25,.25],'调整后开盘参考价':[50,50]})
        self.quotes=pd.DataFrame({'PX_LAST':[1000,60,80], 'CRNCY':['USD']*3,
            'LAST_UPDATE_DT':['2000-01-01','2026-10-26','2026-10-26']},
            index=['TEST Index','AAA UW Equity','BBB UN Equity'])

    def test_weighted_relative_return_matches_per_unit_value(self):
        detail,result=calculate_index_reference(self.basket,self.quotes,'TEST Index')
        self.assertEqual(result['参考点位_USD'],Decimal(95))
        self.assertEqual(result['清单基准点位_USD'],Decimal(75))
        self.assertAlmostEqual(detail['清单基准权重'].sum(),1)
        self.assertAlmostEqual(75*(detail['清单基准权重']*detail['价格变动倍数']).sum(),95)

    def test_uniform_rise_in_stocks_changes_reference(self):
        self.quotes.loc[['AAA UW Equity','BBB UN Equity'],'PX_LAST'] *= 1.1
        _,result=calculate_index_reference(self.basket,self.quotes,'TEST Index')
        self.assertAlmostEqual(float(result['参考点位_USD']),104.5)

    def test_missing_index_does_not_block(self):
        _,result=calculate_index_reference(self.basket,self.quotes.drop('TEST Index'),'TEST Index')
        self.assertEqual(result['参考点位_USD'],Decimal(95))
        self.assertIsNone(result['彭博指数对照价_USD'])

    def test_missing_constituent_stops(self):
        with self.assertRaises(ValueError):
            calculate_index_reference(self.basket,self.quotes.drop('AAA UW Equity'),'TEST Index')

    def test_non_usd_constituent_stops(self):
        self.quotes.loc['AAA UW Equity','CRNCY']='HKD'
        with self.assertRaises(ValueError):calculate_index_reference(self.basket,self.quotes,'TEST Index')

    def test_duplicate_constituent_stops(self):
        duplicate=pd.concat([self.basket,self.basket.iloc[:1]])
        with self.assertRaises(ValueError):calculate_index_reference(duplicate,self.quotes,'TEST Index')

    def test_required_dates_do_not_include_stale_optional_index(self):
        validate_quote_dates(self.quotes,self.basket['证券代码'].tolist(),'20261026',7)

    def test_missing_stock_date_stops(self):
        self.quotes.loc['AAA UW Equity','LAST_UPDATE_DT']=None
        with self.assertRaises(ValueError):validate_quote_dates(self.quotes,['AAA UW Equity'],'20261026',7)

    def test_future_stock_date_stops(self):
        self.quotes.loc['AAA UW Equity','LAST_UPDATE_DT']='2026-10-27'
        with self.assertRaises(ValueError):validate_quote_dates(self.quotes,['AAA UW Equity'],'20261026',7)

if __name__=='__main__':unittest.main(verbosity=2)

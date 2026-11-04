from pathlib import Path
from decimal import Decimal
import tempfile
import unittest
import pandas as pd
from tail_index import api

ROOT=Path(__file__).resolve().parents[1]


class DailyInverseTests(unittest.TestCase):
    def test_real_close_inventory_accepts_sell_close_direction(self):
        with tempfile.TemporaryDirectory() as folder:
            result=api.inventory(ROOT,'20261029',output_dir=folder)
        self.assertTrue(result.tables['客户指数持仓']['指数份数'].eq(0).all())
        self.assertTrue(result.tables['客户指数股票持仓']['证券数量'].eq(0).all())
        sold=result.tables['指数成交'].loc[lambda x:x['买卖方向'].eq('卖出')]
        self.assertEqual(sold['原交易方向'].tolist(),['卖出平仓']*3)

    def test_report_only_returns_all_notes_and_pooled_index_prices(self):
        with tempfile.TemporaryDirectory() as folder:
            result=api.daily_inverse(ROOT,'输入/成交回报/定制指数成交回报_20261029.xlsx',output_dir=folder)
        summary=result.tables['指数汇总']
        self.assertEqual(len(summary),3)
        self.assertEqual(len(result.tables['逐笔反算']),3)
        units=summary.set_index('指数代码')['成交份数'].to_dict()
        self.assertEqual(units,{'NU119053':10831,'MXUS0SO':7730,'MXUS0ST':2884})
        self.assertNotIn('原委托全部成交',summary.columns)

    def test_six_opening_notes_are_retained_but_indices_are_pooled(self):
        with tempfile.TemporaryDirectory() as folder:
            result=api.daily_inverse(ROOT,'输入/成交回报/定制指数成交回报_20261026.xlsx',output_dir=folder)
        self.assertEqual(len(result.tables['逐笔反算']),6)
        self.assertEqual(len(result.tables['指数汇总']),3)

    def test_summary_recomputes_each_stock_vwap_not_average_of_batch_points(self):
        from tail_index.fills import infer_report_groups
        basket=pd.DataFrame({'证券代码':['A UW Equity','B UW Equity'],'清单股数':[1,1]})
        stocks=pd.DataFrame([
            ['C','I','I','买入','A',Decimal(10),Decimal(100)],
            ['C','I','I','买入','B',Decimal(1),Decimal(20)],
            ['C','I','I_2','买入','A',Decimal(1),Decimal(30)],
            ['C','I','I_2','买入','B',Decimal(10),Decimal(500)]],
            columns=['客户名称','指数代码','备注','买卖方向','证券代码','交易数量','交易金额'])
        tables=infer_report_groups(stocks,{'I':basket})
        point=tables['指数汇总'].iloc[0]['成交点位_USD']
        self.assertEqual(point,Decimal(650)/11) # 逐股池化点位650/11，不是分笔点位的算术均值55。
        self.assertEqual(tables['指数汇总'].iloc[0]['实际成交金额_USD'],650)
        self.assertEqual(tables['指数汇总'].iloc[0]['成交份数'],11)

    def test_buy_sell_and_clients_are_not_mixed_in_batch_results(self):
        from tail_index.fills import infer_report_groups
        basket=pd.DataFrame({'证券代码':['A UW Equity'],'清单股数':[1]})
        stocks=pd.DataFrame([['甲','I','I','买入','A',Decimal(2),Decimal(20)],
                             ['乙','I','I','卖出','A',Decimal(3),Decimal(60)]],
            columns=['客户名称','指数代码','备注','买卖方向','证券代码','交易数量','交易金额'])
        tables=infer_report_groups(stocks,{'I':basket})
        self.assertEqual(len(tables['逐笔反算']),2)
        self.assertEqual(len(tables['指数汇总']),2)


if __name__=='__main__':unittest.main()

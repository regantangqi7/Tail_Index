from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from openpyxl import Workbook
from tail_index.reports import load_reports
from tail_index.holdings import build_holdings
from tail_index.hedge import position_checks
import pandas as pd


class UnitVarianceTests(unittest.TestCase):
    def fixture(self, folder, *, implied=9698, official=9696, side='买入', multiple=False):
        b=Workbook();s=b.active
        s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
        s.append(['20261117','1','报单委托','AAA','纳斯达克',side,19396,19396,implied*10,'NU148548_1','USD'])
        b.save(folder/'境外现货委托明细20261117.xlsx');b.close()
        b=Workbook();s=b.active;s.title='隔夜成交回报'
        s.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
        s.append(['NU148548','NU148548',side,official,10,official*10,'甲'])
        if multiple:s.append(['NU148548','NU148548',side,1,10,10,'乙'])
        b.save(folder/'跨境收益互换成交回报20261117_隔夜.xlsx');b.close()

    def test_small_unit_variance_preserves_actual_stock_and_official_units(self):
        for side in ['买入','卖出']:
            with self.subTest(side=side),tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp);self.fixture(p,side=side)
                data=load_reports(p,'20261118')
                self.assertEqual(data.index_trades.iloc[0]['交易份数'],9696)
                self.assertEqual(data.stock_trades.iloc[0]['交易数量'],19396)
                self.assertEqual(data.checks.iloc[0]['金额差额USD'],20)
                self.assertEqual(data.checks.iloc[0]['反推与隔夜份数差'],2)
                self.assertIn('对冲份数差异',data.checks.iloc[0]['匹配依据'])
                tables=build_holdings(data)
                check=position_checks(tables['客户指数持仓'],tables['客户指数股票持仓'],
                    pd.DataFrame([{'指数代码':'NU148548','证券代码':'AAA','每份指数股数':2}]))
                self.assertEqual(check.iloc[0]['理论取整股数'],19392 if side=='买入' else -19392)
                self.assertEqual(check.iloc[0]['建议调整股数'],4)
                self.assertEqual(check.iloc[0]['建议方向'],'卖出' if side=='买入' else '买入')
                self.assertTrue(data.adjustment_trades.empty)
                from tail_index.quota import load_quota_inventory
                quota,_=load_quota_inventory(p,'20261118',['NU148548'],report_dir=p)
                self.assertEqual(quota.iloc[0]['交易份数'],9696)

    def test_unbounded_and_ambiguous_variance_still_stops(self):
        for params in [dict(implied=9699),dict(implied=9698.5),dict(official=100,implied=102),
                       dict(multiple=True),dict(official=9696.1)]:
            with self.subTest(params=params),tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp);self.fixture(p,**params)
                with self.assertRaisesRegex(ValueError,'匹配'):load_reports(p,'20261118')

    def test_rounding_residual_and_underhedge_are_allowed_in_bounds(self):
        for implied in [9697.9573,9694.1]:
            with self.subTest(implied=implied),tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp);self.fixture(p,implied=implied)
                self.assertEqual(load_reports(p,'20261118').index_trades.iloc[0]['交易份数'],9696)

    def test_actual_adjustment_removes_current_recommendation(self):
        from openpyxl import load_workbook
        from tail_index.adjustments import inventory_suggestions
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.fixture(p)
            path=p/'境外现货委托明细20261117.xlsx'
            b=load_workbook(path)
            b.active.append(['20261117','2','报单委托','AAA','纳斯达克','卖出',4,4,40,'定制化指数对冲调整','USD'])
            b.save(path);b.close()
            data=load_reports(p,'20261118');tables=build_holdings(data)
            components=pd.DataFrame([{'指数代码':'NU148548','证券代码':'AAA','每份指数股数':2}])
            inventory_suggestions(p,'20261118',tables,components)
            self.assertEqual(tables['汇总股票持仓'].iloc[0]['证券数量'],19392)
            self.assertEqual(tables['建议调整汇总'].iloc[0]['建议调整股数'],0)
            self.assertEqual(data.index_trades.iloc[0]['交易份数'],9696)

from pathlib import Path
import tempfile,unittest
from openpyxl import Workbook
from tail_index.reports import load_reports,load_index_reports


class NoTradeDaysTests(unittest.TestCase):
    def setup_day(self,folder,mode='ordinary',overnight=True):
        from 测试.test_raw_inventory import RawInventoryTests
        RawInventoryTests().fixtures(folder)
        b=Workbook();s=b.active
        s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
        if mode=='ordinary':s.append(['20261103','B','报单委托','BBB','纳斯达克','买入',2,2,20,'其他业务','USD'])
        elif mode=='adjustment':s.append(['20261103','B','报单委托','AAA','纳斯达克','买入',2,2,20,'定制化指数对冲调整','USD'])
        elif mode in {'zero','badzero','missing'}:s.append(['20261103','B','报单委托','AAA','纳斯达克','买入',2,2 if mode=='missing' else 0,20 if mode!='zero' else 0,'NU123_1','USD'])
        b.save(folder/'境外现货委托明细20261103.xlsx');b.close()
        if overnight:
            b=Workbook();s=b.active;s.title='隔夜成交回报'
            s.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
            if mode=='ordinary':s.append(['BBB','普通股票','买入',2,10,20,'乙'])
            b.save(folder/'跨境收益互换成交回报20261103_隔夜.xlsx');b.close()

    def test_no_index_execution_carries_history_and_retains_audit(self):
        for mode in ['ordinary','zero','empty']:
            for overnight in [False,True]:
                with self.subTest(mode=mode,overnight=overnight),tempfile.TemporaryDirectory() as tmp:
                    p=Path(tmp);self.setup_day(p,mode,overnight)
                    r=load_reports(p,'20261103')
                    self.assertEqual(r.index_trades['交易份数'].sum(),10)
                    self.assertEqual(r.stock_trades['交易数量'].sum(),20)
                    self.assertTrue(r.sources['读取状态'].str.contains('无指数成交').any())
                    if overnight:
                        q,_=load_index_reports(p,'20261103',['NU123'])
                        self.assertEqual(q['交易份数'].sum(),10)

    def test_zero_quantity_with_cash_and_missing_overnight_still_stop(self):
        for mode in ['badzero','missing']:
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp);self.setup_day(p,mode,False)
                with self.assertRaises(ValueError):load_reports(p,'20261103')

    def test_index_overnight_without_stock_execution_is_not_skipped(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.setup_day(p,'empty',True)
            path=p/'跨境收益互换成交回报20261103_隔夜.xlsx'
            b=load_workbook(path);b.active.append(['NU123','指数','买入',10,10,100,'甲']);b.save(path);b.close()
            with self.assertRaises(ValueError):load_reports(p,'20261103')

    def test_ordinary_overnight_only_and_missing_day_both_carry_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.setup_day(p,'ordinary',True)
            (p/'境外现货委托明细20261103.xlsx').unlink()
            r=load_reports(p,'20261116')
            self.assertEqual(r.index_trades['交易份数'].sum(),10)
            self.assertTrue(r.sources['读取状态'].str.contains('无指数成交').any())

    def test_bad_empty_schema_is_not_treated_as_no_trade(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.setup_day(p,'empty',True)
            b=Workbook();b.active.append(['错误列']);b.save(p/'境外现货委托明细20261103.xlsx');b.close()
            with self.assertRaisesRegex(ValueError,'缺少'):
                load_reports(p,'20261103')

    def test_adjustment_only_day_updates_latest_trade_date(self):
        from tail_index import api
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.setup_day(p,'adjustment',False)
            r=api.inventory(p,None,report_dir=p,output_dir=p/'输出')
            self.assertEqual(r.files[0].name,'库存_20261103.xlsx')
            self.assertEqual(r.tables['日期说明'].iloc[0]['最新成交日'],'20261103')
            self.assertEqual(r.tables['汇总股票持仓'].iloc[0]['证券数量'],22)

    def test_legacy_header_only_without_overnight_is_allowed_but_fills_are_not(self):
        for positive in [False,True]:
            with self.subTest(positive=positive),tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp);self.setup_day(p,'empty',False)
                (p/'境外现货委托明细20261103.xlsx').unlink()
                b=Workbook();s=b.active
                s.append(['业务日期','证券代码','委托方向','成交数量','成交金额','备注','客户名称'])
                if positive:s.append(['20261103','AAA','买入',1,10,'NU123','甲'])
                b.save(p/'定制指数成交回报20261103.xlsx');b.close()
                if positive:
                    with self.assertRaisesRegex(ValueError,'缺少配套互换'):load_reports(p,'20261103')
                else:self.assertEqual(load_reports(p,'20261103').index_trades['交易份数'].sum(),10)

    def test_inventory_tracking_and_quota_share_no_trade_day_semantics(self):
        import pandas as pd
        from tail_index import api
        from tail_index.quota import load_quota_inventory
        from tail_index.tracking import value_and_track
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.setup_day(p,'ordinary',True)
            r=load_reports(p,'20261116')
            inv=api.inventory(p,None,report_dir=p,output_dir=p/'输出')
            self.assertEqual(inv.files[0].name,'库存_20261102.xlsx')
            quota,_=load_quota_inventory(p,'20261116',['NU123'],report_dir=p)
            self.assertEqual(quota['交易份数'].sum(),10)
            components=pd.DataFrame([{'指数代码':'NU123','证券代码':'AAA','每份指数股数':2}])
            result=value_and_track(r,components,
                pd.DataFrame([{'指数代码':'NU123','参考点位':12}]),
                pd.DataFrame([{'证券代码':'AAA','证券名称':'AAA','当前价格':6}]),'20261116')
            self.assertEqual(result['汇总指数跟踪'].iloc[0]['指数份数'],10)
            self.assertEqual(result['汇总指数跟踪'].iloc[0]['业务累计盈亏USD'],0)

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
import pandas as pd
from openpyxl import Workbook
from tail_index.reports import load_reports, raw_execution_rows
from tail_index.quota import load_quota_inventory
from tail_index.fills import infer_report_groups

class CustomerRemarkTests(unittest.TestCase):
    def fixtures(self, folder, notes=('CCX45529_1_甲','CCX45529_1_乙'), clients=('甲','乙')):
        b=Workbook(); s=b.active
        s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
        for i,note in enumerate(notes,1):
            s.append(['20261130',str(i),'报单委托','AAA','纳斯达克','买入',10,10,100,note,'USD'])
        path=folder/'境外现货委托明细20261130.xlsx'; b.save(path); b.close()
        b=Workbook(); s=b.active; s.title='隔夜成交回报'
        s.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
        for client in clients:
            s.append(['CCX45529','指数','买入',10,10,100,client])
        b.save(folder/'跨境收益互换成交回报20261130_隔夜.xlsx'); b.close()
        return path

    def test_equal_amount_clients_and_same_batch_number(self):
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); path=self.fixtures(folder)
            raw,_=raw_execution_rows(path,'20261130',['CCX45529'])
            tables=infer_report_groups(raw,{'CCX45529':pd.DataFrame({'证券代码':['AAA UW Equity'],'清单股数':[1]})})
            self.assertEqual(set(tables['逐笔反算']['客户名称']),{'甲','乙'})
            self.assertEqual(len(tables['客户指数汇总']),2)
            self.assertEqual(tables['指数汇总']['成交份数'].tolist(),[20])
            result=load_reports(folder,'20261130')
            self.assertEqual(result.stock_trades['客户名称'].tolist(),['甲','乙'])
            trades,_=load_quota_inventory(folder,'20261130',['CCX45529'],report_dir=folder)
            self.assertEqual(len(trades),2)

    def test_wrong_client_rejected_even_with_equal_amount(self):
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); self.fixtures(folder,notes=('CCX45529_1_甲','CCX45529_1_丙'))
            with self.assertRaisesRegex(ValueError,'客户|匹配'):
                load_reports(folder,'20261130')
            with self.assertRaisesRegex(ValueError,'客户|匹配'):
                load_quota_inventory(folder,'20261130',['CCX45529'],report_dir=folder)

    def test_legacy_and_new_mixed_and_alias(self):
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); path=self.fixtures(folder,notes=('ccx45529_1_Ab基金','CCX45529_1'))
            data=load_reports(folder,'20261130',aliases={'Ab基金':'甲'})
            self.assertEqual(data.stock_trades['客户名称'].tolist(),['甲','乙'])
            raw,_=raw_execution_rows(path,'20261130',['CCX45529'])
            tables=infer_report_groups(raw,{'CCX45529':pd.DataFrame({'证券代码':['AAA UW Equity'],'清单股数':[1]})})
            self.assertEqual(len(tables['逐笔反算']),2)
            self.assertEqual(tables['指数汇总']['成交份数'].tolist(),[20])
            self.assertIn('Ab基金',tables['逐笔反算']['客户名称'].tolist())

    def test_malformed_tag_is_not_ignored(self):
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); path=self.fixtures(folder,notes=('CCX45529_1_','CCX45529_1_乙'))
            with self.assertRaisesRegex(ValueError,'备注'):
                raw_execution_rows(path,'20261130',['CCX45529'])


    def test_api_outputs_client_summary_and_preserves_case(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from tail_index import api
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); path=self.fixtures(folder,notes=('ccx45529_1_Ab基金','CCX45529_1_乙'))
            basket=pd.DataFrame({'证券代码':['AAA UW Equity'],'清单股数':[1]})
            basket.attrs['清单日期']='20261130'
            with patch('tail_index.website.ensure_snapshot',return_value=SimpleNamespace(directory={})), \
                 patch('tail_index.indexdata.discover_indices',return_value={'CCX45529':{}}), \
                 patch('tail_index.api.baskets',return_value=({'CCX45529':basket},pd.DataFrame())):
                result=api.daily_inverse(folder,path,output_dir=folder)
            self.assertEqual(set(result.tables['客户指数汇总']['客户名称']),{'Ab基金','乙'})
            self.assertEqual(result.tables['指数汇总']['成交份数'].tolist(),[20])
            self.assertTrue(any(Path(f).exists() for f in result.files))

    def test_customer_hedge_correction_is_not_other_client_order(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); path=self.fixtures(folder)
            b=load_workbook(path); s=b.active
            s['H2']=12; s['G2']=12; s['I2']=120
            s.append(['20261130','3','报单委托','AAA','纳斯达克','卖出',2,2,20,'CCX45529_1_甲','USD'])
            b.save(path); b.close()
            data=load_reports(folder,'20261130')
            self.assertEqual(data.stock_trades.loc[data.stock_trades['客户名称'].eq('甲'),'买卖方向'].tolist(),['买入','卖出'])
            raw,_=raw_execution_rows(path,'20261130',['CCX45529'])
            tables=infer_report_groups(raw,{'CCX45529':pd.DataFrame({'证券代码':['AAA UW Equity'],'清单股数':[1]})})
            summary=tables['客户指数汇总'].set_index('客户名称')
            self.assertTrue(summary.loc['甲','对冲回补已净额处理'])
            self.assertFalse(summary.loc['乙','对冲回补已净额处理'])
            self.assertEqual(summary['成交份数'].tolist(),[10,10])

    def test_customer_specific_two_unit_difference_retains_official_units(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); path=self.fixtures(folder)
            b=load_workbook(path); b.active['I2']=100020; b.active['I3']=100000; b.save(path); b.close()
            swaps=folder/'跨境收益互换成交回报20261130_隔夜.xlsx'
            b=load_workbook(swaps)
            for i in (2,3): b.active[f'D{i}']=10000; b.active[f'F{i}']=100000
            b.save(swaps); b.close()
            d=load_reports(folder,'20261130')
            self.assertEqual(d.index_trades['交易份数'].tolist(),[10000,10000])
            self.assertEqual(d.checks.loc[d.checks['客户名称'].eq('甲'),'反推与隔夜份数差'].tolist(),[2])
            trades,_=load_quota_inventory(folder,'20261130',['CCX45529'],report_dir=folder)
            self.assertEqual(trades['交易份数'].tolist(),[10000,10000])


    def test_non_index_three_segment_remark_not_mistaken_for_index(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as t:
            folder=Path(t); path=self.fixtures(folder)
            b=load_workbook(path)
            b.active.append(['20261130','3','报单委托','1234','港交所','买入',10,10,100,'55_1234_其他业务','HKD'])
            b.save(path); b.close()
            data=load_reports(folder,'20261130')
            self.assertEqual(len(data.stock_trades),2)
            raw,audit=raw_execution_rows(path,'20261130',['CCX45529'])
            self.assertEqual(len(raw),2)
            self.assertEqual(len(audit),3)

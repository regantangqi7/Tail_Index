from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
from tail_index import api
from tail_index.quota import calculate_quota

ROOT = Path(__file__).resolve().parents[1]


class QuotaInventoryTests(unittest.TestCase):
    def components(self):
        return pd.DataFrame({'指数代码':['M1','M2','S1'],'指数名称':['一','二','三'],
            '证券代码':['A','B','C'],'权重':[1.,1.,1.], '参考点位':[100.,100.,100.],
            '理论可用':[1e9,1e9,1e9]})

    def test_each_index_has_independent_provider_cap_and_integer_floor(self):
        data = self.components()
        data.loc[0, '理论可用'] = 2e9
        data.loc[2, '理论可用'] = 4e9
        data.loc[3] = ['S2','四','D',1.,100.,4e9]
        data.loc[4] = ['S3','五','E',1.,100.,7000.]
        data.loc[5] = ['C1','六','F',1.,100.,4e9]
        data.loc[6] = ['C2','七','G',1.,100.,4e9]
        out,checks=calculate_quota(data,7,msci_indices=['M1','M2'],solactive_indices=['S1','S2','S3'],
            ccx_indices=['C1','C2'],
            occupied_cny={'M1':Decimal('100000001'),'M2':Decimal('1510000000'),
                          'S1':Decimal('2500000001'),'S2':Decimal('3100000000'),'S3':Decimal(0),
                          'C1':Decimal('2400000001'),'C2':Decimal('3100000000')})
        r=out.set_index('指数代码')
        self.assertEqual(r.loc['M1','最大可做份数'],1999999)
        self.assertLessEqual(r.loc['M1','最大可做金额（CNY）'],1399999999)
        self.assertEqual(r.loc['M2','最大可做份数'],0)
        self.assertEqual(r.loc['S1','最大可做份数'],714285)
        self.assertEqual(r.loc['S1','额度限制标的'],'Solactive指数总上限')
        self.assertEqual(r.loc['S2','最大可做份数'],0)
        self.assertEqual(r.loc['S3','最大可做份数'],10)
        self.assertEqual(r.loc['S3','额度限制标的'],'E')
        self.assertEqual(r.loc['C1','最大可做份数'],857142)
        self.assertEqual(r.loc['C1','额度限制标的'],'CCX指数总上限')
        self.assertEqual(r.loc['C2','最大可做份数'],0)
        c=checks.set_index('指数代码')
        self.assertEqual(c.loc['M1','MSCI上限CNY'],1500000000)
        self.assertEqual(c.loc['M1','MSCI剩余额度CNY'],1399999999)
        self.assertEqual(c.loc['M2','MSCI剩余额度CNY'],0)
        self.assertEqual(c.loc['S1','指数上限CNY'],3000000000)
        self.assertEqual(c.loc['S1','指数剩余额度CNY'],499999999)
        self.assertEqual(c.loc['S2','指数剩余额度CNY'],0)
        self.assertEqual(c.loc['C1','指数上限CNY'],3000000000)
        self.assertEqual(c.loc['C1','指数剩余额度CNY'],599999999)
        self.assertEqual(c.loc['C2','指数剩余额度CNY'],0)
        self.assertEqual(r.loc['M1','额度限制标的'],'MSCI指数总上限')

    def test_smaller_gams_capacity_remains_binding_and_missing_blocks(self):
        data=self.components();data.loc[0,'理论可用']=7000
        out,_=calculate_quota(data,7,msci_indices=['M1'],occupied_cny={'M1':0})
        self.assertEqual(out.iloc[0]['最大可做份数'],10)
        self.assertEqual(out.iloc[0]['额度限制标的'],'A')
        data.loc[0,'理论可用']=float('nan')
        out,_=calculate_quota(data,7,'block',msci_indices=['M1'],occupied_cny={'M1':0})
        self.assertTrue(pd.isna(out.iloc[0]['最大可做份数']))
        with self.assertRaisesRegex(ValueError,'库存|占用'):
            calculate_quota(data,7,msci_indices=['M1'])

    def test_quota_overview_keeps_missing_separate_from_confirmed_zero(self):
        from tail_index.quota import quota_overview
        data=self.components()
        data['理论可用']=[None,0,100]
        data['清单日期']='20261201'
        data['报价币种']='USD'
        for policy in ('zero','block'):
            table,checks=calculate_quota(data,7,policy)
            overview=quota_overview(table,checks,data).set_index('指数代码')
            self.assertEqual(overview.loc['M2','状态'],'额度为零')
            self.assertEqual(overview.loc['S1','状态'],'不足一份')
            self.assertIn('A',overview.loc['M1','限制因素'])
            self.assertEqual(overview.loc['M1','状态'],'缺失按零' if policy=='zero' else '待核对')
            self.assertEqual(pd.isna(overview.loc['M1','可新增份数']),policy=='block')

    def test_currency_check_and_exact_integer_boundary_through_api(self):
        basket=pd.DataFrame({'证券代码':['AAA UW Equity'],'清单股数':[0.1],
                             '调整后开盘参考价':[0.5],'报价币种':['USD']})
        basket.attrs.update({'清单日期':'20261201','指数名称':'M1','校验口径':{'供应商':'msci'}})
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'GAMS.xlsx'
            pd.DataFrame([{'证券代码':'AAA','市场名称':'纳斯达克','理论可用':35}]).to_excel(source,index=False)
            with patch('tail_index.api.baskets',return_value=({'M1':basket},pd.DataFrame())), \
                 patch('tail_index.quota.load_quota_inventory',return_value=(pd.DataFrame(),pd.DataFrame())), \
                 patch('tail_index.fx.latest_usd_cny',return_value={'rate':7}):
                result=api.quota(root,'20261201',gams_file=source,output_dir=tmp)
            self.assertEqual(result.tables['额度汇总'].iloc[0]['最大可做份数'],100)
            self.assertEqual(next(iter(result.tables)),'额度总览')
            row=result.tables['额度总览'].iloc[0]
            self.assertEqual(row['状态'],'可新增')
            self.assertEqual(row['可新增金额（CNY）'],35)
            trades=pd.DataFrame([{'指数代码':'M1','币种':'HKD'}])
            with patch('tail_index.api.baskets',return_value=({'M1':basket},pd.DataFrame())), \
                 patch('tail_index.quota.load_quota_inventory',return_value=(trades,pd.DataFrame())), \
                 patch('tail_index.api.hk_rates',side_effect=AssertionError('币种校验应先于行情请求')):
                with self.assertRaisesRegex(ValueError,'M1.*币种'):
                    api.quota(root,'20261201',gams_file=source,output_dir=tmp)

    def test_remaining_cost_releases_fifo_principal_not_sale_proceeds_and_no_customer_offset(self):
        from tail_index.quota import remaining_index_costs
        trades=pd.DataFrame([
            ['甲','M1','买入',10,1000],['甲','M1','买入',10,3000],
            ['甲','M1','卖出',5,5000],['乙','M1','买入',2,400],
            ['丙','M1','卖出',1,100],['甲','M2','买入',2,40],['甲','M2','卖出',2,60]],
            columns=['客户名称','指数代码','买卖方向','交易份数','交易金额'])
        result=remaining_index_costs(trades,7)
        self.assertEqual(result.set_index(['客户名称','指数代码']).loc[('甲','M1'),'剩余成本USD'],3500)
        self.assertEqual(result.groupby('指数代码')['已占用成本CNY'].sum().to_dict(),
                         {'M1':Decimal(28000),'M2':Decimal(0)})

    def test_real_closed_msci_positions_release_all_cap(self):
        from tail_index.quota import remaining_index_costs
        data=api.reports(ROOT,'20261029')
        result=remaining_index_costs(data.index_trades,7)
        self.assertTrue(result['已占用成本CNY'].eq(0).all())

    def test_partial_overnight_for_same_side_unlabeled_fills_blocks_quota(self):
        from 测试.test_raw_inventory import RawInventoryTests
        from tail_index.quota import load_quota_inventory
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            RawInventoryTests().fixtures(root,amounts=(100,1200),swaps=(('甲',100),))
            trades, sources = load_quota_inventory(root,'20261102',['NU123'],report_dir=root)
            self.assertEqual(trades['交易金额'].sum(),100)
            issues = sources.dropna(subset=['额度核对提示']).set_index('指数代码')['额度核对提示'].to_dict()
            self.assertIn('1,300.00',issues['NU123'])
            data = self.components().replace({'M1':'NU123'})
            table, checks = calculate_quota(data,7,inventory_issues=issues)
            totals = table.set_index('指数代码')
            self.assertTrue(pd.isna(totals.loc['NU123','最大可做金额（CNY）']))
            self.assertGreater(totals.loc['M2','最大可做份数'],0)
            self.assertEqual(checks.set_index('指数代码').loc['NU123','状态'],'待核对：现货与正式回报金额')

    def test_latest_overnight_is_used_without_paired_stock_report(self):
        with tempfile.TemporaryDirectory() as tmp,\
             patch('tail_index.fx.latest_usd_cny',return_value={'rate':7,'provider':'test'}),\
             patch('tail_index.fx.quota_cny_rate',return_value={'rate':.005,'base':'KRW','quote':'CNY','provider':'test'}):
            result=api.quota(ROOT,'20261103',output_dir=tmp)
        r=result.tables['限制标的核对'].set_index('指数代码').loc['NU119053']
        self.assertEqual(r['已占用成本CNY'],float(Decimal('92678807.3848')*7))
        self.assertEqual(r['MSCI剩余额度CNY'],float(Decimal('1500000000')-Decimal('92678807.3848')*7))
        solactive = result.tables['额度汇总'].set_index('指数代码').loc['SOLTEI6N']
        expected_cost = Decimal('2301.52') * 26435 * 7
        self.assertEqual(solactive['已占用成本CNY'],float(expected_cost))
        self.assertEqual(solactive['指数上限CNY'],3000000000)
        self.assertEqual(solactive['指数剩余额度CNY'],float(Decimal('3000000000')-expected_cost))

    def test_index_inventory_reads_overnight_only_and_preserves_final_units(self):
        from tail_index.quota import load_quota_inventory
        trades,sources=load_quota_inventory(ROOT,'20261103',['NU119053','MXUS0SO','MXUS0ST','SOLTEI6N'])
        newest=trades.loc[trades['日期'].eq(pd.Timestamp('2026-11-02'))]
        self.assertEqual(newest['交易份数'].tolist(),[Decimal(92248)])
        self.assertIn('SHA256',sources)
        self.assertTrue(sources['源文件'].str.contains('跨境收益互换成交回报20261102').any())

    def test_different_overnight_versions_are_not_added_together(self):
        from tail_index.reports import load_index_reports
        from openpyxl import Workbook
        with tempfile.TemporaryDirectory() as tmp:
            for prefix,amount in [('',100),('副本',101)]:
                b=Workbook();b.active.title='隔夜成交回报'
                b.active.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
                b.active.append(['M1','指数','买入',1,amount,amount,'甲'])
                b.save(Path(tmp)/(prefix+'跨境收益互换成交回报20261102_隔夜.xlsx'));b.close()
            with self.assertRaisesRegex(ValueError,'不同版本'):
                load_index_reports(tmp,'20261103',['M1'])


if __name__=='__main__':unittest.main()

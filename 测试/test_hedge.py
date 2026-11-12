from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
from tail_index import api
from tail_index.hedge import position_checks

ROOT=Path(__file__).resolve().parents[1]


class HedgeTests(unittest.TestCase):
    def test_net_short_and_overlapping_fills_are_kept_and_flagged_in_inverse(self):
        from tail_index.fills import infer_report_groups
        stocks=pd.DataFrame([
            ['N','N_1','买入','A',D(3),D(30),2,'2026-11-11T22:30','2026-11-12T05:00'],
            ['N','N_1','买入','B',D(20),D(400),3,'2026-11-11T22:30','2026-11-12T05:00'],
            ['N','N_1','卖出','A',D(5),D(60),4,'2026-11-11T23:30','2026-11-11T23:40']],
            columns=['指数代码','备注','买卖方向','证券代码','交易数量','交易金额','源行',
                     '首次成交时间_北京时间','末次成交时间_北京时间'])
        basket=pd.DataFrame({'证券代码':['A UW Equity','B UW Equity'],'清单股数':[1,1]})
        result=infer_report_groups(stocks,{'N':basket})
        row=result['逐笔反算'].iloc[0]
        self.assertEqual(row['实际成交金额_USD'],370)
        self.assertEqual(row['成交点位_USD'],35)
        self.assertEqual(row['成交份数'],11)
        self.assertTrue(row['对冲需核查'])
        self.assertEqual(result['成分反算'].iloc[0]['成交数量'],-2)
        self.assertIn('时间区间重叠',result['对冲检查'].iloc[0]['提示'])
        self.assertEqual(stocks.iloc[0]['交易数量'],3)

    def test_zero_net_quantity_leaves_inverse_blank_without_dropping_cash(self):
        from tail_index.fills import infer_report_groups
        stocks=pd.DataFrame([['N','N_1','买入','A',D(2),D(20),2],
                             ['N','N_1','卖出','A',D(2),D(25),3],
                             ['N','N_1','买入','B',D(10),D(200),4]],
                            columns=['指数代码','备注','买卖方向','证券代码','交易数量','交易金额','源行'])
        basket=pd.DataFrame({'证券代码':['A UW Equity','B UW Equity'],'清单股数':[1,1]})
        result=infer_report_groups(stocks,{'N':basket})
        row=result['逐笔反算'].iloc[0]
        self.assertIsNone(row['成交点位_USD'])
        self.assertIsNone(row['成交份数'])
        self.assertEqual(row['实际成交金额_USD'],195)

    def test_theoretical_adjustments_cover_long_short_closed_and_missing_legs(self):
        index=pd.DataFrame([['甲','N',10],['乙','N',-2],['甲','P',0]],columns=['客户名称','指数代码','指数份数'])
        stocks=pd.DataFrame([['甲','N','A',-3],['乙','N','A',1],['甲','P','B',-4]],
                            columns=['客户名称','指数代码','证券代码','证券数量'])
        components=pd.DataFrame([['N','A',D('1.25')],['N','C',2]],columns=['指数代码','证券代码','每份指数股数'])
        result=position_checks(index,stocks,components).set_index(['客户名称','指数代码','证券代码'])
        self.assertEqual(result.loc[('甲','N','A'),'理论股数'],D('12.50'))
        self.assertEqual(result.loc[('甲','N','A'),'建议方向'],'买入')
        self.assertEqual(result.loc[('甲','N','A'),'建议调整股数'],16)
        self.assertEqual(result.loc[('乙','N','A'),'建议方向'],'卖出')
        self.assertEqual(result.loc[('乙','N','A'),'建议调整股数'],4)
        self.assertEqual(result.loc[('甲','P','B'),'建议调整股数'],4)
        self.assertEqual(result.loc[('甲','N','C'),'建议调整股数'],20)

    def test_exited_component_is_zero_target_but_unavailable_index_is_unknown(self):
        index=pd.DataFrame([['甲','N',10],['甲','P',10]],columns=['客户名称','指数代码','指数份数'])
        stocks=pd.DataFrame([['甲','N','OLD',5],['甲','P','OLD',-5]],columns=['客户名称','指数代码','证券代码','证券数量'])
        components=pd.DataFrame([['N','NEW',2]],columns=['指数代码','证券代码','每份指数股数'])
        result=position_checks(index,stocks,components).set_index(['指数代码','证券代码'])
        self.assertEqual(result.loc[('N','OLD'),'理论股数'],0)
        self.assertEqual(result.loc[('N','OLD'),'建议方向'],'卖出')
        self.assertEqual(result.loc[('N','OLD'),'建议调整股数'],5)
        self.assertTrue(pd.isna(result.loc[('P','OLD'),'理论股数']))

    def test_tracking_has_the_same_theoretical_adjustments_and_fifo_principal(self):
        from tail_index.tracking import value_and_track
        reports=api.reports(ROOT,'20261111')
        loaded,_=api.baskets(ROOT,'20261111',['NU119053','NU148548'])
        components=pd.DataFrame([{'指数代码':code,'证券代码':r['证券代码'].split()[0],
                                  '每份指数股数':r['清单股数']} for code,basket in loaded.items() for _,r in basket.iterrows()])
        # Unit marks only exercise pure tracking arithmetic; never written as market prices.
        stocks=reports.stock_trades['证券代码'].unique()
        sq=pd.DataFrame({'证券代码':stocks,'证券名称':stocks,'当前价格':1.})
        iq=pd.DataFrame({'指数代码':['NU119053','NU148548'],'参考点位':[1.,1.]})
        result=value_and_track(reports,components,iq,sq,'20261111')
        row=result['对冲持仓检查'].set_index(['客户名称','指数代码','证券代码']).loc[('景林','NU119053','EBAY')]
        self.assertEqual(row['实际股数'],-1259)
        self.assertEqual(row['建议调整股数'],row['理论取整股数']+1259)
        clients=result['客户指数跟踪'].set_index(['客户名称','指数代码'])
        self.assertEqual(clients.loc[('盘京-盛信+同魁','SOLOGT6T'),'剩余名义本金USD'],0)
        self.assertEqual(clients.loc[('景林','NU119053'),'剩余名义本金USD'],D('21450419.610000003'))

    def test_missing_or_broken_optional_cache_does_not_block_inventory(self):
        from tail_index.hedge import inventory_checks
        for broken in (False,True):
            with self.subTest(broken=broken),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                if broken:
                    folder=root/'缓存/网站';folder.mkdir(parents=True)
                    (folder/'20261111.zip').write_bytes(b'not a zip')
                tables={'客户指数持仓':pd.DataFrame([['甲','N',10]],columns=['客户名称','指数代码','指数份数']),
                        '客户指数股票持仓':pd.DataFrame([['甲','N','A',-2]],columns=['客户名称','指数代码','证券代码','证券数量'])}
                with patch('tail_index.website.login_website',side_effect=AssertionError('不能联网')):
                    inventory_checks(root,'20261111',tables)
                self.assertEqual(tables['对冲持仓检查'].iloc[0]['建议方向'],'待取得清单')
                self.assertTrue(pd.isna(tables['对冲持仓检查'].iloc[0]['建议调整股数']))
                self.assertIn('未采用',tables['理论清单依据'].iloc[0]['读取状态'])

    def test_real_inventory_shows_theory_and_preserves_net_short_without_network(self):
        with tempfile.TemporaryDirectory() as tmp,patch('tail_index.website.login_website',side_effect=AssertionError('库存不能联网')):
            result=api.inventory(ROOT,'20261111',output_dir=tmp)
        stocks=result.tables['客户指数股票持仓'].set_index(['客户名称','指数代码','证券代码'])
        self.assertEqual(stocks.loc[('景林','NU119053','EBAY'),'证券数量'],-1259)
        checks=result.tables['对冲持仓检查'].set_index(['客户名称','指数代码','证券代码'])
        ebay=checks.loc[('景林','NU119053','EBAY')]
        self.assertGreater(ebay['理论股数'],0)
        self.assertEqual(ebay['建议方向'],'买入')
        self.assertEqual(ebay['建议调整股数'],ebay['理论取整股数']+1259)
        # show displays warnings before normal previews and includes the entire check table.
        from tail_index.notebooks import show
        with patch('IPython.display.display') as display:
            show(result,ROOT)
        messages=[str(call.args[0].data) for call in display.call_args_list if hasattr(call.args[0],'data') and isinstance(call.args[0].data,str)]
        self.assertTrue(any('请核查是否对冲有误' in message for message in messages))


if __name__=='__main__':unittest.main()

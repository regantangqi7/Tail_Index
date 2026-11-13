from pathlib import Path
from decimal import Decimal as D
import unittest
import pandas as pd
from tail_index import api
from tail_index.holdings import build_holdings

ROOT=Path(__file__).resolve().parents[1]


class AdjustmentPnlTests(unittest.TestCase):
    def test_adjustment_only_day_needs_no_index_overnight(self):
        import tempfile
        from openpyxl import Workbook
        from 测试.test_raw_inventory import RawInventoryTests
        from tail_index.reports import load_reports
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);RawInventoryTests().fixtures(p)
            b=Workbook();s=b.active
            s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
            s.append(['20261103','H1','报单委托','AAA','纳斯达克','买入',2,2,20,'定制化指数对冲调整','USD'])
            b.save(p/'境外现货委托明细20261103.xlsx');b.close()
            r=load_reports(p,'20261103')
            self.assertEqual(len(r.index_trades),1)
            self.assertEqual(r.adjustment_trades['交易数量'].tolist(),[2])

    def test_actual_adjustments_registered_once_without_index_or_client_allocation(self):
        r=api.reports(ROOT,'20261112')
        a=r.adjustment_trades
        self.assertEqual(len(a.loc[a['调整类型'].eq('对冲调整')]),9)
        self.assertEqual(len(a.loc[a['调整类型'].eq('组合迁移')]),27)
        self.assertNotIn('客户名称',a)
        self.assertEqual(len(r.index_trades.loc[r.index_trades['日期'].eq('2026-11-12')]),1)
        h=build_holdings(r)
        base=r.stock_trades.assign(q=r.stock_trades['交易数量']*r.stock_trades['买卖方向'].map({'买入':1,'卖出':-1})).groupby('证券代码')['q'].sum()
        actual=h['汇总股票持仓'].set_index('证券代码')['证券数量']
        self.assertEqual(actual['EBAY']-base['EBAY'],4254)
        self.assertEqual(actual['AMZN']-base['AMZN'],-1892)

    def test_pnl_overlay_conserves_cash_and_does_not_double_count_migration(self):
        from tail_index.hedge_adjustments import adjustment_pnl
        r=api.reports(ROOT,'20261112');marks=dict.fromkeys(r.adjustment_trades['证券代码'],100)
        detail=adjustment_pnl(r.adjustment_trades,marks)
        migration=detail.loc[detail['调整类型'].eq('组合迁移')]
        self.assertTrue(migration['净股数'].eq(0).all())
        self.assertTrue(migration['累计盈亏USD'].eq(0).all())
        qty=cash=D(0)
        for _,x in r.adjustment_trades.iterrows():
            sign=1 if x['买卖方向']=='买入' else -1
            qty+=sign*x['交易数量'];cash-=sign*x['交易金额']
        self.assertEqual(detail['累计盈亏USD'].sum(),cash+qty*100)

    def test_unpaired_migration_is_rejected_and_cost_spread_is_preserved(self):
        from tail_index.hedge_adjustments import validate_migrations,adjustment_pnl
        f=pd.DataFrame([['2026-11-12','组合迁移','A','卖出',D(2),D(22)],
                        ['2026-11-12','组合迁移','A','买入',D(2),D(20)]],
                       columns=['日期','调整类型','证券代码','买卖方向','交易数量','交易金额'])
        validate_migrations(f)
        self.assertEqual(adjustment_pnl(f,{}).iloc[0]['累计盈亏USD'],2)
        with self.assertRaisesRegex(ValueError,'迁移.*股数'):
            validate_migrations(f.iloc[:1])

    def test_tracking_grand_total_matches_all_real_cash_flows(self):
        from tail_index.tracking import value_and_track
        r=api.reports(ROOT,'20261112');h=build_holdings(r)
        codes=list(h['客户指数持仓'].loc[lambda x:x['指数份数'].ne(0),'指数代码'].unique())
        loaded,_=api.baskets(ROOT,'20261112',codes)
        components=pd.DataFrame([{'指数代码':code,'证券代码':x['证券代码'].split()[0],
                                  '每份指数股数':x['清单股数']} for code,b in loaded.items() for _,x in b.iterrows()])
        components=pd.concat([components,pd.DataFrame([{'指数代码':codes[0],'证券代码':'NEW','每份指数股数':1}])],ignore_index=True)
        symbols=list(h['汇总股票持仓']['证券代码'])+['NEW']
        # Pure arithmetic unit marks; no fake prices or valued report written to outputs.
        sq=pd.DataFrame({'证券代码':symbols,'证券名称':symbols,'当前价格':100})
        iq=pd.DataFrame({'指数代码':codes,'参考点位':100})
        result=value_and_track(r,components,iq,sq,'20261112')
        expected=D(0)
        for frame,quantity,sign in [(r.stock_trades,'交易数量',1),(r.adjustment_trades,'交易数量',1),(r.index_trades,'交易份数',-1)]:
            for _,x in frame.iterrows():
                side=1 if x['买卖方向']=='买入' else -1
                expected+=sign*side*(x[quantity]*100-x['交易金额'])
        self.assertEqual(result['业务损益总览'].iloc[0]['调整后业务累计盈亏USD'],expected)
        self.assertEqual(result['调整后逐股持仓'].set_index('证券代码').loc['AAPL','证券数量'],0)
        self.assertEqual(len(result['独立调整成交']),36)
        missing=result['调整后逐股持仓'].set_index('证券代码').loc['NEW']
        self.assertEqual(missing['证券数量'],0)
        self.assertGreater(missing['理论证券数量'],0)
        current=result['对冲持仓检查'].set_index('证券代码')
        self.assertIn('NEW',current.index)
        self.assertGreater(current.loc['NEW','建议调整股数'],0)
        self.assertNotIn('建议调整股数',result['客户归属核查'])

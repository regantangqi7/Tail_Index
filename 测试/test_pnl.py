from decimal import Decimal as D
from pathlib import Path
import tempfile,unittest
import pandas as pd

class PnlTests(unittest.TestCase):
    def test_partial_close_and_reopen_use_moving_average(self):
        from tail_index.holdings import moving_average_pnl
        f=pd.DataFrame([['A','买入',10,100],['A','买入',10,200],['A','卖出',5,125]],
                       columns=['代码','买卖方向','数量','交易金额'])
        r=moving_average_pnl(f,['代码'],'数量',{'A':30}).iloc[0]
        self.assertEqual(r['已实现盈亏USD'],50)
        self.assertEqual(r['剩余成本USD'],225)
        self.assertEqual(r['未实现盈亏USD'],225)

    def test_short_close_and_reverse(self):
        from tail_index.holdings import moving_average_pnl
        f=pd.DataFrame([['A','卖出',10,200],['A','买入',15,150]],columns=['代码','买卖方向','数量','交易金额'])
        r=moving_average_pnl(f,['代码'],'数量',{'A':12}).iloc[0]
        self.assertEqual(r['已实现盈亏USD'],100)
        self.assertEqual(r['未实现盈亏USD'],10)

    def test_full_close_then_reopen_retains_history(self):
        from tail_index.holdings import moving_average_pnl
        f=pd.DataFrame([['A','买入',10,100],['A','买入',10,200],['A','卖出',5,125],
                        ['A','卖出',15,450],['A','买入',2,60]],
                        columns=['代码','买卖方向','数量','交易金额'])
        r=moving_average_pnl(f,['代码'],'数量',{'A':32}).iloc[0]
        self.assertEqual(r['已实现盈亏USD'],275)
        self.assertEqual(r['未实现盈亏USD'],4)
        self.assertEqual(r['累计盈亏USD'],279)

    def test_real_closed_indices_keep_realized_business_pnl_without_quotes(self):
        from tail_index import api
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as t:
            result=api.tracking(root,'20261029',output_dir=t)
        table=result.tables['汇总指数跟踪'].set_index('指数代码')
        self.assertAlmostEqual(float(table.loc['NU119053','业务已实现盈亏USD']),429.6999,places=4)
        self.assertTrue(table['业务未实现盈亏USD'].eq(0).all())
        self.assertAlmostEqual(float(table['业务累计盈亏USD'].sum()),638.9461,places=3)

    def test_real_consolidated_swap_preserves_stock_notes(self):
        from tail_index import api
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as t:
            r=api.inventory(root,'20261030',output_dir=t)
        trades=r.tables['指数成交'];sol=trades.loc[trades['指数代码'].eq('SOLTEI6N')]
        self.assertEqual(len(sol),1)
        self.assertEqual(sol.iloc[0]['交易份数'],44150)
        self.assertEqual(sol.iloc[0]['指数点位'],D('2301.52'))
        stocks=r.tables['股票成交'].loc[lambda x:x['指数代码'].eq('SOLTEI6N')]
        self.assertEqual(set(stocks['备注']),{'SOLTEI6N_1','SOLTEI6N_2'})

    def test_november_basket_uses_adjusted_shares_and_reconciles_usd_level(self):
        from tail_index.index_reference import load_index_basket
        root=Path(__file__).resolve().parents[1]
        basket,_,_=load_index_basket('NU116739','20261102',root/'缓存/网站')
        self.assertEqual(set(basket['报价币种']),{'KRW'})
        self.assertGreater(float((basket['清单股数']*basket['调整后开盘参考价']).sum()),1000000)
        self.assertNotIn('调整后开盘参考价_USD',basket)

if __name__=='__main__':unittest.main()

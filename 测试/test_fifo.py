from decimal import Decimal as D
import unittest
import pandas as pd
from tail_index import holdings


class FifoTests(unittest.TestCase):
    def trades(self, rows):
        data = pd.DataFrame(rows, columns=['客户名称','指数代码','买卖方向','交易份数','交易金额'])
        data['日期'] = pd.Timestamp('2026-11-11')
        data['源行'] = range(2,len(data)+2)
        data['指数流水编号'] = ['T'+str(i) for i in data.index]
        return data

    def test_fifo_partial_close_cross_zero_and_customer_isolation(self):
        data = self.trades([
            ['甲','N','买入',10,1000],['甲','N','买入',10,3000],
            ['甲','N','卖出',15,6000],['乙','N','卖出',5,500],
            ['甲','P','买入',2,40],['甲','P','卖出',3,90],
        ])
        summary,lots,closed = holdings.fifo_index_principal(data)
        r = summary.set_index(['客户名称','指数代码'])
        self.assertEqual(r.loc[('甲','N'),'剩余名义本金USD'],1500)
        self.assertEqual(r.loc[('乙','N'),'剩余名义本金USD'],500)
        self.assertEqual(r.loc[('甲','P'),'FIFO剩余成本USD'],-30)
        self.assertEqual(closed.loc[closed['指数代码'].eq('N'),'核销份数'].sum(),15)
        self.assertEqual(lots.loc[lots['客户名称'].eq('甲') & lots['指数代码'].eq('N'),'剩余份数'].tolist(),[D(0),D(5)])

    def test_short_cover_reopen_and_explicit_close_cannot_open_position(self):
        data = self.trades([['甲','N','卖出',445,D('1614041.344')],
                            ['甲','N','买入',445,D('1577458.25')],['甲','N','买入',2,100]])
        data['原交易方向'] = ['卖出开仓','买入平仓','买入开仓']
        summary,lots,closed = holdings.fifo_index_principal(data)
        self.assertEqual(summary.iloc[0]['剩余名义本金USD'],100)
        self.assertEqual(closed.iloc[0]['核销原始本金USD'],D('1614041.344'))
        self.assertEqual(lots.iloc[0]['剩余份数'],0)
        data.loc[1,'交易份数']=446
        with self.assertRaisesRegex(ValueError,'平仓.*不足|不足.*平仓'):
            holdings.fifo_index_principal(data)

    def test_fifo_quota_uses_remaining_lots_and_absolute_customer_costs(self):
        from tail_index.quota import remaining_index_costs
        data = self.trades([['甲','N','买入',10,1000],['甲','N','买入',10,3000],
                            ['甲','N','卖出',5,5000],['乙','N','卖出',1,100]])
        out = remaining_index_costs(data,7)
        self.assertEqual(out.set_index('客户名称').loc['甲','剩余成本USD'],3500)
        self.assertEqual(out['已占用成本CNY'].sum(),D(25200))


if __name__ == '__main__': unittest.main()

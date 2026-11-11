from pathlib import Path
from decimal import Decimal
import tempfile
import unittest
import pandas as pd
from tail_index import api

ROOT=Path(__file__).resolve().parents[1]


class DailyInverseTests(unittest.TestCase):
    def test_same_batch_hedge_correction_uses_net_quantity_and_cash(self):
        from tail_index.fills import infer_report_groups
        basket = pd.DataFrame({'证券代码':['A UW Equity'],'清单股数':[1]})
        stocks = pd.DataFrame([
            ['I','I_1','买入','A',Decimal(12),Decimal(120),2],
            ['I','I_1','卖出','A',Decimal(2),Decimal(22),3]],
            columns=['指数代码','备注','买卖方向','证券代码','交易数量','交易金额','源行'])
        result = infer_report_groups(stocks,{'I':basket})
        self.assertEqual(len(result['逐笔反算']),1)
        row = result['指数汇总'].iloc[0]
        self.assertEqual(row['成交点位_USD'],Decimal('9.8'))
        self.assertEqual(row['实际成交金额_USD'],98)
        self.assertEqual(row['成交份数'],10)
        self.assertTrue(row['对冲回补已净额处理'])
        self.assertEqual(row['原始买入金额_USD'],120)
        self.assertEqual(row['原始卖出金额_USD'],22)
        self.assertEqual(stocks['买卖方向'].tolist(),['买入','卖出'])
        stocks.loc[1,'备注']='I_2'
        separate=infer_report_groups(stocks,{'I':basket})
        self.assertEqual(len(separate['指数汇总']),2)

    def test_unrelated_stale_index_does_not_block_report_but_traded_stale_index_does(self):
        from openpyxl import Workbook, load_workbook
        from unittest.mock import patch
        from 测试.test_website import Session, source
        from tail_index.website import update_website

        session = Session()
        for code, date in [('NU123','20261031'), ('NU778298','20261023')]:
            item, _ = source('MSCI/AugmentedData/csv/指数计算清单', f'{code}_指数计算清单_{date}.csv')
            raw = '证券代码,证券简称,清单股数,调整后开盘参考价\nAAA UW Equity,股票,1,10\n'.encode('utf-8')
            item.update(date=date, size=len(raw))
            session.directory['files'].append(item)
            session.files[item['path']] = raw
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            update_website('20261031',root/'缓存/网站',session=session)
            path = root/'境外现货委托明细20261031.xlsx'
            book = Workbook()
            book.active.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向',
                                '委托数量','成交数量','成交金额','备注','币种'])
            book.active.append(['20261031','1','报单委托','AAA','纳斯达克','买入',2,2,20,'NU123_1','USD'])
            book.save(path)
            book.close()
            with patch('tail_index.website.login_website',side_effect=AssertionError('应读取本地缓存')):
                result = api.daily_inverse(root,str(path))
            self.assertEqual(result.tables['指数汇总']['指数代码'].tolist(),['NU123'])
            self.assertEqual(result.tables['指数汇总']['成交份数'].tolist(),[2])
            book = load_workbook(path)
            book.active['J2'] = 'NU778298_1'
            book.save(path)
            book.close()
            with self.assertRaisesRegex(ValueError,'NU778298.*过期'):
                api.daily_inverse(root,str(path))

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

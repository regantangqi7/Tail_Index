from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openpyxl import Workbook

from tail_index.reports import load_reports
from tail_index.quota import load_quota_inventory


class MultiStockReportTests(TestCase):
    day = '20261207'

    def stock(self, folder, suffix, records):
        path = folder/f'境外现货委托明细{self.day}{suffix}.xlsx'
        book = Workbook()
        book.active.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向',
                            '委托数量','成交数量','成交金额','备注','币种'])
        for order, symbol, market, amount, remark, currency in records:
            book.active.append([self.day, order, '报单委托', symbol, market, '买入', 10, 10,
                                amount, remark, currency])
        book.save(path)
        return path.name

    def swap(self, folder):
        book = Workbook()
        book.active.title = '隔夜成交回报'
        book.active.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手','币种'])
        book.active.append(['CCX100','CCX100','买入开仓',10,30,300,'甲','USD'])
        book.active.append(['CCX200','CCX200','买入开仓',10,100,1000,'乙','HKD'])
        book.save(folder/f'跨境收益互换成交回报{self.day}_隔夜.xlsx')

    def test_combine_split_exports_and_ignore_duplicate_order(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.swap(folder)
            overlap = ['1','AAA','纳斯达克',100,'CCX100_1_甲','USD']
            first = self.stock(folder,'',[overlap])
            second = self.stock(folder,'_230000',[['2','BBB','纽交所',200,'CCX100_1_甲','USD'], overlap])
            third = self.stock(folder,'_160000',[['3','700','港交所',1000,'CCX200_1_乙','HKD']])
            data = load_reports(folder,self.day)
            self.assertEqual(set(data.stock_trades['源文件']), {first, second, third})
            self.assertEqual(len(data.stock_trades), 3)
            self.assertTrue(data.stock_trades['股票流水编号'].is_unique)
            self.assertEqual(data.stock_trades.groupby('币种')['交易金额'].sum().to_dict(),
                             {'USD':300,'HKD':1000})
            self.assertEqual(data.raw_checks['读取状态'].str.contains('重复委托').sum(),1)
            trades, _ = load_quota_inventory(folder,self.day,['CCX100','CCX200'],report_dir=folder)
            self.assertEqual(set(trades['指数代码']), {'CCX100','CCX200'})

    def test_conflicting_duplicate_order_names_both_sources(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            row = ['1','AAA','纳斯达克',100,'CCX100_1','USD']
            self.stock(folder,'',[row])
            row[3] = 90
            self.stock(folder,'_230000',[row])
            with self.assertRaisesRegex(ValueError,'委托序号.*成交金额'):
                load_reports(folder,self.day)

    def test_confirmed_amount_difference_is_bound_to_original_report_row(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.swap(folder)
            self.stock(folder,'',[
                ['1','AAA','纳斯达克',270,'CCX100_1_甲','USD'],
                ['2','700','港交所',1000,'CCX200_1_乙','HKD'],
            ])
            with self.assertRaisesRegex(ValueError,'方案0个'):
                load_reports(folder,self.day)
            name = f'跨境收益互换成交回报{self.day}_隔夜.xlsx'
            confirmation = {'指数代码':'CCX100','币种':'USD','方向':'买入','交易对手':'甲','份数':'10',
                            '互换金额':'300','股票金额':'270'}
            data = load_reports(folder,self.day,confirmations={(name,2):confirmation})
            check = data.checks.loc[data.checks['指数代码'].eq('CCX100')].iloc[0]
            self.assertEqual(check['股票金额_原币'],270)
            self.assertEqual(check['互换金额_原币'],300)
            self.assertIn('人工确认',check['匹配依据'])
            confirmation['股票金额'] = '269'
            with self.assertRaisesRegex(ValueError,'方案0个'):
                load_reports(folder,self.day,confirmations={(name,2):confirmation})

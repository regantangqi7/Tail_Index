"""成交双回报是库存的唯一交易来源。"""
from decimal import Decimal
import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook


def pair(folder,day='20261026',direction='买入',units=3.33333333333333,price=30,amount=100):
    stock = folder/f'定制指数成交回报_{day}.xlsx'
    swap = folder/f'跨境收益互换成交回报{day}_隔夜.xlsx'
    book = Workbook()
    book.active.append(['业务日期','证券代码','委托方向','成交数量','成交金额','备注','客户名称'])
    rows = [[day,'AAA',direction,2 if direction=='买入' else 1,80 if amount==100 else amount-20,'TEST','客户组合'],
            [day,'BBB',direction,1,20,'TEST','客户组合']]
    for row in rows:book.active.append(row)
    book.save(stock)
    book = Workbook()
    book.active.title = '隔夜成交回报'
    book.active.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手','盘前交易'])
    book.active.append(['TEST','测试指数',direction,units,price,amount,'客户简称','否'])
    book.active.append(['UNRELATED','其他交易','买入',1,1,1,'其他客户','否'])
    book.save(swap)
    return stock,swap


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('tail_index.reports'),'缺少独立双回报读取模块')
        from tail_index.reports import load_reports
        self.load = load_reports
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.stock,self.swap = pair(self.folder)
        self.aliases = {'客户简称':'客户组合'}

    def read(self,date='2026-10-26'):
        return self.load(self.folder,date,aliases=self.aliases)

    def change_swap(self, units, amount, price=30):
        from openpyxl import load_workbook
        book = load_workbook(self.swap)
        book.active['D2'],book.active['E2'],book.active['F2'] = units,price,amount
        book.save(self.swap)
        book.close()

    def test_integer_swap_preserves_both_amounts_and_explains_difference(self):
        self.change_swap(3,90)
        data = self.read()
        self.assertEqual(data.index_trades.iloc[0]['交易份数'],Decimal(3))
        self.assertEqual(data.index_trades.iloc[0]['交易金额'],Decimal(90))
        self.assertEqual(sum(data.stock_trades['交易金额']),Decimal(100))
        self.assertEqual(data.checks.iloc[0]['金额差额USD'],Decimal(10))
        self.assertIn('整数',data.checks.iloc[0]['匹配依据'])

    def test_floor_gap_can_exceed_half_unit_but_stays_below_one_unit(self):
        self.change_swap(3,78,price=26)
        data = self.read()
        self.assertEqual(data.index_trades.iloc[0]['交易份数'],3)
        self.assertEqual(data.checks.iloc[0]['金额差额USD'],22)

    def test_existing_nearest_integer_up_is_read_without_rerounding(self):
        self.change_swap(4,112,price=28)
        data = self.read()
        self.assertEqual(data.index_trades.iloc[0]['交易份数'],4)
        self.assertEqual(data.checks.iloc[0]['金额差额USD'],-12)

    def test_large_gaps_and_fractional_nonmatching_amounts_do_not_auto_pair(self):
        for units,price,amount in [(2,30,60),(5,30,150),(3.1,30,93)]:
            with self.subTest(units=units):
                self.change_swap(units,amount,price)
                with self.assertRaisesRegex(ValueError,'匹配'):self.read()

    def test_rounded_match_still_rejects_ambiguous_counterparts(self):
        self.change_swap(3,90)
        from openpyxl import load_workbook
        book = load_workbook(self.swap)
        book.active.append(['TEST','测试指数','买入',3,90/3,90,'客户简称','否'])
        book.save(self.swap);book.close()
        with self.assertRaisesRegex(ValueError,'匹配|重复'):self.read()

    def test_swap_own_quantity_point_amount_check_is_retained(self):
        self.change_swap(3,100)
        with self.assertRaisesRegex(ValueError,'数量.*点位.*金额'):self.read()

    def test_index_units_and_point_are_taken_directly_from_swap(self):
        data = self.read()
        row = data.index_trades.iloc[0]
        self.assertEqual(row['交易份数'],Decimal('3.33333333333333'))
        self.assertNotEqual(row['交易份数'],Decimal(100)/Decimal(30))
        self.assertEqual(row['指数点位'],Decimal(30))
        self.assertEqual(row['交易金额'],Decimal(100))
        self.assertEqual(data.stock_trades['交易数量'].tolist(),[Decimal(2),Decimal(1)])

    def test_new_pairs_accumulate_buys_and_sells_without_mutable_journal(self):
        pair(self.folder,'20261027','卖出',1.2,31,37.2)
        data = self.read('2026-10-27')
        from tail_index.holdings import build_holdings
        tables = build_holdings(data)
        self.assertAlmostEqual(float(tables['汇总指数持仓'].iloc[0]['指数份数']),3.33333333333333-1.2)
        stock = tables['汇总股票持仓'].set_index('证券代码')
        self.assertEqual(stock.loc['AAA','证券数量'],1)
        self.assertEqual(stock.loc['BBB','证券数量'],0)
        self.assertEqual(len(self.read().index_trades),1)

    def test_identical_report_copies_are_not_counted_twice(self):
        shutil.copy2(self.stock,self.stock.with_name('定制指数成交回报_20261026_副本.xlsx'))
        data = self.read()
        self.assertEqual((len(data.index_trades),len(data.stock_trades)),(1,2))

    def test_conflicting_same_day_reports_and_missing_pair_stop(self):
        self.swap.unlink()
        with self.assertRaisesRegex(ValueError,'互换|配套'):self.read()
        pair(self.folder)
        shutil.copy2(self.stock,self.stock.with_name('定制指数成交回报_20261026_另一版.xlsx'))
        from openpyxl import load_workbook
        book = load_workbook(self.stock)
        book.active['E2'] = 81
        book.save(self.stock)
        with self.assertRaisesRegex(ValueError,'版本|多份'):self.read()

    def test_unknown_client_and_ambiguous_swap_rows_do_not_guess(self):
        with self.assertRaisesRegex(ValueError,'客户|匹配'):self.load(self.folder,'20261026',aliases={})
        from openpyxl import load_workbook
        book = load_workbook(self.swap)
        book.active.append(['TEST','测试指数','买入',3.33333333333333,30,100,'客户简称','否'])
        book.save(self.swap)
        with self.assertRaisesRegex(ValueError,'匹配|重复'):self.read()

    def test_inventory_does_not_request_quotes_or_website(self):
        from tail_index.holdings import build_holdings
        with patch('urllib.request.urlopen',side_effect=AssertionError('库存不得联网')), \
             patch('tail_index.bloomberg_data.historical_prices',side_effect=AssertionError('库存不得取行情')):
            data = self.read()
            tables = build_holdings(data)
        self.assertEqual(len(tables['指数成交']),1)
        self.assertEqual(len(tables['股票成交']),2)
        self.assertNotIn('当前金额',tables['汇总指数持仓'])

    def test_real_supplied_reports_match_all_106_rows_and_six_swap_quantities(self):
        root = Path(__file__).resolve().parents[1]
        from openpyxl import load_workbook
        folder = root/'输入/成交回报'
        aliases = {'盘京-盛信':'盘京-盛信+同魁'}
        data = self.load(folder,'2026-10-26',aliases=aliases)
        source = load_workbook(folder/'跨境收益互换成交回报20261026_隔夜.xlsx',read_only=True,data_only=True)
        expected = [Decimal(str(row[3])) for row in list(source['隔夜成交回报'].values)[60:66]]
        self.assertEqual((len(data.index_trades),len(data.stock_trades)),(6,106))
        self.assertEqual(data.index_trades['交易份数'].tolist(),expected)
        self.assertEqual(sum(data.stock_trades['交易金额']),Decimal('32320255.1775'))


if __name__ == '__main__':unittest.main()

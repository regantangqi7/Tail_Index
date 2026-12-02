from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd
from openpyxl import Workbook, load_workbook

from tail_index.rebalance_orders import export_rebalance_orders


class RebalanceOrderTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        inputs = self.root / '输入'
        inputs.mkdir()
        # Use a self-contained copy of the nine-column order entry contract.
        from openpyxl.worksheet.datavalidation import DataValidation
        from tail_index.adjustments import HEADERS
        self.template = inputs / '境外委托导入模板.xlsx'
        book = Workbook()
        sheet = book.active
        sheet.title = '委托信息'
        sheet.append(HEADERS)
        rule = DataValidation(type='list', formula1='"纳斯达克,纽交所,港交所,粉单市场"')
        sheet.add_data_validation(rule)
        rule.add('B2')
        book.save(self.template)
        book.close()
        self.pos = self.root / 'positions.xlsx'
        self.fields = ['日期','组合编号','证券代码','交易市场','证券类别','当前数量']
        self.records = [
            ['20261201','600180','AAA','纽交所','股票',4],
            ['20261201','600180','OLD','粉单市场','股票',18],
            ['20261201','100100','NEW','纳斯达克','存托凭证',50]]
        self.save_positions()
        self.suggestions = pd.DataFrame([
            ['US','AAA','正式',-7,'纽交所'], ['US','NEW','正式',3,'纳斯达克'],
            ['US','OLD','正式',3,''], ['HK','00700','正式',100,'港交所'],
            ['US','TBC','预估',4,'纳斯达克'], ['US','NOINFO','正式',4,'纽交所']],
            columns=['市场','证券代码','状态','建议净调整股数','清单交易市场'])
        self.suggestions['来源'] = '盘中变更公告.csv'
        self.suggestions['可用时间'] = '2026-12-01T11:00-05:00'
        self.suggestions['SHA256'] = 'ab'*32
        self.suggestions['涉及指数'] = 'INDEX1'
        self.params = dict(position_file=self.pos, cutoff_at='2026-12-01T15:45-05:00', orders_checked=True)
        self.clock = patch('tail_index.rebalance_orders._now',
                           return_value=pd.Timestamp('2026-12-01T14:30-05:00')).start()
        self.addCleanup(patch.stopall)

    def save_positions(self):
        book = Workbook()
        sheet = book.active
        sheet.append(self.fields)
        for row in self.records: sheet.append(row)
        book.save(self.pos)
        book.close()

    def export(self, **kw):
        return export_rebalance_orders(self.root,'20261201',self.suggestions,**(self.params|kw))

    def test_checked_real_positions_cross_zero_and_preview_unsupported(self):
        self.assertIsNone(self.export()[0])
        self.suggestions = self.suggestions.iloc[:2].copy()
        path, audit = self.export()
        self.assertEqual(len(audit),2)
        with path.open('rb') as file:
            book = load_workbook(file,read_only=True)
            rows = list(book['委托信息'].values)[1:]
            book.close()
        self.assertEqual([(r[0],r[2],r[3],r[5],r[8]) for r in rows],
                         [('AAA','卖出','MOC',4,'否'),('AAA','卖出','MOC',3,'是'),('NEW','买入','MOC',3,'否')])
        with self.assertRaisesRegex(ValueError,'已.*导出'):
            self.export(output_dir=self.root/'另一目录')
        self.suggestions['建议净调整股数'] = 1
        with self.assertRaisesRegex(ValueError,'已.*导出'):
            self.export(portfolio='100100')
        self.suggestions['涉及指数'] = 'INDEX2'
        other, _ = self.export()
        self.assertNotEqual(path, other)

    def test_missing_acknowledgment_late_or_historical_do_not_export(self):
        self.assertIsNone(self.export(orders_checked=False)[0])
        self.clock.return_value = pd.Timestamp('2026-12-01T15:45-05:00')
        self.assertIsNone(self.export()[0])
        self.clock.return_value = pd.Timestamp('2026-12-02T10:45-05:00')
        self.assertIsNone(self.export()[0])
        self.assertFalse((self.root/'输出').exists())

    def test_estimated_qty_requires_explicit_opt_in_but_unconfirmed_stays_preview(self):
        self.suggestions.loc[self.suggestions['证券代码']=='AAA', '状态'] = '预估'
        self.suggestions.loc[self.suggestions['证券代码']=='NEW', '状态'] = '待确认'
        self.assertIsNone(self.export()[0])
        self.assertIsNone(self.export(allow_estimated=True)[0])
        self.suggestions = self.suggestions.iloc[[0]].copy()
        path, audit = self.export(allow_estimated=True)
        self.assertIn('预估股数',audit.loc[audit['证券代码']=='AAA','导出说明'].item())
        book = load_workbook(path, read_only=True)
        self.assertEqual(set(row[0] for row in list(book['委托信息'].values)[1:]), {'AAA'})
        book.close()

    def test_estimate_needs_a_version_available_at_the_real_current_time(self):
        self.suggestions = self.suggestions.iloc[[0]].copy()
        self.suggestions['状态'] = '预估'
        self.suggestions['可用时间'] = '2026-12-01T15:00-05:00'
        self.assertIsNone(self.export(allow_estimated=True)[0])
        self.suggestions['可用时间'] = '2026-12-01T11:00-05:00'
        self.suggestions['SHA256'] = ''
        self.assertIsNone(self.export(allow_estimated=True)[0])

    def test_position_and_venue_must_match(self):
        self.suggestions = self.suggestions.iloc[:2].copy()
        self.records[0][0] = '20261130'
        self.save_positions()
        with self.assertRaisesRegex(ValueError,'持仓日期'):
            self.export()
        self.records[0][0] = '20261201'
        self.records[0][3] = '纳斯达克'
        self.save_positions()
        self.assertIsNone(self.export()[0])

    def test_unrelated_hk_positions_can_have_a_different_trade_day(self):
        self.suggestions = self.suggestions.iloc[:2].copy()
        self.records.append(['20261202','600180','00700','港交所','股票',200])
        self.save_positions()
        self.assertIsNotNone(self.export()[0])

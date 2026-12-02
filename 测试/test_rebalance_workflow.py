"""从07的公开入口回放资料可见性，并核对实际写出的预览工作簿。"""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from tail_index.api import closing_rebalance


class RebalanceWorkflowTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.units = self.root / '冻结份数.csv'
        self.write_units('2024-04-01T15:10:00-04:00')
        self.review = self.root / '变更.csv'
        self.review.write_text(
            '指数代码,证券代码,调仓收盘日,调整前每份股数,调整后每份股数,状态\n'
            'INDEX1,AAA UW Equity,20240401,1.5,1.9,正式\n', encoding='utf-8-sig')
        self.args = dict(trade_date='20240401', cutoff_at='2024-04-01T15:45:00-04:00',
                         decision_at='2024-04-01T15:25:00-04:00', units_file=self.units.name,
                         review_file=self.review.name, received_at='2024-04-01T14:00:00-04:00')

    def write_units(self, stamp):
        self.units.write_text(f'指数代码,指数份数,冻结时间\nINDEX1,-25,{stamp}\n', encoding='utf-8-sig')

    def preview(self, **changes):
        return closing_rebalance(self.root, **(self.args | changes))

    def test_frozen_intraday_units_run_without_reports(self):
        result = self.preview()
        self.assertFalse((self.root/'输入/成交回报').exists())
        self.assertEqual(len(result.files), 1)
        summary = pd.read_excel(result.files[0], sheet_name='MOC调整汇总')
        self.assertEqual(summary[['证券代码','建议净调整股数']].values.tolist(), [['AAA',-10]])
        info = result.tables['收盘调仓'].iloc[0]
        self.assertEqual(info['份数文件SHA256'], sha256(self.units.read_bytes()).hexdigest())

    def test_replay_stays_preview_when_every_export_switch_is_enabled(self):
        with patch('tail_index.rebalance_orders.export_rebalance_orders') as exporter:
            result = self.preview(export_import=True, orders_checked=True, allow_estimated=True,
                                  position_file='无需读取.xlsx')
        exporter.assert_not_called()
        self.assertEqual(result.tables['收盘调仓'].iloc[0]['导入状态'],'历史回放，仅预览')
        self.assertEqual([p.name for p in result.files], ['收盘调仓_US_20240401.xlsx'])

    def test_future_units_never_enter_a_historical_decision(self):
        self.write_units('2024-04-01T15:26:00-04:00')
        with self.assertRaisesRegex(ValueError,'冻结时间'):
            self.preview()
        self.assertFalse((self.root/'输出').exists())

    def test_dividend_announcements_are_filtered_at_decision_not_at_ex_date(self):
        events=self.root/'公告.csv'
        events.write_text(
            '证券代码,除息日,支付日,每股股息,股息币种,来源,公告日\n'
            'BEFORE,20240403,20240412,0.1,USD,已发布,20240331\n'
            'SAME,20240403,20240412,0.2,USD,缺少日内时间,20240401\n'
            'AFTER,20240403,20240412,0.3,USD,后来才发布,20240402\n',
            encoding='utf-8-sig')
        result = self.preview(dividend_file=events)
        visible=result.tables['近期股息提醒']
        self.assertEqual(visible['证券代码'].tolist(), ['BEFORE'])

    def test_missing_material_displays_reason_without_executable_orders(self):
        result = self.preview(review_file='', received_at=None, export_import=True)
        self.assertTrue(result.tables['MOC调整汇总'].empty)
        self.assertIn('待变更文件', result.tables['变更预告']['状态'].tolist())
        self.assertIn('预览', result.tables['收盘调仓'].iloc[0]['导入状态'])
        self.assertEqual(len(result.files), 1)

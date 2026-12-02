from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import pandas as pd

from tail_index.dividends import dividend_accruals


class DividendTests(unittest.TestCase):
    def setUp(self):
        columns = ['证券代码', '日期', '买卖方向', '交易数量']
        self.reports = SimpleNamespace(
            stock_trades=pd.DataFrame([
                ['ECO', '20261120', '卖出', 10],
                ['ECO', '20261123', '卖出', 3],
                ['ECO', '20261124', '买入', 13],
                ['SKHY', '20261120', '买入', 7],
                ['00220', '20261120', '买入', 20],
            ], columns=columns),
            adjustment_trades=pd.DataFrame([
                ['ECO', '20261120', '卖出', 8, '对冲调整'],
                ['ECO', '20261120', '买入', 4, '组合迁移'],
                ['ECO', '20261120', '卖出', 4, '组合迁移'],
            ], columns=columns + ['调整类型']))
        self.events = pd.DataFrame([
            ['ECO', '2026-11-23', '7', 'USD', '2026-12-01', '美国除息公告'],
            ['SKHY', '2026-11-30', '2000', 'KRW', '', '每ADS已折算'],
            ['00220', '2026-11-30', '0.3', 'HKD', '', '公告'],
            ['OTHER', '2026-11-23', '1', 'USD', '', '公告'],
            ['SKHY', '2026-12-10', '', '', '', '待公告'],
        ], columns=['证券代码', '除息日', '每股股息', '股息币种', '支付日', '来源'])

    def test_entitlement_uses_local_opening_net_holdings_even_after_sale_or_payment(self):
        values = dividend_accruals(self.reports, '20261201', self.events,
                                   fx_to_usd={'KRW': '0.00075', 'HKD': '0.128'}).set_index('证券代码')
        self.assertEqual(set(values.index), {'ECO', 'SKHY', '00220'})
        self.assertEqual(values.at['ECO', '除息前净股数'], -18)
        self.assertEqual(values.at['ECO', '应计股息USD'], -126)
        self.assertIn('已到', values.at['ECO', '支付进度'])
        self.assertEqual(values.at['SKHY', '应计股息_原币'], 14000)
        self.assertEqual(values.at['SKHY', '应计股息USD'], Decimal('10.50'))
        self.assertEqual(values.at['00220', '应计股息USD'], Decimal('0.768'))
        self.assertTrue(dividend_accruals(self.reports, '20261120', self.events).empty)

    def test_missing_fx_preserves_native_amount_and_leaves_usd_blank(self):
        values = dividend_accruals(self.reports, '20261130', self.events).set_index('证券代码')
        self.assertEqual(values.at['SKHY', '应计股息_原币'], 14000)
        self.assertTrue(pd.isna(values.at['SKHY', '应计股息USD']))
        self.assertEqual(values.at['ECO', '应计股息USD'], -126)

    def test_rejects_duplicate_or_conflicting_event_even_after_normalization(self):
        event = self.events.iloc[[0]].copy()
        for rate in ('7', '1.2'):
            duplicate = event.assign(证券代码=' eco ', 除息日='20261123', 每股股息=rate)
            with self.subTest(rate=rate), self.assertRaisesRegex(ValueError, '重复|冲突'):
                dividend_accruals(self.reports, '20261201', pd.concat([event, duplicate]))

    def test_rejects_bad_source_amount_and_currency(self):
        for column, value in [('每股股息', 'NaN'), ('股息币种', ''),
                              ('来源', None), ('除息日', '20261131'), ('每股股息', '-1')]:
            with self.subTest(column=column), self.assertRaises(ValueError):
                dividend_accruals(self.reports, '20261201', self.events.iloc[[0]].assign(**{column:value}))
        with self.assertRaises(ValueError):
            dividend_accruals(self.reports, '20261201', self.events, fx_to_usd={'KRW': 'inf'})

    def test_reads_csv_preserving_hong_kong_code(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'actions.csv'
            self.events.to_csv(path, encoding='utf-8-sig', index=False)
            values = dividend_accruals(self.reports, '20261201', path).set_index('证券代码')
            self.assertEqual(values.at['00220', '除息前净股数'], 20)

from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from tail_index import dividend_reporting as reporting


class SourceMergeTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.local = self.root / '输入/股息事件.csv'
        self.local.parent.mkdir()
        self.base = pd.read_csv(reporting.DATA / 'dividend_events.csv', dtype=str, keep_default_na=False)

    def test_headers_only_keeps_builtin_and_hashes_used_bytes(self):
        self.base.iloc[:0].to_csv(self.local, index=False)
        merged, sources = reporting.load_events(self.root, self.local)
        self.assertEqual(len(merged), 8)
        self.assertEqual([r['SHA256'] for r in sources], [
            sha256((reporting.DATA/'dividend_events.csv').read_bytes()).hexdigest(),
            sha256(self.local.read_bytes()).hexdigest()])

    def test_supplement_preserves_dates_and_adds_new_events(self):
        skhy = self.base.loc[self.base['证券代码']=='SKHY'].copy()
        skhy['证券代码']=' skhy '
        skhy['每股股息']='2000.000'
        skhy['除息日']='20261130'
        skhy['来源']='补充公告'
        skhy['支付日']='2026-12-28'
        skhy['公告日']=''
        new = skhy.assign(证券代码='XYZ', 股息币种='USD', 每股股息='2')
        pd.concat([skhy, new]).to_csv(self.local, index=False)
        merged, _ = reporting.load_events(self.root)
        self.assertEqual(len(merged), 9)
        row = merged.set_index('证券代码').loc['SKHY']
        self.assertEqual(pd.Timestamp(row['支付日']), pd.Timestamp('2026-12-28'))
        self.assertEqual(pd.Timestamp(row['公告日']), pd.Timestamp('2026-10-28'))
        self.assertIn('补充公告', row['来源'])

    def test_rejects_amount_currency_payment_conflict_and_duplicate_within_file(self):
        a = self.base.loc[self.base['证券代码']=='DHT']
        for key, value in [('每股股息','1.46'), ('股息币种','HKD'), ('支付日','2026-12-01')]:
            a.assign(**{key:value}).to_csv(self.local, index=False)
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, key):
                reporting.load_events(self.root)
        pd.concat([a,a]).to_csv(self.local, index=False)
        with self.assertRaisesRegex(ValueError,'重复'):
            reporting.load_events(self.root)

    def test_overview_includes_prior_events_and_custom_one_and_propagates_missing_fx(self):
        # US original DHT short, and a new USD dividend. A second iteration changes the new currency.
        trade = pd.DataFrame([['DHT','20261110','卖出',2], ['XYZ','20261110','买入',5]],
                             columns=['证券代码','日期','买卖方向','交易数量'])
        reports = SimpleNamespace(stock_trades=trade, adjustment_trades=None)
        event = self.base.loc[self.base['证券代码']=='DHT'].assign(证券代码='XYZ', 每股股息='2')
        for currency in ('USD','GBP'):
            with self.subTest(currency=currency):
                event.assign(股息币种=currency).to_csv(self.local, index=False)
                tables = {'来源文件':pd.DataFrame(), '损益汇总':pd.DataFrame({
                    '项目':['业务合计','已归属业务小计','独立对冲调整','组合迁移'],
                    '累计盈亏USD':[100,110,-10,0]})}
                with patch.object(reporting,'_dated_rate',return_value=(None,'待汇率')):
                    reporting.add_dividends(self.root, tables, reports, '20261201')
                self.assertEqual(len(tables['来源文件']),2)
                self.assertEqual(len(tables['正股股息明细']),2)
                v=tables['业务盈利']['金额USD'].iat[0]
                if currency=='USD':
                    self.assertEqual(v, Decimal('107.10'))
                else:
                    self.assertTrue(pd.isna(v))

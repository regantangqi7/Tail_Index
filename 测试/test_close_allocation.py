from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import pandas as pd
from openpyxl import Workbook

from tail_index import api
from tail_index.holdings import build_holdings
from tail_index.quota import load_quota_inventory


class CloseAllocationTests(TestCase):
    def reports(self, root, close_units=30):
        folder = root / '输入/成交回报'
        folder.mkdir(parents=True)
        (folder.parent / '合并平仓.json').write_text(
            '{"业务日期":"20261208","客户名称":"甲","回报指数":"CCX200","另一原代码":"CCX100"}',
            encoding='utf-8',
        )
        for day, swaps in (
            ('20261201', [('CCX100', '买入开仓', 10, '甲'), ('CCX200', '买入开仓', 20, '甲'),
                          ('CCX200', '买入开仓', 5, '乙')]),
            ('20261208', [('CCX200', '卖出平仓', close_units, '甲'), ('CCX200', '卖出平仓', 5, '乙')]),
            ('20261209', [('CCX200', '买入开仓', 3, '甲')]),
        ):
            swap, stock = Workbook(), Workbook()
            swap.active.title = '隔夜成交回报'
            swap.active.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
            stock.active.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向',
                                 '委托数量','成交数量','成交金额','备注','币种'])
            for n, (code, side, quantity, client) in enumerate(swaps, 1):
                swap.active.append([code, code, side, quantity, 100, quantity*100, client])
                shares = {('CCX100', '甲'): 9, ('CCX200', '甲'): 21}.get((code, client), 5)
                if day == '20261208' and client == '甲':
                    shares = 30
                stock.active.append([day,str(n),'报单委托','AAA','纳斯达克',side[:2],
                                     shares,shares,quantity*100,f'{code}_{n}_{client}','USD'])
            swap.save(folder / f'跨境收益互换成交回报{day}_隔夜.xlsx')
            stock.save(folder / f'境外现货委托明细{day}.xlsx')

    def test_full_close_releases_both_original_lots_and_preserves_stock_fills(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.reports(root)
            data = api.reports(root,'20261209')
            tables = build_holdings(data)
            indices = tables['客户指数持仓'].set_index(['客户名称','指数代码'])
            self.assertEqual(indices.loc[('甲','CCX100'),'指数份数'], 0)
            self.assertEqual(indices.loc[('甲','CCX200'),'指数份数'], 3)
            self.assertEqual(indices.loc[('乙','CCX200'),'指数份数'], 0)
            sales = data.stock_trades.loc[data.stock_trades.日期.eq('2026-12-08') &
                                          data.stock_trades.客户名称.eq('甲')]
            self.assertEqual(sales.set_index('指数代码')['交易数量'].to_dict(),
                             {'CCX100': 9, 'CCX200': 21})
            self.assertEqual(sales['交易金额'].sum(), Decimal('3000'))
            self.assertEqual(sales['源行'].nunique(), 1)
            self.assertTrue(sales['股票流水编号'].is_unique)
            self.assertEqual(data.sources['类型'].eq('一次性合并平仓拆分').sum(), 1)
            self.assertTrue(data.index_trades['日期'].is_monotonic_increasing)
            quota, _ = load_quota_inventory(root,'20261209',['CCX200'])
            self.assertEqual(set(quota['指数代码']), {'CCX200'})
            self.assertEqual(quota.loc[quota.日期.eq('2026-12-08') & quota.客户名称.eq('甲'),
                                       '交易份数'].tolist(), [20])

    def test_partial_report_cannot_use_one_time_full_close(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.reports(root, close_units=29)
            with self.assertRaisesRegex(ValueError,'合并平仓.*份数'):
                api.reports(root,'20261208')

    def test_transfer_preserves_origin_and_opening_cost_for_partial_close(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.reports(root, close_units=25)
            config = root / '输入/合并平仓.json'
            data = json.loads(config.read_text(encoding='utf-8'))
            data['处理方式'] = '先转仓再平仓'
            config.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            report = api.reports(root,'20261208')
            tables = build_holdings(report)
            lot = tables['指数本金批次'].loc[lambda rows: rows['客户名称'].eq('甲') & rows['剩余份数'].gt(0)].iloc[0]
            self.assertEqual((lot['指数代码'], lot['剩余份数'], lot['剩余名义本金USD']), ('CCX200', 5, 500))
            origin = report.index_trades.loc[report.index_trades['合并平仓原代码'].eq('CCX100')].iloc[0]
            self.assertEqual((origin['指数代码'], origin['日期'], origin['交易金额']),
                             ('CCX200', pd.Timestamp('2026-12-01'), 1000))
            self.assertEqual(set(report.stock_trades.loc[report.stock_trades['客户名称'].eq('甲'),'指数代码']), {'CCX200'})
            quota, _ = load_quota_inventory(root,'20261208',['CCX200'])
            self.assertEqual(quota.loc[quota['客户名称'].eq('甲'),'交易份数'].tolist(), [10,20,25])

    def test_rule_does_not_apply_to_reports_before_the_close(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.reports(root)
            before = api.reports(root,'20261201')
            self.assertEqual(before.index_trades['指数代码'].tolist(),['CCX100','CCX200','CCX200'])

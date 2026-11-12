from pathlib import Path
from decimal import Decimal
import tempfile
import unittest
from openpyxl import Workbook
from tail_index.reports import load_reports

ROOT=Path(__file__).resolve().parents[1]


class RawInventoryTests(unittest.TestCase):
    def test_msci_index_named_by_code_still_requires_stock_match(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);self.fixtures(folder)
            path=folder/'副本跨境收益互换成交回报20261102_隔夜.xlsx'
            book=load_workbook(path)
            book.active.append(['MXUS0SO','MXUS0SO','买入',10,10,100,'乙'])
            book.save(path);book.close()
            with self.assertRaisesRegex(ValueError,'未配对'):
                load_reports(folder,'20261102')

    def test_quota_rejects_wholly_misnamed_raw_report(self):
        from tail_index.quota import load_quota_inventory
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);self.fixtures(folder)
            path=folder/'境外现货委托明细20261102.xlsx'
            book=load_workbook(path)
            for row in book.active.iter_rows(min_row=2): row[0].value='20261103'
            book.save(path);book.close()
            with self.assertRaisesRegex(ValueError,'业务日期'):
                load_quota_inventory(folder,'20261102',['NU123'],report_dir=folder)

    def test_real_multiday_october_export_does_not_treat_mxl_stock_as_msci_index(self):
        data=load_reports(ROOT/'输入/成交回报','20261030',aliases={'盘京-盛信':'盘京-盛信+同魁'})
        latest=data.index_trades.loc[data.index_trades['日期'].eq('2026-10-30')]
        self.assertEqual(latest['指数代码'].tolist(),['SOLTEI6N'])
        self.assertEqual(latest['交易份数'].tolist(),[Decimal(44150)])
        self.assertEqual(len(data.raw_checks.loc[data.raw_checks['读取状态'].str.contains('非本文件交易日')]),350)

    def test_real_mixed_clients_and_short_cover_on_november_eleven(self):
        from tail_index import api
        from tail_index.holdings import build_holdings
        from tail_index.quota import load_quota_inventory
        reports = api.reports(ROOT,'20261111')
        tables = build_holdings(reports)
        clients = tables['客户指数持仓'].set_index(['客户名称','指数代码'])
        self.assertEqual(clients.loc[('盘京-盛信+同魁','SOLOGT6T'),'指数份数'],0)
        self.assertEqual(clients.loc[('盘京-盛信+同魁','SOLOGT6T'),'剩余名义本金USD'],0)
        self.assertEqual(clients.loc[('景林','NU119053'),'指数份数'],20233)
        fills = reports.stock_trades.loc[reports.stock_trades['日期'].eq('2026-11-11') &
                                        reports.stock_trades['指数代码'].eq('NU119053')]
        self.assertEqual(set(fills.loc[fills['备注'].eq('NU119053_1'),'客户名称']),{'景林'})
        self.assertEqual(set(fills.loc[fills['备注'].isin(['NU119053_2','NU119053_3']),'客户名称']),{'盘京-盛信+同魁'})
        self.assertEqual(set(fills.loc[fills['客户名称'].eq('景林'),'买卖方向']),{'买入','卖出'})
        quota, _ = load_quota_inventory(ROOT,'20261111',['NU119053','SOLOGT6T'])
        self.assertEqual(len(quota.loc[quota['指数代码'].eq('SOLOGT6T')]),2)

    def fixtures(self,folder,amounts=(60,40),swaps=(('甲',100),)):
        b=Workbook();s=b.active
        s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
        for i,a in enumerate(amounts,1):s.append(['20261102',str(i),'报单委托','AAA','纳斯达克','买入',10,10,a,f'NU123_链接'.replace('链接',str(i)),'USD'])
        b.save(folder/'境外现货委托明细20261102.xlsx');b.close()
        b=Workbook();s=b.active;s.title='隔夜成交回报'
        s.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
        for client,a in swaps:s.append(['NU123','指数','买入',10,a/10,a,client])
        b.save(folder/'副本跨境收益互换成交回报20261102_隔夜.xlsx');b.close()

    def test_client_from_overnight_and_combined_notes_post_once_without_network(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixtures(p)
            d=load_reports(p,'20261102')
        self.assertEqual(len(d.index_trades),1)
        self.assertEqual(d.index_trades.iloc[0]['交易份数'],10)
        self.assertEqual(set(d.stock_trades['客户名称']),{'甲'})
        self.assertEqual(set(d.stock_trades['备注']),{'NU123_1','NU123_2'})
        self.assertEqual(sum(d.stock_trades['交易金额']),100)

    def test_multiple_clients_need_unique_partition_and_ambiguity_stops(self):
        for amounts,swaps,ok in [((60,40),(('甲',60),('乙',40)),True),
                                 ((50,50),(('甲',50),('乙',50)),False),
                                 ((60,40),(('甲',200),),False)]:
            with self.subTest(amounts=amounts),tempfile.TemporaryDirectory() as t:
                p=Path(t);self.fixtures(p,amounts,swaps)
                if ok:
                    d=load_reports(p,'20261102')
                    self.assertEqual(d.stock_trades['客户名称'].tolist(),['甲','乙'])
                else:
                    with self.assertRaisesRegex(ValueError,'匹配|唯一'):load_reports(p,'20261102')

    def test_hedge_correction_posts_actual_stock_sides_and_only_official_index_fill(self):
        from openpyxl import load_workbook
        from tail_index.holdings import build_holdings
        from tail_index.quota import load_quota_inventory

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.fixtures(folder, amounts=(120,))
            path = folder/'境外现货委托明细20261102.xlsx'
            book = load_workbook(path)
            book.active.append(['20261102','2','报单委托','AAA','纳斯达克','卖出',2,2,20,'NU123_1','USD'])
            book.save(path)
            book.close()

            reports = load_reports(folder, '20261102')
            self.assertEqual(reports.index_trades['买卖方向'].tolist(), ['买入'])
            self.assertEqual(reports.index_trades['交易份数'].tolist(), [10])
            self.assertEqual(reports.stock_trades['买卖方向'].tolist(), ['买入', '卖出'])
            self.assertEqual(reports.stock_trades['交易金额'].tolist(), [120, 20])
            holding = build_holdings(reports)['客户指数股票持仓'].iloc[0]
            self.assertEqual(holding['证券数量'], 8)
            self.assertEqual(reports.checks.iloc[0]['股票金额USD'], 100)
            self.assertIn('净额', reports.checks.iloc[0]['匹配依据'])
            quota_trades, _ = load_quota_inventory(folder, '20261102', ['NU123'], report_dir=str(folder))
            self.assertEqual(quota_trades['交易份数'].tolist(), [10])

            book = load_workbook(path)
            book.active['J3'] = 'NU123_2'
            book.save(path)
            book.close()
            with self.assertRaisesRegex(ValueError, '备注|配对|对冲'):
                load_reports(folder, '20261102')
            with self.assertRaisesRegex(ValueError, '备注|配对|对冲'):
                load_quota_inventory(folder, '20261102', ['NU123'], report_dir=str(folder))

    def test_real_november_two_joins_to_authoritative_overnight(self):
        d=load_reports(ROOT/'输入/成交回报','20261102',aliases={'盘京-盛信':'盘京-盛信+同魁'})
        newest=d.index_trades.loc[d.index_trades['日期'].eq('2026-11-02')]
        self.assertEqual(newest['交易份数'].tolist(),[Decimal(92248)])
        self.assertEqual(newest['交易金额'].tolist(),[Decimal('92678807.3848')])
        self.assertEqual(len(d.stock_trades.loc[d.stock_trades['日期'].eq('2026-11-02')]),8)

    def test_raw_and_legacy_same_day_checked_but_not_double_counted(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixtures(p)
            b=Workbook();s=b.active
            s.append(['业务日期','证券代码','委托方向','成交数量','成交金额','备注','客户名称'])
            s.append(['20261102','AAA','买入',20,100,'NU123','甲'])
            path=p/'定制指数成交回报_20261102.xlsx';b.save(path);b.close()
            d=load_reports(p,'20261102');self.assertEqual(len(d.stock_trades),2)
            from openpyxl import load_workbook
            b=load_workbook(path);b.active['E2']=200;b.save(path);b.close()
            with self.assertRaisesRegex(ValueError,'不一致'):load_reports(p,'20261102')

    def test_actual_inventory_includes_november_three_sell_and_raw_audit(self):
        from tail_index import api
        with tempfile.TemporaryDirectory() as t:
            r=api.inventory(ROOT,'20261103',output_dir=t)
        quantities=r.tables['客户指数持仓'].set_index('指数代码')['指数份数']
        self.assertEqual(quantities['NU119053'],92248)
        self.assertEqual(quantities['SOLTEI6N'],26435)
        self.assertIn('原始明细核对',r.tables)
        self.assertEqual(len(r.tables['双回报核对'].tail(2)),2)


if __name__=='__main__':unittest.main()

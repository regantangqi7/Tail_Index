from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
from tail_index import api

ROOT=Path(__file__).resolve().parents[1]


class TradeDateTests(unittest.TestCase):
    def test_dst_and_china_next_day_are_converted_by_zone(self):
        from tail_index.reports import execution_dates
        for china,clock,expected,nyclock in [('20260707','40000','20260706','16:00:00'),
                                             ('20261104','50000','20261103','16:00:00')]:
            row={'交易市场':'纳斯达克','首次成交日期':china,'末次成交日期':china,
                 '首次成交时间':clock,'末次成交时间':clock}
            d=execution_dates(row,expected,'测试')
            self.assertEqual(d['交易日'],expected)
            self.assertIn(nyclock,d['末次成交时间_市场'])

    def test_pink_sheet_market_alias_resolves_to_us_zone(self):
        from tail_index.reports import execution_dates
        row={'交易市场':'粉单市场','首次成交日期':'20261119','末次成交日期':'20261119',
             '首次成交时间':'150000','末次成交时间':'160000'}
        d=execution_dates(row,'20261119','测试')
        self.assertEqual(d['交易日'],'20261119')
        self.assertEqual(d['市场时区'],'America/New_York')

    def test_cross_session_aggregates_and_wrong_business_day_stop(self):
        from tail_index.reports import execution_dates
        row={'交易市场':'纳斯达克','首次成交日期':'20261103','首次成交时间':'234000',
             '末次成交日期':'20261104','末次成交时间':'43555'}
        self.assertEqual(execution_dates(row,'20261103','测试')['交易日'],'20261103')
        with self.assertRaisesRegex(ValueError,'交易日'):execution_dates(row,'20261104','测试')
        row['末次成交日期']='20261105'
        with self.assertRaisesRegex(ValueError,'跨.*交易日|多个交易日'):execution_dates(row,'20261103','测试')

    def test_inventory_auto_latest_and_explicit_cutoff_are_separate(self):
        history = api.reports(ROOT, '20261103')
        with tempfile.TemporaryDirectory() as tmp, \
             patch('tail_index.api.datetime', wraps=datetime) as clock, \
             patch('tail_index.api.reports', return_value=history):
            clock.now.return_value = datetime(2026, 11, 4, tzinfo=ZoneInfo('Asia/Taipei'))
            auto=api.inventory(ROOT,None,output_dir=tmp)
            manual=api.inventory(ROOT,'20261104',output_dir=tmp)
        self.assertEqual(auto.files[0].name,'库存_20261103.xlsx')
        dates=manual.tables['日期说明'].iloc[0]
        self.assertEqual(dates['库存截止日'],'20261104')
        self.assertEqual(dates['最新成交日'],'20261103')

    def test_actual_overnight_fills_have_auditable_dates(self):
        from tail_index.reports import raw_execution_rows
        stocks,audit=raw_execution_rows(ROOT/'输入/成交回报/境外现货委托明细20261103.xlsx',
                                       '20261103',['SOLTEI6N'])
        self.assertTrue(stocks['交易日'].eq('20261103').all())
        self.assertTrue(stocks['末次成交时间_北京时间'].str.startswith('2026-11-04').any())
        self.assertIn('日期依据',audit)

    def test_suffix_variants_are_distinct_inventory_keys(self):
        from openpyxl import Workbook
        from tail_index.reports import load_reports
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);b=Workbook();s=b.active
            s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
            for i,suffix in enumerate('TNP',1):
                s.append(['20261103',str(i),'报单委托','AAA','纳斯达克','买入',1,1,100,'NU123'+suffix,'USD'])
            b.save(p/'境外现货委托明细20261103.xlsx');b.close()
            b=Workbook();s=b.active;s.title='隔夜成交回报'
            s.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
            for suffix in 'TNP':s.append(['NU123'+suffix,'指数'+suffix,'买入',1,100,100,'甲'])
            b.save(p/'跨境收益互换成交回报20261103_隔夜.xlsx');b.close()
            result=load_reports(p,'20261103')
        self.assertEqual(set(result.index_trades['指数代码']),{'NU123T','NU123N','NU123P'})
        self.assertEqual(len(result.index_trades),3)


if __name__=='__main__':unittest.main()

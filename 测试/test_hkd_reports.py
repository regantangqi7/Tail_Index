from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest
from openpyxl import Workbook
from tail_index.reports import load_reports,load_index_reports,raw_execution_rows
from tail_index.quota import load_quota_inventory


class HKReportTests(unittest.TestCase):
    day='20261201'

    def fixture(self,p, *, amount=100300, daytime=True, night=True, duplicate_day=False, mixed_code=False, second_client=False, multiple_batch=False):
        b=Workbook();s=b.active
        s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
        if multiple_batch:
            s.append([self.day,'1','报单委托','168','港交所','卖出',100,100,amount//2,'CCX45544_1','HKD'])
            s.append([self.day,'3','报单委托','168','港交所','卖出',100,100,amount-amount//2,'CCX45544_2','HKD'])
        else:
            s.append([self.day,'1','报单委托','168','港交所','卖出',100,100,amount,'CCX45544','HKD'])
        if night:s.append([self.day,'2','报单委托','AAA','纳斯达克','买入',50,50,1000,'CCX45544_3' if mixed_code else 'NU123_1','USD'])
        b.save(p/f'境外现货委托明细{self.day}.xlsx');b.close()
        if daytime:
            for prefix in (['','副本'] if duplicate_day else ['']):
                b=Workbook();s=b.active;s.title='跨境收益互换成交回报'
                s.append(['证券代码','证券名称','交易方向','成交数量','成交均价','成交金额','对手方','交易属性'])
                s.append(['CCX45544','港股指数','卖出开仓',1000,100,100000,'甲','客需'])
                if second_client or prefix:s.append(['CCX45544','港股指数','卖出开仓',20,100,2000,'乙','客需'])
                b.save(p/f'{prefix}跨境收益互换成交回报{self.day}.xlsx');b.close()
        if night:
            b=Workbook();s=b.active;s.title='隔夜成交回报'
            s.append(['代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'])
            code='CCX45544' if mixed_code else 'NU123'
            s.append([code,'指数','买入开仓',20,50,1000,'乙'])
            b.save(p/f'跨境收益互换成交回报{self.day}_隔夜.xlsx');b.close()

    def test_day_and_night_native_amounts_and_unique_hkd_variance(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p)
            result=load_reports(p,self.day)
            ix=result.index_trades.set_index('指数代码')
            self.assertEqual(ix.loc['CCX45544','币种'],'HKD')
            self.assertEqual(ix.loc['NU123','币种'],'USD')
            self.assertEqual(ix.loc['CCX45544','交易金额'],D('100000'))
            self.assertEqual(ix.loc['CCX45544','交易份数'],D('1000'))
            stock=result.stock_trades.set_index('指数代码')
            self.assertEqual(stock.loc['CCX45544','证券代码'],'00168')
            self.assertEqual(stock.loc['CCX45544','交易金额'],D('100300'))
            self.assertEqual(stock.loc['CCX45544','币种'],'HKD')
            check=result.checks.set_index('指数代码')
            self.assertEqual(check.loc['CCX45544','金额差额_原币'],D('300'))
            self.assertTrue(check.loc['CCX45544','金额差额USD'] is None or check.loc['CCX45544','金额差额USD']!=check.loc['CCX45544','金额差额USD'])
            self.assertIn('港股',check.loc['CCX45544','匹配依据'])
            quota,_=load_quota_inventory(p,self.day,['CCX45544','NU123'],report_dir=p)
            self.assertEqual(quota.set_index('指数代码').loc['CCX45544','交易金额'],D('100000'))

    def test_underlying_and_swap_currency_must_not_mix(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p,mixed_code=True)
            with self.assertRaisesRegex(ValueError,'币种'):load_reports(p,self.day)
            with self.assertRaisesRegex(ValueError,'币种'):load_index_reports(p,self.day,['CCX45544'])

    def test_missing_or_ambiguous_day_swap_stops(self):
        for params in [dict(daytime=False),dict(duplicate_day=True),dict(second_client=True)]:
            with self.subTest(params=params),tempfile.TemporaryDirectory() as t:
                p=Path(t);self.fixture(p,**params)
                with self.assertRaises(ValueError):load_reports(p,self.day)

    def test_unique_day_swap_preserves_large_amount_difference_for_dealer_review(self):
        for amount in (97038, 103500):
            with self.subTest(amount=amount),tempfile.TemporaryDirectory() as t:
                p=Path(t);self.fixture(p,amount=amount,multiple_batch=True)
                result=load_reports(p,self.day)
                hk=result.checks.set_index('指数代码').loc['CCX45544']
                self.assertEqual(hk['股票金额_原币'],D(amount))
                self.assertEqual(hk['互换金额_原币'],D('100000'))
                self.assertEqual(hk['金额差额_原币'],D(amount-100000))
                self.assertIn('港股日间',hk['匹配依据'])
                stock=result.stock_trades.loc[result.stock_trades['指数代码'].eq('CCX45544')]
                self.assertEqual(stock['交易数量'].tolist(),[100,100])
                trades,_=load_quota_inventory(p,self.day,['CCX45544','NU123'],report_dir=p)
                self.assertEqual(trades.set_index('指数代码').loc['CCX45544','交易份数'],D('1000'))

    def test_quota_requires_hkd_day_swap_even_when_night_exists(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p,daytime=False)
            with self.assertRaises(ValueError):load_quota_inventory(p,self.day,['CCX45544','NU123'],report_dir=p)

    def test_auto_currency_adopts_both_and_legacy_usd_still_rejects_hkd(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p)
            raw=p/f'境外现货委托明细{self.day}.xlsx'
            with self.assertRaisesRegex(ValueError,'币种'):raw_execution_rows(raw,self.day,['CCX45544','NU123'])
            f,a=raw_execution_rows(raw,self.day,['CCX45544','NU123'],currency='AUTO')
            self.assertEqual(set(f['币种']),{'HKD','USD'})
            self.assertEqual(f.iloc[0]['证券代码'],'00168')

    def test_day_only_is_valid(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p,night=False)
            self.assertEqual(len(load_reports(p,self.day).index_trades),1)
            self.assertEqual(len(load_index_reports(p,self.day,['CCX45544'])[0]),1)

    def test_legacy_stock_without_day_stock_cannot_ignore_hkd_day_swap(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p)
            (p/f'境外现货委托明细{self.day}.xlsx').unlink()
            b=Workbook();s=b.active
            s.append(['业务日期','证券代码','委托方向','成交数量','成交金额','备注','客户名称'])
            s.append([self.day,'AAA','买入',50,1000,'NU123','乙'])
            b.save(p/f'定制指数成交回报_{self.day}.xlsx');b.close()
            with self.assertRaisesRegex(ValueError,'未配对|缺少股票'):load_reports(p,self.day)

    def test_day_and_night_same_original_row_number_and_distinct_source_ids(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p)
            trades,_=load_index_reports(p,self.day,['CCX45544','NU123'])
            self.assertEqual(trades['源行'].tolist(),[2,2])
            self.assertEqual(trades['成交时段'].tolist(),['日间','隔夜'])
            self.assertTrue(trades['指数流水编号'].is_unique)


    def test_quota_native_principal_uses_hkd_cny_not_usd_cny(self):
        from tail_index.quota import remaining_index_costs
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);self.fixture(p)
            trades,_=load_index_reports(p,self.day,['CCX45544','NU123'])
            with self.assertRaisesRegex(ValueError,'HKD/CNY'):
                remaining_index_costs(trades,'7')
            result=remaining_index_costs(trades,'7',hkd_cny='0.9').set_index('指数代码')
            self.assertEqual(result.loc['CCX45544','剩余成本_原币'],D('-100000'))
            self.assertEqual(result.loc['CCX45544','已占用成本CNY'],D('90000'))
            self.assertEqual(result.loc['NU123','已占用成本CNY'],D('7000'))


if __name__=='__main__':
    unittest.main()

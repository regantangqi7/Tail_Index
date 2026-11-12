from pathlib import Path
from decimal import Decimal
from zipfile import ZipFile, ZIP_DEFLATED
import re
import tempfile
import unittest
from openpyxl import Workbook
from tail_index import api

ROOT=Path(__file__).resolve().parents[1]


class RawExecutionTests(unittest.TestCase):
    def test_multiday_export_selects_filename_day_and_audits_other_days(self):
        from tail_index.reports import execution_rows_for_day,raw_execution_rows
        from openpyxl import load_workbook
        base=['1','报单委托','A','纳斯达克','买入',10,2,20,0,0,'NU119053_1','USD']
        with tempfile.TemporaryDirectory() as tmp:
            path=self.make_report(tmp,[base,base])
            book=load_workbook(path);book.active['A3']='20261103';book.save(path);book.close()
            selected,audit=execution_rows_for_day(path,'20261102')
            stock,_=raw_execution_rows(path,'20261102',['NU119053'],source_rows=selected)
            self.assertEqual(stock['交易数量'].tolist(),[2])
            self.assertEqual(audit['源行'].tolist(),[3])
            self.assertEqual(audit['原业务日期'].tolist(),['20261103'])
            self.assertIn('非本文件交易日',audit.iloc[0]['读取状态'])
            # A wholly misnamed one-day file still fails the original date check.
            book=load_workbook(path);book.active['A2']='20261103';book.save(path);book.close()
            with self.assertRaisesRegex(ValueError,'业务日期'):
                execution_rows_for_day(path,'20261102')

    def make_report(self,folder,records,broken_dimensions=False):
        p=Path(folder)/'境外现货委托明细20261102.xlsx'
        b=Workbook();s=b.active
        s.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量',
                  '成交数量','成交金额','累计成交数量','累计成交金额','备注','币种'])
        for record in records:
            s.append(['20261102',*record])
        b.save(p);b.close()
        if broken_dimensions:
            with ZipFile(p) as z: content={n:z.read(n) for n in z.namelist()}
            content['xl/worksheets/sheet1.xml']=re.sub(rb'<dimension ref="[^"]+"',b'<dimension ref="A1"',content['xl/worksheets/sheet1.xml'])
            with ZipFile(p,'w',ZIP_DEFLATED) as z:
                for n,data in content.items():z.writestr(n,data)
        return p

    def test_bad_dimensions_mixed_business_zero_fills_and_partial_cancel(self):
        from tail_index.reports import raw_execution_rows
        records=[['1','报单委托','A','纳斯达克','买入',100,2,20,99,999,'NU119053_1','USD'],
                 ['2','报单委托','A','纳斯达克','买入',100,0,0,99,999,'NU119053_2','USD'],
                 ['3','报单委托','B','港交所','买入',100,10,200,0,0,'其他客户','HKD']]
        with tempfile.TemporaryDirectory() as tmp:
            p=self.make_report(tmp,records,True)
            stocks,audit=raw_execution_rows(p,'20261102',['NU119053'],'USD')
        self.assertEqual(len(stocks),1)
        self.assertEqual(stocks.iloc[0]['交易数量'],Decimal(2))
        self.assertEqual(stocks.iloc[0]['交易金额'],Decimal(20))
        self.assertNotIn('客户名称',stocks)
        self.assertEqual(len(audit),3)

    def test_duplicate_order_currency_mismatch_and_zero_qty_positive_amount_fail(self):
        from tail_index.reports import raw_execution_rows
        base=['1','报单委托','A','纳斯达克','买入',10,2,20,0,0,'NU119053_1','USD']
        cases=[([base,base],'重复'),([base[:-1]+['KRW']],'币种'),
               ([base[:6]+[0]+base[7:]],'数量|金额'),
               ([base[:1]+['撤单委托']+base[2:]],'委托类型')]
        for records,message in cases:
            with self.subTest(message=message),tempfile.TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(ValueError,message):
                    raw_execution_rows(self.make_report(tmp,records),'20261102',['NU119053'],'USD')

    def test_real_broker_file_outputs_two_notes_without_customer_and_pooled_vwap(self):
        with tempfile.TemporaryDirectory() as tmp:
            result=api.daily_inverse(ROOT,'输入/成交回报/境外现货委托明细20261102.xlsx',output_dir=tmp)
        batches=result.tables['逐笔反算'];total=result.tables['指数汇总'].iloc[0]
        self.assertEqual(set(batches['备注']),{'NU119053_1','NU119053_2'})
        self.assertNotIn('客户名称',batches)
        self.assertEqual(total['指数代码'],'NU119053')
        self.assertEqual(total['实际成交金额_USD'],Decimal('92679246.753'))
        self.assertEqual(len(result.tables['原始明细核对']),350)
        self.assertEqual(len(result.tables['已采用成交']),8)
        self.assertGreater(total['成交份数'],0)

    def test_raw_market_must_match_the_index_component(self):
        from tail_index.fills import infer_report_groups
        import pandas as pd
        basket=pd.DataFrame({'证券代码':['A UW Equity'],'清单股数':[1]})
        stocks=pd.DataFrame([{'指数代码':'I','备注':'I_1','买卖方向':'买入',
            '证券代码':'A','交易数量':Decimal(2),'交易金额':Decimal(20),'交易市场':'港交所'}])
        with self.assertRaisesRegex(ValueError,'市场'):
            infer_report_groups(stocks,{'I':basket})


if __name__=='__main__':unittest.main()

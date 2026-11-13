from pathlib import Path
from datetime import datetime
import tempfile,unittest,sys,json,shutil,ast
import pandas as pd

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
try:
    from tail_index.order_template import resolve_order_identity,read_template_markets
except ImportError:
    resolve_order_identity=read_template_markets=None

class OrderIdentityTests(unittest.TestCase):
    def test_nasdaq_segments_are_compatible_within_verified_nasdaq_exchange(self):
        for suffix,mic,primary in [('UW','XNMS','UQ'),('UQ','XNGS','UW'),('UW','XNAS','UQ')]:
            with self.subTest(suffix=suffix,mic=mic):
                r=resolve_order_identity('AAOI '+suffix+' Equity',
                    {'ID_MIC_PRIM_EXCH':mic,'EQY_PRIM_EXCH_SHRT':primary},{'纳斯达克'})
                self.assertEqual(r['证券代码'],'AAOI')
                self.assertEqual(r['交易市场'],'纳斯达克')
                self.assertEqual(r['彭博主交易所'],primary)

    def test_segment_tolerance_does_not_relax_other_exchange_checks(self):
        for ticker,mic,primary in [('AAOI UW Equity','XNGS','UQ'),
                                   ('AAOI UN Equity','XNMS','UQ'),
                                   ('AAOI UW Equity','XNYS','UN'),
                                   ('AAOI UP Equity','XNYS','UN')]:
            with self.subTest(ticker=ticker,mic=mic),self.assertRaisesRegex(ValueError,'冲突'):
                resolve_order_identity(ticker,{'ID_MIC_PRIM_EXCH':mic,'EQY_PRIM_EXCH_SHRT':primary},
                                       {'纳斯达克','纽交所'})

    def test_ccx_nasdaq_segment_can_calculate_and_export_native_orders(self):
        from tail_index.orders import calculate_orders,export_template
        from openpyxl import load_workbook
        basket=pd.DataFrame({'证券代码':['AAOI UW Equity','COHR UN Equity'],
                             '清单股数':[2,1],'调整后开盘参考价':[10,20]})
        quotes=pd.DataFrame({'PX_LAST':[10,20],'CRNCY':['USD','USD'],
            'ID_MIC_PRIM_EXCH':['XNMS','XNYS'],'EQY_PRIM_EXCH_SHRT':['UQ','UN']},
            index=['AAOI UW Equity','COHR UN Equity'])
        detail,_=calculate_orders(basket,quotes,'CCX45479 Index','份数',3,'USD',{'纳斯达克','纽交所'})
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'orders.xlsx'
            export_template(detail,path,ROOT/'输入/境外委托导入模板.xlsx','买入','市价','否')
            b=load_workbook(path,data_only=True)
            self.assertEqual(b['委托信息']['A2'].value,'AAOI')
            self.assertEqual(b['委托信息']['B2'].value,'纳斯达克')
            self.assertEqual(b['委托信息']['F2'].value,6)
            self.assertEqual(b['委托信息']['A3'].value,'COHR')
            self.assertEqual(b['委托信息']['B3'].value,'纽交所')
            b.close()

    def setUp(self):
        self.assertTrue(callable(resolve_order_identity),'缺少模板交易所核对模块')

    def test_nasdaq_primary_market_maps_to_template_value(self):
        row={'ID_MIC_PRIM_EXCH':'XNGS','EQY_PRIM_EXCH_SHRT':'UW'}
        result=resolve_order_identity('AMZN UW Equity',row,{'纳斯达克','纽交所'})
        self.assertEqual(result['交易市场'],'纳斯达克')
        self.assertEqual(result['证券代码'],'AMZN')

    def test_nyse_primary_market(self):
        result=resolve_order_identity('IBM UN Equity',{'ID_MIC_PRIM_EXCH':'XNYS','EQY_PRIM_EXCH_SHRT':'UN'},{'纽交所'})
        self.assertEqual(result['交易市场'],'纽交所')

    def test_composite_ticker_uses_primary_market(self):
        result=resolve_order_identity('AMZN US Equity',{'ID_MIC_PRIM_EXCH':'XNGS','EQY_PRIM_EXCH_SHRT':'UW'},{'纳斯达克'})
        self.assertEqual(result['交易市场'],'纳斯达克')

    def test_ticker_and_primary_market_conflict_stops(self):
        with self.assertRaises(ValueError):
            resolve_order_identity('AMZN UW Equity',{'ID_MIC_PRIM_EXCH':'XNYS','EQY_PRIM_EXCH_SHRT':'UN'},{'纳斯达克','纽交所'})

    def test_missing_exchange_does_not_fall_back_to_suffix(self):
        with self.assertRaises(ValueError):resolve_order_identity('AMZN UW Equity',{}, {'纳斯达克'})

    def test_bats_is_not_silently_mapped_to_nyse(self):
        with self.assertRaises(ValueError):
            resolve_order_identity('IGV US Equity',{'ID_MIC_PRIM_EXCH':'BATS','EQY_PRIM_EXCH_SHRT':'UF'},{'纳斯达克','纽交所'})

    def test_output_must_exist_in_exact_template_list(self):
        with self.assertRaises(ValueError):
            resolve_order_identity('AMZN UW Equity',{'ID_MIC_PRIM_EXCH':'XNGS','EQY_PRIM_EXCH_SHRT':'UW'},{'NASDAQ'})

    def test_template_values_read_from_original_dropdown(self):
        markets=read_template_markets(ROOT/'输入/境外委托导入模板.xlsx')
        self.assertIn('纳斯达克',markets);self.assertIn('纽交所',markets)
        self.assertNotIn('巴兹全球市场',markets)


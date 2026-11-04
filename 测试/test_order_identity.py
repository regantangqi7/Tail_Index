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


import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tail_index import tencent


def payload(key, code, stamp, currency='USD', price='10'):
    fields=['']*73
    for i, v in {1:'测试证券',2:code,3:price,4:'9',30:stamp,35:currency}.items():
        fields[i]=v
    return f'v_{key}="{"~".join(fields)}";'.encode('gbk')


class TencentTests(unittest.TestCase):
    def test_quotes_keep_share_class_and_validate_reported_exchange(self):
        raw=payload('usBRK.B','BRK.B.N','2026-11-19 16:04:26')+payload('usLKNCY','LKNCY.PS','2026-11-19 16:00:00')
        with patch.object(tencent,'get_bytes',return_value=raw) as http:
            quotes,_,_=tencent.equity_snapshot(['BRK.B UN Equity','LKNCY US Equity'],now='2026-11-20T10:00Z')
        self.assertIn('usBRK.B',http.call_args.args[0]);self.assertEqual(quotes.iloc[0]['PX_LAST'],10)
        from tail_index.order_template import resolve_order_identity
        self.assertEqual(resolve_order_identity('LKNCY US Equity',quotes.loc['LKNCY US Equity'],{'粉单市场'})['交易市场'],'粉单市场')
        self.assertEqual(tencent.us_market('LKNCY US Equity','LKNCY.PK'),('LKNCY','粉单市场'))
        with self.assertRaisesRegex(ValueError,'冲突'):
            resolve_order_identity('BRK.B UW Equity',quotes.loc['BRK.B UN Equity'])

    def test_missing_invalid_and_future_quotes_do_not_price(self):
        for raw in [b'v_pv_none_match="1";',payload('usAAA','AAA.OQ','2026-11-21 16:00:00'),
                    payload('usAAA','AAA.OQ','2026-11-19 16:00:00',price='0'),
                    payload('usAAA','BBB.OQ','2026-11-19 16:00:00')]:
            with self.subTest(raw=raw[:30]),patch.object(tencent,'get_bytes',return_value=raw):
                with self.assertRaisesRegex(ValueError,'AAA'):tencent.equity_snapshot(['AAA UW Equity'],now='2026-11-20T10:00Z')

    def test_fx_pair_units(self):
        with patch.object(tencent,'get_bytes',return_value=b'v_fxUSDCNY="310~USDCNY~USDCNY~6.6761~0~20261120181122";'):
            q=tencent.usd_cny(now='2026-11-20T10:12Z');self.assertEqual(q['rate'],6.6761)

    def test_history_uses_exact_unadjusted_daily_row(self):
        snapshot=payload('usAAA','AAA.OQ','2026-11-19 16:00:00')
        history={'code':0,'data':{'usAAA.OQ':{'day':[['2026-11-17','20','21','22','19']]}}}
        with patch.object(tencent,'utc_now',return_value=tencent.utc_now('2026-11-20T10:00Z')), patch.object(tencent,'get_bytes',side_effect=[snapshot,json.dumps(history).encode()]):
            rows,notes=tencent.stock_closes(['AAA UW Equity'],'20261117')
            self.assertEqual(rows['AAA UW Equity']['PX_LAST'],21)
            self.assertEqual(notes,[])
        with patch.object(tencent,'utc_now',return_value=tencent.utc_now('2026-11-20T10:00Z')), patch.object(tencent,'get_bytes',side_effect=[snapshot,json.dumps(history).encode()]):
            rows,notes=tencent.stock_closes(['AAA UW Equity'],'20261118')
            self.assertFalse(rows);self.assertIn('AAA',notes[0])

    def test_tracking_accepts_manual_usd_closes_and_tencent_stock_closes(self):
        from tail_index.market import closing_prices
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            manual=root/'index.csv';manual.write_text('指数代码,收盘点位,价格日期,来源\nCCX1,100,2026-11-17,供应商\n',encoding='utf-8')
            fetched={'AAA UW Equity':{'PX_LAST':21,'价格日期':'2026-11-17','来源':'腾讯财经日K','证券名称':'AAA'}}
            with patch.object(tencent,'stock_closes',return_value=(fetched,[])):
                i,s=closing_prices(root,'20261117',['CCX1'],{'AAA':'AAA UW Equity'},manual_indices=manual)
            self.assertEqual(i.iloc[0]['参考点位'],100)
            self.assertEqual(s.iloc[0]['当前价格'],21)


    def test_new_otc_symbols_use_reported_quote_codes_for_history_and_reject_conflict(self):
        from tail_index.market import closing_prices
        snapshot=payload('usTCEHY','TCEHY.PS','2026-11-19 16:00:00')
        history={'code':0,'data':{'usTCEHY.PS':{'day':[['2026-11-17','20','21','22','19']]}}}
        with patch.object(tencent,'utc_now',return_value=tencent.utc_now('2026-11-20T10:00Z')), patch.object(tencent,'get_bytes',side_effect=[snapshot,json.dumps(history).encode()]):
            closes,notes=tencent.stock_closes(['TCEHY US Equity'],'20261117')
        self.assertEqual(closes['TCEHY US Equity']['行情代码'],'usTCEHY.PS')
        self.assertEqual(notes,[])
        with tempfile.TemporaryDirectory() as tmp:
            fetched=closes
            with patch.object(tencent,'stock_closes',return_value=(fetched,[])):
                _,s=closing_prices(Path(tmp),'20261117',[],{'TCEHY':'TCEHY US Equity'},expected_stock_markets={'TCEHY':'粉单市场'})
                self.assertEqual(s.iloc[0]['当前价格'],21)
            fetched['TCEHY US Equity']['行情代码']='usTCEHY.OQ'
            with patch.object(tencent,'stock_closes',return_value=(fetched,[])):
                with self.assertRaisesRegex(ValueError,'市场.*冲突'):
                    closing_prices(Path(tmp),'20261117',[],{'TCEHY':'TCEHY US Equity'},refresh=True,expected_stock_markets={'TCEHY':'粉单市场'})

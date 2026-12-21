import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]

def hk_payload(code='00168',currency='HKD',stamp='2026/12/02 16:08:15',lot='500'):
    fields=['']*78
    for idx,value in {0:'100',1:'测试证券',2:code,3:'41.42',30:stamp,60:lot,75:currency}.items():
        fields[idx]=value
    return f'v_hk00168="{ "~".join(fields) }";'.encode('gbk')

def fx_payload():
    return ('v_fxUSDHKD="310~USDHKD~USDHKD~7.8363~0~20261202172943";'
            'v_fxHKDCNY="310~HKDCNY~HKDCNY~0.8497~0~20261202172943";'
            'v_fxUSDCNY="310~USDCNY~USDCNY~6.6611~0~20261202172938";').encode('gbk')

def ecb_payload(day='2026-12-01'):
    fields='KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE'
    return ('\n'.join([fields]+[f'EXR.D.{c}.EUR.SP00.A,D,{c},EUR,SP00,A,{day},{v}'
        for c,v in [('HKD',8),('USD',1),('CNY',7)]])).encode()

class HKMarketTests(unittest.TestCase):
    def test_timeout_uses_exact_ecb_history_then_offline_cache(self):
        from tail_index.fx import hk_fx_rates
        xml=b'''<Cube xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
          <Cube time="2026-12-02"><Cube currency="USD" rate="2"/></Cube>
          <Cube time="2026-12-01"><Cube currency="USD" rate="1"/>
          <Cube currency="HKD" rate="8"/><Cube currency="CNY" rate="7"/></Cube></Cube>'''
        with tempfile.TemporaryDirectory() as tmp, patch('tail_index.fx._get_ecb_bytes',
                side_effect=[TimeoutError('read timed out'),xml]) as fetch:
            for _ in range(2):
                rates=hk_fx_rates(tmp,as_of='20261201',now='2026-12-03T09:30Z')
                self.assertEqual(rates['HKD/USD']['rate'],0.125)
                self.assertEqual(rates['HKD/CNY']['quote_date'],'2026-12-01')
                self.assertIn('hist-90d.xml',rates['HKD/USD']['source_url'])
            self.assertEqual(fetch.call_count,2)
        for invalid in (xml.replace(b'12-01',b'11-30'),xml.replace(b'CNY',b'HKD')):
            with tempfile.TemporaryDirectory() as tmp, patch('tail_index.fx._get_ecb_bytes',
                    side_effect=[TimeoutError(),invalid]) as fetch:
                with self.assertRaisesRegex(OSError,'2026-12-01'):
                    hk_fx_rates(tmp,as_of='20261201',now='2026-12-03T09:30Z')
                self.assertFalse(list(Path(tmp).glob('*.json')))

    def test_same_day_when_all_sources_time_out(self):
        from tail_index.fx import hk_fx_rates, ValuationFXUnavailable
        with patch('tail_index.tencent.get_bytes',side_effect=TimeoutError('timeout')), \
                self.assertRaisesRegex(ValuationFXUnavailable,'腾讯'):
            hk_fx_rates(as_of='20261202',now='2026-12-02T09:30Z')

    def test_ccx_hk_basket_and_local_point(self):
        from tail_index.index_reference import load_index_basket,calculate_index_reference
        from tail_index.website import update_website
        from test_website import Session,source
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            item,_=source('CCX/AugmentedData/csv/指数计算清单','CCX45544_指数计算清单_20261023.csv')
            raw='证券代码,证券简称,清单股数,调整后开盘参考价\n00168.HK,A,20,41.42\n220.HK,B,50,8.25\n'.encode()
            item['size']=len(raw)
            session=Session()
            session.directory['files']=[item]
            session.files={item['path']:raw}
            with patch('tail_index.website.required_files',side_effect=lambda d,day:d['files']):
                update_website('20261026',root,session=session)
            basket,dt,_=load_index_basket('CCX45544','20261026',root)
        self.assertEqual(dt,'20261023')
        self.assertEqual(set(basket['报价币种']),{'HKD'})
        self.assertEqual(basket['证券代码'].tolist(),['00168 HK Equity','00220 HK Equity'])
        self.assertTrue(basket['清单交易市场'].eq('港交所').all())
        quote=pd.DataFrame({'PX_LAST':basket['调整后开盘参考价'].tolist(),'CRNCY':'HKD'},index=basket['证券代码'])
        _,summary=calculate_index_reference(basket,quote,'CCX45544 Index',fx_to_usd={'HKD':0.125})
        self.assertAlmostEqual(float(summary['参考点位_HKD']),sum(basket['清单股数']*basket['调整后开盘参考价']))
        self.assertAlmostEqual(float(summary['参考点位_USD']),float(summary['参考点位_HKD'])*0.125)

    def test_snapshot_and_order_native_identity(self):
        from tail_index import tencent
        from tail_index.order_template import resolve_order_identity,read_template_markets
        with patch.object(tencent,'get_bytes',return_value=hk_payload()):
            quotes,notes,_=tencent.equity_snapshot(['00168 HK Equity'],now='2026-12-02T09:15Z')
        q=quotes.loc['00168 HK Equity']
        self.assertEqual(q['CRNCY'],'HKD');self.assertEqual(q['手数单位'],500)
        self.assertEqual(q['LAST_UPDATE_DT'],'2026-12-02')
        identity=resolve_order_identity('00168 HK Equity',q,read_template_markets(ROOT/'输入/境外委托导入模板.xlsx'))
        self.assertEqual((identity['交易市场'],identity['证券代码'],identity['手数单位']),('港交所','00168',500))
        for invalid in [hk_payload(currency='CNY'),hk_payload(code='00169'),hk_payload(lot='0')]:
            with patch.object(tencent,'get_bytes',return_value=invalid),self.assertRaisesRegex(ValueError,'00168'):
                tencent.equity_snapshot(['00168 HK Equity'],now='2026-12-02T09:15Z')

    def test_history_hk_uses_exact_native_day(self):
        from tail_index import tencent
        payload={'code':0,'data':{'hk00168':{'day':[['2026-12-01','41','41.44','42','40'],['2026-12-02','41','41.42','42','40']]}}}
        with patch.object(tencent,'utc_now',return_value=tencent.utc_now('2026-12-02T09:15Z')),patch.object(tencent,'get_bytes',side_effect=[hk_payload(),json.dumps(payload).encode()]):
            rows,notes=tencent.stock_closes(['00168 HK Equity'],'20261201')
        self.assertEqual(rows['00168 HK Equity']['PX_LAST'],41.44)
        self.assertEqual(rows['00168 HK Equity']['币种'],'HKD')
        self.assertEqual(rows['00168 HK Equity']['行情代码'],'hk00168')

    def test_fx_latest_and_historical_exact(self):
        from tail_index.fx import hk_fx_rates
        with patch('tail_index.tencent.get_bytes',return_value=fx_payload()):
            rates=hk_fx_rates(now='2026-12-02T09:30Z')
        self.assertAlmostEqual(rates['HKD/USD']['rate'],1/7.8363)
        self.assertEqual(rates['HKD/CNY']['rate'],0.8497)
        self.assertEqual(rates['USD/CNY']['rate'],6.6611)
        with patch('tail_index.fx._get_ecb_bytes',return_value=ecb_payload()):
            rates=hk_fx_rates(as_of='20261201')
        self.assertEqual(rates['HKD/USD']['rate'],0.125)
        self.assertEqual(rates['HKD/CNY']['rate'],0.875)
        self.assertEqual(rates['USD/CNY']['rate'],7)
        self.assertEqual(rates['HKD/CNY']['quote_date'],'2026-12-01')
        with patch('tail_index.fx._get_ecb_bytes',return_value=ecb_payload('2026-11-30')), self.assertRaisesRegex(ValueError,'2026-12-01'):
            hk_fx_rates(as_of='20261201')

    def test_historical_fx_does_not_reuse_today_or_previous_day(self):
        from tail_index.fx import hk_fx_rates
        with patch('tail_index.fx._get_ecb_bytes',side_effect=OSError('故障')), \
             patch('tail_index.tencent.get_bytes',return_value=fx_payload()) as latest:
            with self.assertRaises(OSError): hk_fx_rates(as_of='20261201',now='2026-12-02T09:30Z')
            latest.assert_not_called()
            current=hk_fx_rates(as_of='20261202',now='2026-12-02T09:30Z')
            self.assertEqual(current['HKD/USD']['quote_date'],'2026-12-02')
            self.assertIn('同日',current['HKD/USD']['fallback_reason'])

    def test_hk_close_gate_and_manual_native(self):
        from tail_index.market import require_completed_session,closing_prices
        require_completed_session('20261202','2026-12-02T16:15:00+08:00',markets={'HK'})
        with self.assertRaisesRegex(ValueError,'尚未完成'):
            require_completed_session('20261202','2026-12-02T16:15:00+08:00',markets={'HK','US'})
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            stock=root/'stock.csv'
            stock.write_text('证券代码,收盘价_原币,币种,价格日期,来源\n168,41.44,HKD,2026-12-01,测试\n',encoding='utf-8-sig')
            idx=root/'index.csv'
            idx.write_text('指数代码,收盘点位,币种,价格日期,来源\nCCX45544,1030.5,HKD,2026-12-01,测试\n',encoding='utf-8-sig')
            iq,sq=closing_prices(root,'20261201',['CCX45544'],{'00168':'00168 HK Equity'},manual_indices=idx,manual_stocks=stock,
                                 stock_currencies={'00168':'HKD'},index_currencies={'CCX45544':'HKD'})
            self.assertEqual(iq.iloc[0]['币种'],'HKD')
            self.assertEqual(sq.iloc[0]['证券代码'],'00168')
            self.assertEqual(sq.iloc[0]['当前价格'],41.44)
            self.assertEqual(sq.iloc[0]['币种'],'HKD')
            with self.assertRaisesRegex(ValueError,'币种'):
                closing_prices(root,'20261201',['CCX45544'],{'00168':'00168 HK Equity'},stock_currencies={'00168':'USD'},index_currencies={'CCX45544':'HKD'})

if __name__=='__main__':unittest.main()

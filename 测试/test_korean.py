"""韩元交易、直接KRW/CNY额度换算及韩国市场导出。"""
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,MagicMock
import pandas as pd
from tail_index.orders import calculate_orders
from tail_index.quota import calculate_quota
from tail_index.order_template import resolve_order_identity


class KoreanTests(unittest.TestCase):
    def test_korean_identity_uses_observed_mic_and_preserves_zeroes(self):
        row=resolve_order_identity('005930 KP Equity',{'ID_MIC_PRIM_EXCH':'XKRX',
            'EQY_PRIM_EXCH_SHRT':'KP'},{'韩国交易所'})
        self.assertEqual(row['证券代码'],'005930')
        self.assertEqual(row['交易市场'],'韩国交易所')

    def test_krw_and_cny_orders_lock_same_integer_units(self):
        basket=pd.DataFrame({'证券代码':['005930 KP Equity','000660 KP Equity'],
            '清单股数':[2,1],'调整后开盘参考价':[10000,20000],
            '调整后开盘参考价_USD':[Decimal(50)/7,Decimal(100)/7]})
        quotes=pd.DataFrame({'PX_LAST':[10000,20000],'CRNCY':['KRW','KRW'],
            'ID_MIC_PRIM_EXCH':['XKRX']*2,'EQY_PRIM_EXCH_SHRT':['KP']*2},
            index=basket['证券代码'])
        a,sa=calculate_orders(basket,quotes,'I Index','金额',2580000,'KRW',
            {'韩国交易所'},usd_cny=7,krw_cny=Decimal('.005'))
        b,sb=calculate_orders(basket,quotes,'I Index','金额',12900,'CNY',
            {'韩国交易所'},usd_cny=7,krw_cny=Decimal('.005'))
        self.assertEqual(sa['指数份数'],64)
        self.assertEqual(sa['指数份数'],sb['指数份数'])
        self.assertEqual(a['委托数量'].tolist(),[128,64])
        self.assertEqual(a['报价币种'].tolist(),['KRW','KRW'])
        self.assertEqual(sa['整数份数对应金额_KRW'],2560000)
        self.assertAlmostEqual(float(sa['定份参考点位_USD']),200/7)
        pd.testing.assert_frame_equal(a,b)
        for amount,ccy in [(4000000,'KRW'),(20000,'CNY')]:
            _,s=calculate_orders(basket,quotes,'I Index','金额',amount,ccy,
                {'韩国交易所'},usd_cny=7,krw_cny=Decimal('.005'))
            self.assertEqual(s['指数份数'],100)

    def test_quota_uses_explicit_cny_occupancy_instead_of_usd_cross(self):
        rows=pd.DataFrame({'指数代码':['I','I'],'指数名称':['指数']*2,
            '证券代码':['A','B'],'权重':[.5,.5],'参考点位':[100,100],
            '每份参考价值USD':[50,50],'每份参考价值CNY':[100,200],
            '理论可用':[1000,600]})
        result,_=calculate_quota(rows,7)
        self.assertEqual(result.iloc[0]['最大可做份数'],3)
        self.assertEqual(result.iloc[0]['最大可做金额（CNY）'],900)
        self.assertEqual(result.iloc[0]['最大可做金额（USD）'],300)

    def test_yahoo_krw_cny_direction_and_distinct_cache(self):
        from tail_index import fx
        self.assertTrue(hasattr(fx,'latest_krw_cny'),'缺少直接KRW/CNY汇率入口')
        ticker=MagicMock()
        ticker.history.return_value=pd.DataFrame({'Close':[.005]},index=pd.to_datetime(['2026-10-29T09:29Z']))
        ticker.get_history_metadata.return_value={'symbol':'KRWCNY=X','currency':'CNY'}
        with tempfile.TemporaryDirectory() as tmp,patch('yfinance.Ticker',return_value=ticker) as factory,\
             patch.object(fx,'_new_session'):
            quote=fx.latest_krw_cny(tmp,now='2026-10-29T09:30Z')
            self.assertEqual(quote['rate'],.005)
            self.assertEqual((quote['base'],quote['quote']),('KRW','CNY'))
            self.assertTrue(Path(quote['snapshot']).name.startswith('KRW_CNY_'))
            self.assertEqual(factory.call_args.args[0],'KRWCNY=X')

    def test_krw_cny_fallback_keeps_actual_pair_and_reason(self):
        from tail_index import fx
        quote={'rate':.005,'base':'KRW','quote':'CNY','provider':'Bloomberg',
            'fetched_at':'2026-10-29T09:30:00Z','symbol':'KRWCNY Curncy'}
        with patch.object(fx,'_yfinance_krw_cny',side_effect=RuntimeError('Yahoo unavailable')),\
             patch.object(fx,'_bloomberg_krw_cny',return_value=quote):
            result=fx.latest_krw_cny()
        self.assertEqual(result['base'],'KRW')
        self.assertTrue(result['fallback_used'])
        self.assertIn('Yahoo unavailable',result['fallback_reason'])

    def test_korean_order_export_and_krw_fill_inverse_round_trip(self):
        import json
        from openpyxl import Workbook,load_workbook
        from tail_index import api
        root=Path(__file__).resolve().parents[1]
        def quotes(tickers,*args,**kwargs):
            rows=[{'PX_LAST':10000,'CRNCY':'KRW' if t.endswith('Equity') else 'USD',
                'LAST_UPDATE_DT':pd.Timestamp.now().strftime('%Y-%m-%d'),
                'ID_MIC_PRIM_EXCH':'XKRX','EQY_PRIM_EXCH_SHRT':'KP','NAME':t} for t in tickers]
            return pd.DataFrame(rows,index=tickers),[],pd.Timestamp.now()
        with tempfile.TemporaryDirectory() as folder,\
             patch('tail_index.index_reference.bloomberg_snapshot',side_effect=quotes),\
             patch('tail_index.fx.latest_usd_cny',return_value={'rate':7.2,'provider':'test'}),\
             patch('tail_index.fx.latest_krw_cny',return_value={'rate':.005,'provider':'test'}):
            result=api.orders(root,'20261029','NU116739','金额',10000000,currency='KRW',output_dir=folder)
            book=load_workbook(result.files[0]);sheet=book['委托信息']
            self.assertEqual(sheet['B2'].value,'韩国交易所')
            self.assertIsInstance(sheet['A2'].value,str)
            self.assertEqual(len(sheet['A2'].value),6)
            book.close()
            record=json.loads(result.files[1].read_text(encoding='utf-8'))
            self.assertIn('KRW/CNY',record['汇率'])
            book=Workbook();book.active.append(['业务日期','证券代码','委托方向','成交数量','成交金额','备注','客户名称'])
            for r in record['成分明细']:
                qty=max(1,int(r['委托数量'])//2)
                book.active.append(['20261029',r['证券代码'],'买入',qty,qty*10000,'NU116739','测试'])
            report=Path(folder)/'定制指数成交回报_20261029.xlsx';book.save(report);book.close()
            inverse=api.inverse(root,str(report),str(result.files[1]),'NU116739','测试',
                                report_currency='KRW',output_dir=folder)
            s=inverse.tables['反算结果'].iloc[0]
            self.assertGreater(s['成交份数'],0)
            self.assertAlmostEqual(float(s['成交点位_KRW'])*.005/7.2,float(s['成交点位_USD']))
            self.assertEqual(inverse.tables['回报换算'].iloc[0]['回报金额币种'],'KRW')


if __name__=='__main__':unittest.main()

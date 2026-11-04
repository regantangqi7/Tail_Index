from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def quotes(tickers,*args,**kwargs):
    rows = []
    for ticker in tickers:
        exchange = ticker.split()[1] if ticker.endswith(' Equity') else 'UW'
        rows.append({'PX_LAST':100.,'CRNCY':'USD','LAST_UPDATE_DT':pd.Timestamp.now().strftime('%Y-%m-%d'),
                     'NAME':ticker,'EQY_PRIM_EXCH_SHRT':exchange,'ID_MIC_PRIM_EXCH':{'UW':'XNGS','UN':'XNYS','US':'XNGS','UP':'ARCX'}[exchange]})
    return pd.DataFrame(rows,index=tickers),[],pd.Timestamp.now()


class ToolTests(unittest.TestCase):
    def test_quota_none_date_uses_taipei_today_and_all_current_indices(self):
        from tail_index.api import quota
        with tempfile.TemporaryDirectory() as folder,patch('tail_index.api.datetime') as clock,\
             patch('tail_index.fx.latest_usd_cny',return_value={'rate':7,'provider':'test'}),\
             patch('tail_index.fx.latest_krw_cny',return_value={'rate':.005,'provider':'test'}):
            clock.now.return_value.strftime.return_value='20261103'
            clock.now.return_value.isoformat.return_value='2026-11-03T09:00:00+08:00'
            result=quota(ROOT,None,output_dir=folder)
            self.assertEqual(len(result.tables['额度汇总']),11)
            self.assertEqual(result.files[0].name,'额度_20261103.xlsx')

    def test_quota_rejects_mismatched_gams_date_before_reading(self):
        from tail_index.api import quota
        with self.assertRaisesRegex(ValueError,'GAMS.*日期'):
            quota(ROOT,'20261103',gams_file='输入/GAMS/GAMS风控额度_20261029.xlsx')

    def test_quota_validates_all_baskets_without_skipping_errors(self):
        from tail_index.api import quota
        with tempfile.TemporaryDirectory() as folder,patch('tail_index.index_reference.load_index_basket',
                side_effect=ValueError('每份股数错误')):
            with self.assertRaisesRegex(ValueError,'每份股数错误'):
                quota(ROOT,'20261029',output_dir=folder)

    def test_quota_korean_index_uses_usd_prices_and_gams_missing_policy(self):
        from tail_index.api import quota
        with tempfile.TemporaryDirectory() as folder,patch('tail_index.fx.latest_usd_cny',return_value={
            'rate':7.2,'provider':'yfinance','quote_date':'2026-10-29'}),patch('tail_index.fx.latest_krw_cny',return_value={
            'rate':.005,'provider':'yfinance','base':'KRW','quote':'CNY','quote_date':'2026-10-29'}):
            result = quota(ROOT,'20261029',output_dir=folder)
        self.assertEqual(len(result.tables['额度汇总']),9)
        row=result.tables['额度汇总'].set_index('指数代码').loc['NU116739']
        self.assertEqual(row['最大可做份数'],0)
        detail=result.tables['成分额度明细']
        kr=detail.loc[detail['指数代码'].eq('NU116739')]
        self.assertEqual(len(kr),8)
        self.assertEqual(kr['理论可用'].notna().sum(),2)
        self.assertAlmostEqual(kr['每份参考价值USD'].sum(),kr['每份参考价值CNY'].sum()/7.2,places=6)
        self.assertTrue(kr['换算汇率_USD每原币'].eq(.005/7.2).all())
        self.assertNotIn('未覆盖指数',result.tables)

    def test_all_korean_stocks_in_gams_give_positive_capacity(self):
        from tail_index.api import quota
        from tail_index.index_reference import load_index_basket
        basket,_,_=load_index_basket('NU116739','20261029',ROOT/'缓存/网站')
        raw=pd.read_excel(ROOT/'输入/GAMS/GAMS风控额度_20261029.xlsx',dtype=object)
        symbols=basket['证券代码'].str.split().str[0]
        additional=pd.DataFrame({'证券代码':list(symbols),'市场名称':['韩国交易所']*len(symbols),
                                 '理论可用':[50000000]*len(symbols)})
        raw=raw.loc[~raw['市场名称'].eq('韩国交易所')]
        raw=pd.concat([raw,additional],ignore_index=True)
        with tempfile.TemporaryDirectory() as folder,patch('tail_index.fx.latest_usd_cny',return_value={
            'rate':7.2,'provider':'yfinance','quote_date':'2026-10-29'}),patch('tail_index.fx.latest_krw_cny',return_value={
            'rate':.005,'provider':'yfinance','base':'KRW','quote':'CNY','quote_date':'2026-10-29'}):
            path=Path(folder)/'GAMS.xlsx';raw.to_excel(path,index=False)
            result=quota(ROOT,'20261029',gams_file=str(path),output_dir=folder)
        row=result.tables['额度汇总'].set_index('指数代码').loc['NU116739']
        self.assertGreater(row['最大可做份数'],0)

    def test_cross_market_same_code_is_not_a_gams_match(self):
        from tail_index.quota import match_gams
        components=pd.DataFrame({'彭博代码':['000660 KP Equity','ABC UW Equity'],
                                  '证券代码':['000660','ABC']})
        raw=pd.DataFrame({'证券代码':['000660','ABC',660],
                          '市场名称':['纳斯达克','纽交所','韩国交易所'],
                          '理论可用':[999,100,200]})
        result=match_gams(components,raw)
        self.assertEqual(result['理论可用'].tolist(),[200,100])
        raw=raw.iloc[:2]
        result=match_gams(components,raw)
        self.assertTrue(pd.isna(result.iloc[0]['理论可用']))

    def test_cny_order_and_actual_format_inverse_round_trip_without_swap(self):
        from tail_index.api import orders,inverse
        from openpyxl import Workbook,load_workbook
        with tempfile.TemporaryDirectory() as folder, \
             patch('tail_index.index_reference.bloomberg_snapshot',side_effect=quotes), \
             patch('tail_index.fx.latest_usd_cny',return_value={'rate':7.2,'provider':'yfinance','quote_date':'2026-10-27'}) as fx:
            result = orders(ROOT,'20261026','NU119053','金额',720000,currency='CNY',output_dir=folder)
            self.assertEqual(float(result.tables['委托摘要'].iloc[0]['目标金额_USD']),100000.)
            fx.assert_called_once()
            self.assertEqual(len(list(Path(folder).glob('*'))),2)
            book = load_workbook(result.files[0]);sheet = book['委托信息']
            self.assertEqual(sheet.max_column,9)
            self.assertEqual(sheet['D2'].value,'MOC')
            book.close()
            record = json.loads(result.files[1].read_text(encoding='utf-8'))
            stock = Path(folder)/'定制指数成交回报_20261026.xlsx'
            book = Workbook()
            book.active.append(['业务日期','证券代码','委托方向','成交数量','成交金额','备注','客户名称'])
            for row in record['成分明细']:
                if row['委托数量']:
                    book.active.append(['20261026',row['证券代码'],'买入',row['委托数量'],row['委托数量']*100,'NU119053','测试客户'])
            book.save(stock)
            answer = inverse(ROOT,str(stock),str(result.files[1]),'NU119053','测试客户',output_dir=folder)
            self.assertTrue(answer.tables['反算结果'].iloc[0]['原委托全部成交'])
            self.assertAlmostEqual(float(answer.tables['反算结果'].iloc[0]['成交点位_USD']),
                                   float(record['计算摘要']['定份参考点位_USD']))

    def test_quota_on_actual_gams_uses_latest_fx_even_for_older_baskets(self):
        from tail_index.api import quota
        with tempfile.TemporaryDirectory() as folder,patch('tail_index.fx.latest_usd_cny',return_value={
            'rate':7.2,'provider':'yfinance','quote_date':'2026-10-27'}) as fx:
            result = quota(ROOT,'20261026',output_dir=folder)
        self.assertGreaterEqual(len(result.tables['额度汇总']),3)
        self.assertTrue(result.tables['额度汇总']['最大可做份数'].ge(0).all())
        fx.assert_called_once()

    def test_required_values_fail_before_live_requests(self):
        from tail_index.api import inventory,orders,reference,inverse
        with patch('tail_index.index_reference.bloomberg_snapshot',side_effect=AssertionError('不应取行情')):
            for fn,args in [(inventory,(ROOT,'')),(orders,(ROOT,'20261026','','金额',None)),
                            (reference,(ROOT,'20261026','')),(inverse,(ROOT,'','','',''))]:
                with self.subTest(fn=fn.__name__),self.assertRaisesRegex(ValueError,'参数区'): fn(*args)

    def test_quota_caps_are_integer_floors_and_missing_zero(self):
        from tail_index.quota import calculate_quota
        data = pd.DataFrame({'指数代码':['I','I'],'指数名称':['测试']*2,'证券代码':['A','B'],
            '权重':[.6,.4],'参考点位':[100.]*2,'理论可用':[1200.,800.]})
        result,_ = calculate_quota(data,2.)
        self.assertEqual(result.iloc[0]['最大可做份数'],10)
        data.loc[1,'理论可用'] = float('nan')
        result,_ = calculate_quota(data,2.,'zero')
        self.assertEqual(result.iloc[0]['最大可做份数'],0)


if __name__=='__main__': unittest.main()

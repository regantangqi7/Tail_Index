from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
import pandas as pd

from tail_index import tencent
from tail_index.fills import infer_report_groups
from tail_index.orders import calculate_orders, export_template
from tail_index.quota import calculate_quota, match_gams, quota_overview
from tail_index.reports import normalize_stock_ticker, raw_execution_rows
from 测试.test_tencent import payload


ROOT = Path(__file__).resolve().parents[1]


class ShareClassTests(unittest.TestCase):
    def components(self):
        return pd.DataFrame([{'指数代码':'I','指数名称':'I','证券代码':'BRK.B',
            '彭博代码':'BRK.B UN Equity','源证券代码':'BRK.B.N','清单日期':'20261224',
            '报价币种':'USD','参考点位':100.,'权重':1.}])

    def test_quota_uses_us_share_class_and_market(self):
        raw=pd.DataFrame([['BRK/B','纽交所',7000],['BRK/A','纽交所',100000],
                          ['BRK/B','多伦多交易所',500]],columns=['证券代码','市场名称','理论可用'])
        for alias in ['BRK.B','BRKB','BRK/B','BRK-B','BRK_B']:
            left=self.components().assign(证券代码=alias)
            matched=match_gams(left,raw)
            row=matched.iloc[0]
            self.assertEqual((row['证券代码'],row['GAMS匹配代码'],row['理论可用']),('BRK/B','BRK/B',7000))
            self.assertEqual(row['源证券代码'],'BRK.B.N')
            self.assertEqual(calculate_quota(matched,7)[0].iloc[0]['最大可做份数'],10)
        other=self.components().assign(证券代码='BRKB',彭博代码='BRKB CN Equity')
        self.assertTrue(pd.isna(match_gams(other,raw).iloc[0]['理论可用']))
        raw.loc[3]=['BRK.B','纽交所',200]
        with self.assertRaisesRegex(ValueError,'重复'):
            match_gams(self.components(),raw)

    def test_invalid_limit_is_distinct_from_no_gams_row_and_zero(self):
        raw=pd.DataFrame([['BRK/B','纽交所',float('nan')]],columns=['证券代码','市场名称','理论可用'])
        for policy in ['zero','block']:
            for gams,reason in [(raw,'理论可用缺失'),(raw.assign(理论可用='#N/A'),'理论可用缺失'),(raw.iloc[:0],'未匹配')]:
                matched=match_gams(self.components(),gams)
                table,checks=calculate_quota(matched,7,policy)
                overview=quota_overview(table,checks,matched).iloc[0]
                self.assertIn(reason,overview['限制因素'])
                self.assertIn('BRK/B',overview['限制因素'])
                self.assertEqual(pd.isna(overview['可新增份数']),policy=='block')
                if policy=='zero': self.assertEqual(overview['可新增份数'],0)
        matched=match_gams(self.components(),raw.assign(理论可用=0))
        table,checks=calculate_quota(matched,7)
        self.assertEqual(quota_overview(table,checks,matched).iloc[0]['状态'],'额度为零')

    def test_ccx_aliases_keep_raw_code_and_prevent_duplicate_orders(self):
        from tail_index.index_reference import load_index_basket
        from 测试.test_ccx_otc import CCXOTCTests
        for source in ('BRKB.N','BRK/B.N','BRK.B.N','BRK-B.N','BRK_B.N'):
            with self.subTest(source=source), TemporaryDirectory() as tmp:
                root=Path(tmp)
                CCXOTCTests().snapshot(root,second=source)
                basket,_,_=load_index_basket('CCX2','20261026',root/'缓存/网站')
                self.assertEqual(basket.iloc[0]['源证券代码'],source)
                self.assertEqual(basket.iloc[0]['证券代码'],'BRK.B UN Equity')
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            CCXOTCTests().snapshot(root,second='BRK.B.N,name,2,10\nBRKB.N')
            with self.assertRaisesRegex(ValueError,'重复'):
                load_index_basket('CCX2','20261026',root/'缓存/网站')

    def test_held_shares_and_manual_closes_use_same_identity(self):
        from tail_index.hedge import position_checks
        from tail_index.market import closing_prices
        idx=pd.DataFrame([dict(客户名称='甲',指数代码='I',指数份数=3)])
        stock=pd.DataFrame([dict(客户名称='甲',指数代码='I',证券代码='BRK/B',证券数量=6)])
        parts=pd.DataFrame([dict(指数代码='I',证券代码='BRK.B UN Equity',每份指数股数=2)])
        self.assertTrue(position_checks(idx,stock,parts).empty)
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'股票.csv'
            path.write_text('证券代码,收盘价USD,价格日期,来源\nBRK.B,10,2026-11-19,测试\n',encoding='utf-8')
            with patch('tail_index.tencent.stock_closes',side_effect=AssertionError('应直接使用本地收盘价')):
                for file in (path,''):
                    _,sq=closing_prices(Path(tmp),'20261119',[],{'BRK/B':'BRK.B UN Equity'},manual_stocks=file)
                    self.assertEqual((sq.iloc[0]['证券代码'],sq.iloc[0]['当前价格']),('BRK/B',10))

    def test_batch_checks_directory_once_and_never_reuses_another_day(self):
        from tail_index import api, website
        from tail_index.index_reference import load_index_basket
        from 测试.test_ccx_otc import CCXOTCTests
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            CCXOTCTests().snapshot(root,second='BRKB.N')
            with patch.object(website,'discover_indices',wraps=website.discover_indices) as discover:
                loaded,_=api.baskets(root,'20261026')
                self.assertEqual(set(loaded),{'CCX1','CCX2'})
                self.assertEqual(discover.call_count,1)
            folder=root/'缓存/网站'
            snap=website.open_snapshot(folder,'20261026')
            with self.assertRaisesRegex(ValueError,'日期'):
                load_index_basket('CCX2','20261027',folder,snapshot=snap)

    def test_real_template_and_inverse_use_same_trade_code(self):
        basket=pd.DataFrame([{'证券代码':'BRK.B UN Equity','清单股数':2,'调整后开盘参考价':10,'报价币种':'USD'}])
        q=pd.DataFrame([{'行情来源':'腾讯财经','腾讯代码':'BRK.B.N','PX_LAST':10,'CRNCY':'USD'}],
                       index=['BRK.B UN Equity'])
        detail,_=calculate_orders(basket,q,'I Index','份数',3,'USD')
        self.assertEqual(detail.iloc[0]['证券代码'],'BRK/B')
        self.assertEqual(detail.iloc[0]['腾讯代码'],'BRK.B.N')
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'test.xlsx'
            export_template(detail,path,ROOT/'输入/境外委托导入模板.xlsx','买入','市价','否')
            book=load_workbook(path,read_only=True)
            try:
                values=list(book['委托信息'].values)[1]
                self.assertEqual((values[0],values[1],values[5]),('BRK/B','纽交所',6))
            finally:
                book.close()
        row=dict(业务日期='20261224',委托序号=1,委托类型='报单委托',证券代码='BRK/B',
                 交易市场='纽交所',委托方向='买入',委托数量=6,成交数量=6,成交金额=60,备注='CCX1_1',币种='USD')
        stocks,_=raw_execution_rows(Path('test.xlsx'),'20261224',{'CCX1'},source_rows=[(2,row)])
        result=infer_report_groups(stocks,{'CCX1':basket})
        self.assertEqual(result['逐笔反算'].iloc[0]['成交份数'],3)
        self.assertEqual(result['成分反算'].iloc[0]['证券代码'],'BRK/B')

    def test_aliases_preserve_class_and_quote_validation(self):
        from tail_index.order_template import resolve_order_identity
        for alias in ('BRK.B','BRKB','BRK/B','BRK-B','BRK_B'):
            self.assertEqual(normalize_stock_ticker(alias,'纽交所','USD'),'BRK/B')
        self.assertEqual(normalize_stock_ticker('BRKR','纳斯达克','USD'),'BRKR')
        self.assertEqual(normalize_stock_ticker('BRK/A','纽交所','USD'),'BRK/A')
        quote={'ID_MIC_PRIM_EXCH':'XNYS','EQY_PRIM_EXCH_SHRT':'UN'}
        self.assertEqual(resolve_order_identity('BRK.B UN Equity',quote)['证券代码'],'BRK/B')
        raw=payload('usBRK.B','BRK.B.N','2026-12-23 16:00:00')
        with patch.object(tencent,'get_bytes',return_value=raw) as fetch:
            quotes,_,_=tencent.equity_snapshot(['BRK/B US Equity'],now='2026-12-24T01:00Z')
            self.assertTrue(fetch.call_args.args[0].endswith('usBRK.B'))
            self.assertEqual(quotes.iloc[0]['腾讯代码'],'BRK.B.N')
        with self.assertRaisesRegex(ValueError,'冲突'):
            tencent.us_market('BRK/B US Equity','BRK.A.N')

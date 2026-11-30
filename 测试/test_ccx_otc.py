import io,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
from tail_index.website import update_website
from tail_index.index_reference import load_index_basket

ROOT=Path(__file__).resolve().parents[1]


class CCXOTCTests(unittest.TestCase):
    def snapshot(self,root,second='OTHER.ZZ',bad_price=False):
        from 测试.test_website import Session,source
        session=Session();session.directory['files']=[];session.files={}
        for code,ticker in [('CCX1','LKNCY.OO'),('CCX2',second)]:
            item,_=source('CCX/AugmentedData/csv/指数计算清单',code+'_指数计算清单_20261023.csv')
            price=-1 if bad_price and code=='CCX1' else 10
            raw=f'证券代码,证券简称,清单股数,调整后开盘参考价\n{ticker},name,2,{price}\n'.encode()
            item['size']=len(raw);session.directory['files'].append(item);session.files[item['path']]=raw
        with patch('tail_index.website.required_files',side_effect=lambda d,day:d['files']):
            update_website('20261026',root/'缓存/网站',session=session)

    def test_otc_suffix_preserves_source_and_matches_gams(self):
        from tail_index.quota import match_gams
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.snapshot(p)
            b,_,_=load_index_basket('CCX1','20261026',p/'缓存/网站')
            self.assertEqual(b.iloc[0]['证券代码'],'LKNCY US Equity')
            self.assertEqual(b.iloc[0]['源证券代码'],'LKNCY.OO')
            self.assertEqual(b.iloc[0]['报价币种'],'USD')
            c=b.copy();c['彭博代码']=c['证券代码'];c['证券代码']='LKNCY'
            g=pd.DataFrame([{'证券代码':'LKNCY','市场名称':'Pink粉单市场','理论可用':100000}])
            self.assertEqual(match_gams(c,g).iloc[0]['理论可用'],100000)

    def test_batch_isolates_unknown_index_but_explicit_requests_still_stop(self):
        from tail_index.api import baskets
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.snapshot(p)
            loaded,sources=baskets(p,'20261026',skip_unmapped=True)
            self.assertEqual(set(loaded),{'CCX1'})
            e=sources.loc[sources['未映射原因'].notna()].iloc[0]
            self.assertEqual(e['指数代码'],'CCX2');self.assertIn('OTHER.ZZ',e['未映射证券代码'])
            with self.assertRaisesRegex(ValueError,'尚未映射'):baskets(p,'20261026',['CCX2'])
            with self.assertRaisesRegex(ValueError,'尚未映射'):baskets(p,'20261026')

    def test_new_otc_symbols_automatically_map_but_unknown_suffix_still_stops(self):
        from tail_index.api import baskets
        from tail_index.quota import match_gams
        for ticker in ('TCEHY.OO','FUTUREX.OO'):
            with self.subTest(ticker=ticker), tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp);self.snapshot(p,second=ticker)
                loaded,sources=baskets(p,'20261026',skip_unmapped=True)
                self.assertEqual(set(loaded),{'CCX1','CCX2'})
                row=loaded['CCX2'].iloc[0]
                symbol=ticker.split('.')[0]
                self.assertEqual(row['证券代码'],symbol+' US Equity')
                self.assertEqual(row['清单交易市场'],'粉单市场')
                self.assertEqual(row['源证券代码'],ticker)
                self.assertEqual(row['报价币种'],'USD')
                c=loaded['CCX2'].copy();c['彭博代码']=c['证券代码'];c['证券代码']=symbol
                g=pd.DataFrame([{'证券代码':symbol,'市场名称':'粉单市场','理论可用':100000}])
                self.assertEqual(match_gams(c,g).iloc[0]['理论可用'],100000)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.snapshot(p,bad_price=True)
            with self.assertRaisesRegex(ValueError,'正有限'):baskets(p,'20261026',skip_unmapped=True)

    def test_new_otc_order_uses_quote_market_and_rejects_non_otc(self):
        from tail_index.orders import calculate_orders,export_template
        from tail_index.index_reference import calculate_index_reference
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.snapshot(p,second='TCEHY.OO')
            basket,_,_=load_index_basket('CCX2','20261026',p/'缓存/网站')
            for venue in ('PS','PK'):
                quotes=pd.DataFrame([{'PX_LAST':10,'CRNCY':'USD','行情来源':'腾讯财经','腾讯代码':'TCEHY.'+venue}],index=['TCEHY US Equity'])
                detail,_=calculate_orders(basket,quotes,'CCX2 Index','份数',3,'USD',{'粉单市场'})
                self.assertEqual(detail.iloc[0]['交易市场'],'粉单市场')
                self.assertEqual(detail.iloc[0]['委托数量'],6)
                path=p/f'orders_{venue}.xlsx'
                export_template(detail,path,ROOT/'输入/境外委托导入模板.xlsx','买入','市价','否')
                b=load_workbook(path,data_only=True)
                self.assertEqual(b['委托信息']['B2'].value,'粉单市场')
                b.close()
            quotes.loc['TCEHY US Equity','腾讯代码']='TCEHY.OQ'
            with self.assertRaisesRegex(ValueError,'市场.*冲突|冲突.*市场'):
                calculate_index_reference(basket,quotes,'CCX2 Index')
            with self.assertRaisesRegex(ValueError,'市场.*冲突|冲突.*市场'):
                calculate_orders(basket,quotes,'CCX2 Index','份数',3,'USD')
            quotes=pd.DataFrame([{'PX_LAST':10,'CRNCY':'USD','ID_MIC_PRIM_EXCH':'XNYS','EQY_PRIM_EXCH_SHRT':'UN'}],index=['TCEHY US Equity'])
            with self.assertRaisesRegex(ValueError,'市场.*冲突|冲突.*市场'):
                calculate_orders(basket,quotes,'CCX2 Index','份数',3,'USD')

    def test_inventory_adjustment_prefers_explicit_otc_basket_market(self):
        from tail_index.adjustments import inventory_suggestions
        from openpyxl import Workbook
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.snapshot(p,second='TCEHY.OO')
            tables={'客户指数持仓':pd.DataFrame([['甲','CCX2',10]],columns=['客户名称','指数代码','指数份数']),
                    '客户指数股票持仓':pd.DataFrame([['甲','CCX2','TCEHY',5]],columns=['客户名称','指数代码','证券代码','证券数量']),
                    '股票成交':pd.DataFrame([['TCEHY','纳斯达克',pd.Timestamp('2026-10-26'),2]],columns=['证券代码','交易市场','日期','源行']),
                    '汇总股票持仓':pd.DataFrame([['TCEHY',5]],columns=['证券代码','证券数量'])}
            # Test fixture is dated Oct23, explicitly pass the equivalent Oct23 coefficients
            basket,_,_=load_index_basket('CCX2','20261026',p/'缓存/网站')
            components=pd.DataFrame([{'指数代码':'CCX2','证券代码':'TCEHY','每份指数股数':basket.iloc[0]['清单股数'],
                                      '市场组':'US','清单交易市场':basket.iloc[0]['清单交易市场']}])
            path=p/'position.xlsx';b=Workbook();s=b.active
            s.append(['日期','组合编号','证券代码','交易市场','证券类别','当前数量'])
            s.append(['20261026','600180','TCEHY','纳斯达克','股票',5]);b.save(path);b.close()
            orders,_=inventory_suggestions(p,'20261026',tables,components,position_file=path)
            self.assertEqual(tables['建议调整汇总'].iloc[0]['交易市场'],'粉单市场')
            self.assertEqual(orders.iloc[0]['交易市场'],'粉单市场')
            self.assertEqual(orders.iloc[0]['委托数量'],15)

    def test_real_november19_cache_loads_all_35_indices(self):
        from tail_index.api import baskets
        loaded,_=baskets(ROOT,'20261119')
        self.assertEqual(len(loaded),35)
        for code in ['CCX45507','CCX45508','CCX45509']:
            self.assertIn('LKNCY US Equity',loaded[code]['证券代码'].tolist())

    def test_otc_routes_to_pink_market_and_exports_with_verified_identity(self):
        from tail_index.order_template import resolve_order_identity
        from tail_index.orders import calculate_orders,export_template
        from openpyxl import load_workbook
        for mic,primary in [('PINX','PQ'),('PINX','UV'),('OTCM','PQ'),('OOTC','UV')]:
            with self.subTest(mic=mic,primary=primary):
                q={'ID_MIC_PRIM_EXCH':mic,'EQY_PRIM_EXCH_SHRT':primary}
                r=resolve_order_identity('LKNCY US Equity',q,{'粉单市场'})
                self.assertEqual(r['交易市场'],'粉单市场')
                self.assertEqual(r['彭博主交易所'],primary)
        from tail_index.quota import security_market_group
        self.assertEqual(security_market_group('OTHER PQ Equity'),'US')
        self.assertEqual(resolve_order_identity('OTHER PQ Equity',{'ID_MIC_PRIM_EXCH':'PINX','EQY_PRIM_EXCH_SHRT':'PQ'},
                                               {'粉单市场'})['交易市场'],'粉单市场')
        with self.assertRaisesRegex(ValueError,'冲突'):
            resolve_order_identity('LKNCY US Equity',{'ID_MIC_PRIM_EXCH':'PINX','EQY_PRIM_EXCH_SHRT':'UW'})
        with self.assertRaisesRegex(ValueError,'冲突'):
            resolve_order_identity('LKNCY US Equity',{'ID_MIC_PRIM_EXCH':'XNAS','EQY_PRIM_EXCH_SHRT':'UW'})
        basket=pd.DataFrame([{'证券代码':'LKNCY US Equity','清单股数':2,'调整后开盘参考价':10}])
        quotes=pd.DataFrame([{'PX_LAST':10,'CRNCY':'USD','ID_MIC_PRIM_EXCH':'PINX','EQY_PRIM_EXCH_SHRT':'PQ'}],index=['LKNCY US Equity'])
        detail,_=calculate_orders(basket,quotes,'CCX1 Index','份数',3,'USD',{'粉单市场'})
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'orders.xlsx';export_template(detail,p,ROOT/'输入/境外委托导入模板.xlsx','买入','市价','否')
            b=load_workbook(p,data_only=True)
            self.assertEqual(b['委托信息']['A2'].value,'LKNCY')
            self.assertEqual(b['委托信息']['B2'].value,'粉单市场')
            self.assertEqual(b['委托信息']['F2'].value,6)
            b.close()

    def test_quota_reports_unmapped_index_without_partial_basket(self):
        from tail_index.api import quota
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.snapshot(p)
            g=p/'GAMS.xlsx'
            pd.DataFrame([{'证券代码':'LKNCY','市场名称':'Pink粉单市场','理论可用':100000}]).to_excel(g,index=False)
            with patch('tail_index.quota.load_quota_inventory',return_value=(pd.DataFrame(),pd.DataFrame())),patch('tail_index.fx.latest_usd_cny',return_value={'rate':7}):
                result=quota(p,'20261026',gams_file=g)
            self.assertEqual(result.tables['未映射指数'].iloc[0]['指数代码'],'CCX2')
            self.assertEqual(set(result.tables['额度汇总']['指数代码']),{'CCX1'})

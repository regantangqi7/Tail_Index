from decimal import Decimal
from pathlib import Path
import pandas as pd
import unittest
from tail_index.orders import calculate_orders
from tail_index.fills import infer_report_groups
from tail_index import api

class HKWorkflowTests(unittest.TestCase):
    def test_hkd_native_integer_amount_and_cny_conversion(self):
        basket=pd.DataFrame({'证券代码':['00168 HK Equity','00220 HK Equity'],
                             '清单股数':[2,1],'调整后开盘参考价':[10,20],
                             '报价币种':['HKD','HKD']})
        quotes=pd.DataFrame([{'PX_LAST':10,'CRNCY':'HKD','行情来源':'腾讯财经','腾讯代码':'00168','手数单位':100},
                             {'PX_LAST':20,'CRNCY':'HKD','行情来源':'腾讯财经','腾讯代码':'00220','手数单位':50}],
                            index=basket['证券代码'])
        detail,s=calculate_orders(basket,quotes,'CCX1 Index','金额',4000,'HKD',{'港交所'},usd_cny=7.8,hkd_cny=1)
        self.assertEqual(s['指数份数'],100)
        self.assertEqual(s['定份参考点位_HKD'],40)
        self.assertEqual(s['整数份数对应金额_HKD'],4000)
        self.assertEqual(detail['证券代码'].tolist(),['00168','00220'])
        self.assertEqual(detail['委托数量'].tolist(),[200,100])
        _,s2=calculate_orders(basket,quotes,'CCX1 Index','金额',4000,'CNY',{'港交所'},usd_cny=7.8,hkd_cny=1)
        self.assertEqual(s2['指数份数'],100)

    def test_native_inverse_mixed_usd_hkd_never_mislabels(self):
        D=Decimal
        stocks=pd.DataFrame([
            ['CCX1','CCX1_1_甲','甲','买入','00168',D(10),D(100),'港交所','HKD'],
            ['NU1','NU1_1_甲','甲','买入','AAA',D(10),D(200),'纳斯达克','USD']],
            columns=['指数代码','备注','客户名称','买卖方向','证券代码','交易数量','交易金额','交易市场','币种'])
        baskets={
            'CCX1':pd.DataFrame({'证券代码':['00168 HK Equity'],'清单股数':[1],'报价币种':['HKD']}),
            'NU1':pd.DataFrame({'证券代码':['AAA UW Equity'],'清单股数':[1],'报价币种':['USD']})}
        tables=infer_report_groups(stocks,baskets)
        r=tables['逐笔反算'].set_index('指数代码')
        self.assertEqual(r.loc['CCX1','成交点位_HKD'],10)
        self.assertTrue(pd.isna(r.loc['CCX1','成交点位_USD']))
        self.assertEqual(r.loc['NU1','成交点位_USD'],20)
        self.assertEqual(r.loc['CCX1','成交份数'],10)

    def test_hkd_and_usd_split_basket_policy(self):
        self.assertEqual(api.require_supported_basket('HK',pd.DataFrame({'报价币种':['HKD']})),'HKD')
        with self.assertRaises(ValueError):
            api.require_supported_basket('mixed',pd.DataFrame({'报价币种':['HKD','USD']}))
        with self.assertRaises(ValueError):
            api.require_supported_basket('KR',pd.DataFrame({'报价币种':['KRW']}))


    def test_hkd_board_lot_rounding_and_small_order_rejected(self):
        basket=pd.DataFrame({'证券代码':['00168 HK Equity'],'清单股数':[2.6],'调整后开盘参考价':[10],'报价币种':['HKD']})
        quotes=pd.DataFrame([{'PX_LAST':10,'CRNCY':'HKD','行情来源':'腾讯财经','腾讯代码':'00168','手数单位':100}],index=basket['证券代码'])
        detail,s=calculate_orders(basket,quotes,'CCX1 Index','份数',100,'HKD',{'港交所'},usd_cny=7.8,hkd_cny=1)
        self.assertEqual(detail.iloc[0]['委托数量'],300)
        self.assertEqual(detail.iloc[0]['手数单位'],100)
        with self.assertRaisesRegex(ValueError,'整手'):
            calculate_orders(basket,quotes,'CCX1 Index','份数',1,'HKD',{'港交所'},usd_cny=7.8,hkd_cny=1)

    def test_adjustment_whole_lot_export_does_not_overshoot(self):
        from tail_index.adjustments import hk_lot_adjustment_orders
        o=pd.DataFrame([{'证券代码':'00168','交易市场':'港交所','委托方向':'买入','委托数量':149,'沽空标识':'否'},
                        {'证券代码':'00220','交易市场':'港交所','委托方向':'卖出','委托数量':49,'沽空标识':'是'},
                        {'证券代码':'AMZN','交易市场':'纳斯达克','委托方向':'买入','委托数量':1,'沽空标识':'否'}])
        orders,audit=hk_lot_adjustment_orders(o,{'00168':100,'00220':50})
        self.assertEqual(orders['委托数量'].tolist(),[100,1])
        self.assertEqual(audit['未导出零碎股数'].tolist(),[49,49])


    def test_inventory_preview_does_not_repeat_historical_hedge_flags(self):
        from tail_index.notebooks import show
        from unittest.mock import patch
        from IPython.display import Markdown
        result=api.Result({'调整导入说明':pd.DataFrame([{'导入状态':'已处理'}]),
            '建议调整汇总':pd.DataFrame([{'证券代码':'00168','建议调整股数':0}]),
            '对冲检查':pd.DataFrame([{'证券代码':'00168','提示':'历史对冲异常'}]),
            '双回报核对':pd.DataFrame([{'匹配依据':'对冲份数差异匹配'}]),
            '对冲持仓检查':pd.DataFrame()},[],'已完成')
        with patch('IPython.display.display') as mock:
            show(result,Path.cwd())
        texts=' '.join(x.args[0].data for x in mock.call_args_list if isinstance(x.args[0],Markdown))
        self.assertIn('无需重复调仓',texts)
        self.assertNotIn('请核查指数份数与对冲差异',texts)
        self.assertNotIn('历史成交核查**：',texts)

    def test_tracking_show_decomposition_precedes_current_checks_and_ranks_indices(self):
        from tail_index.notebooks import show
        from unittest.mock import patch
        from IPython.display import Markdown
        result=api.Result({'损益汇总':pd.DataFrame([{'项目':'业务累计','累计盈亏USD':-10}]),
            '各币种损益':pd.DataFrame([{'币种':'HKD','累计盈亏USD':-10}]),
            '汇总指数跟踪':pd.DataFrame([{'指数代码':'A','业务累计盈亏USD':1},{'指数代码':'B','业务累计盈亏USD':-11}]),
            '对冲持仓检查':pd.DataFrame()},[],'已完成')
        with patch('IPython.display.display') as mock:
            show(result,Path.cwd())
        texts=[x.args[0].data for x in mock.call_args_list if isinstance(x.args[0],Markdown)]
        self.assertIn('损益分解',texts[1])
        self.assertTrue(any('逐指数损益贡献' in x for x in texts))


    def test_stock_attribution_aggregates_shared_components_and_adjustments(self):
        from tail_index.tracking import security_pnl_breakdown
        detail=pd.DataFrame([{'证券代码':'A','币种':'USD','正股已实现盈亏USD':5,'正股未实现盈亏USD':3,'正股累计盈亏USD':8},
                             {'证券代码':'A','币种':'USD','正股已实现盈亏USD':-2,'正股未实现盈亏USD':-4,'正股累计盈亏USD':-6}])
        overlay=pd.DataFrame([{'证券代码':'A','币种':'USD','调整类型':'对冲调整','已实现盈亏USD':0,'未实现盈亏USD':-5,'累计盈亏USD':-5}])
        result=security_pnl_breakdown({'客户逐股偏差':detail,'未分配调整损益':overlay})
        self.assertEqual(result.iloc[0]['已归属股票累计盈亏USD'],2)
        self.assertEqual(result.iloc[0]['独立对冲调整累计盈亏USD'],-5)
        self.assertEqual(result.iloc[0]['股票合计累计盈亏USD'],-3)


    def test_legacy_order_confirmation_uses_hkd_raw_report_native_price(self):
        from openpyxl import Workbook
        import tempfile,json
        from tail_index.reports import sha256
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);order=root/'orders.xlsx';order.write_bytes(b'original')
            path=root/'orders.json'
            record={'schema':'tail-index-order-v2','指数代码':'CCX1','指数原币':'HKD','清单日期':'20261201',
                    '方向':'买入','委托文件':order.name,'委托SHA256':sha256(order),
                    '计算摘要':{'指数份数':100},'成分明细':[{'证券代码':'00168','交易市场':'港交所','每份股数':'2','委托数量':200}],
                    '汇率':{'HKD/CNY':{'rate':.9},'USD/CNY':{'rate':7.2}}}
            path.write_text(json.dumps(record,ensure_ascii=False),encoding='utf8')
            b=Workbook();sh=b.active
            sh.append(['业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'])
            sh.append(['20261201','1','报单委托','168','港交所','买入',200,200,2000,'CCX1_1_甲','HKD'])
            source=root/'境外现货委托明细20261201.xlsx';b.save(source);b.close()
            r=api.inverse(root,source,path,'CCX1_1_甲','甲',output_dir=root)
            result=r.tables['反算结果'].iloc[0]
            self.assertEqual(result['成交份数'],100)
            self.assertEqual(result['成交点位_HKD'],20)
            self.assertEqual(result['成交点位_USD'],Decimal('2.5'))


    def test_quota_api_uses_hkd_cny_and_native_principal(self):
        import tempfile
        from unittest.mock import patch
        D=Decimal
        basket=pd.DataFrame({'证券代码':['00168 HK Equity'],'清单股数':[2.0],'调整后开盘参考价':[10.0],
                             '报价币种':['HKD']})
        basket.attrs.update({'清单日期':'20261201','指数名称':'CCX1','校验口径':{'供应商':'ccx'}})
        trades=pd.DataFrame([{'客户名称':'甲','指数代码':'CCX1','交易份数':D(10),'交易金额':D(400),
                              '买卖方向':'卖出','币种':'HKD','日期':pd.Timestamp('2026-12-01')}])
        rates={k:{'rate':v,'provider':'test'} for k,v in [('HKD/CNY',.9),('USD/CNY',7.2),('HKD/USD',.125)]}
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);g=root/'GAMS.xlsx'
            pd.DataFrame([{'证券代码':168,'市场名称':'港交所','理论可用':10000}]).to_excel(g,index=False)
            with patch('tail_index.api.baskets',return_value=({'CCX1':basket},pd.DataFrame())),                 patch('tail_index.quota.load_quota_inventory',return_value=(trades,pd.DataFrame())),                 patch('tail_index.api.hk_rates',return_value=rates):
                r=api.quota(root,'20261201',gams_file=g,output_dir=root)
            out=r.tables['额度汇总'].iloc[0]
            self.assertEqual(out['指数币种'],'HKD')
            self.assertEqual(out['最大可做份数'],555)
            self.assertEqual(out['最大可做金额_原币'],11100)
            self.assertEqual(r.tables['库存成本占用'].iloc[0]['已占用成本CNY'],360)

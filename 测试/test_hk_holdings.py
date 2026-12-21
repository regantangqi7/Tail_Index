from decimal import Decimal as D
import unittest
import pandas as pd
from tail_index.reports import Reports
from tail_index.holdings import build_holdings, fifo_index_principal, moving_average_pnl
from tail_index.tracking import value_and_track

class MixedCurrencyHoldingsTests(unittest.TestCase):
    def data(self, include_adjustment=True):
        indices=pd.DataFrame([
            ['甲','U','U','买入',10,D('1000'),'USD'],
            ['乙','H','H','买入',10,D('8000'),'HKD'],
        ],columns=['客户名称','指数代码','指数名称','买卖方向','交易份数','交易金额','币种'])
        stocks=pd.DataFrame([
            ['甲','U','AAA','买入',10,D('1000'),'USD'],
            ['乙','H','00001','买入',10,D('8000'),'HKD'],
        ],columns=['客户名称','指数代码','证券代码','买卖方向','交易数量','交易金额','币种'])
        adjustments=pd.DataFrame([
            ['对冲调整','00001','买入',1,D('900'),'HKD'],
            ['组合迁移','AAA','买入',1,D('110'),'USD'],
            ['组合迁移','AAA','卖出',1,D('112'),'USD'],
        ],columns=['调整类型','证券代码','买卖方向','交易数量','交易金额','币种']) if include_adjustment else None
        components=pd.DataFrame([['U','AAA',1],['H','00001',1]],
                                columns=['指数代码','证券代码','每份指数股数'])
        iq=pd.DataFrame([['U',110,'USD'],['H',880,'HKD']],columns=['指数代码','参考点位','币种'])
        sq=pd.DataFrame([['AAA','AAA',112,'USD'],['00001','00001',920,'HKD']],
                        columns=['证券代码','证券名称','当前价格','币种'])
        return Reports(indices,stocks,pd.DataFrame(),pd.DataFrame(),adjustment_trades=adjustments),components,iq,sq

    def test_tracking_offline_keeps_native_and_blanks_combined_usd(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from tail_index import api
        reports,_,iq,sq=self.data(False)
        reports.stock_trades['日期']=pd.Timestamp('2026-11-30')
        baskets={}
        for code,ticker,currency in [('H','00001 HK Equity','HKD'),('U','AAA US Equity','USD')]:
            basket=pd.DataFrame([{'证券代码':ticker,'报价币种':currency,'证券简称':ticker,'清单股数':1}])
            basket.attrs['清单日期']='20261201'
            baskets[code]=basket
        with tempfile.TemporaryDirectory() as tmp, patch.object(api,'reports',return_value=reports), \
                patch.object(api,'baskets',return_value=(baskets,pd.DataFrame())), \
                patch('tail_index.market.closing_prices',return_value=(iq,sq)), \
                patch('tail_index.fx._get_ecb_bytes',side_effect=TimeoutError('read timed out')):
            result=api.tracking(Path(tmp),'20261201')
            tables=result.tables
            pnl=tables['各币种损益'].query("项目 == '业务合计'").set_index('币种')
            self.assertEqual(pnl.loc['HKD','累计盈亏_原币'],400)
            self.assertTrue(pd.isna(pnl.loc['HKD','累计盈亏USD']))
            self.assertEqual(pnl.loc['USD','累计盈亏USD'],20)
            self.assertTrue(pd.isna(tables['损益汇总'].iloc[0]['累计盈亏USD']))
            self.assertTrue(pd.isna(tables['收盘行情'].set_index('代码').loc['00001','收盘价格USD']))
            self.assertIn('HKD/USD',tables['业务盈利'].iloc[0]['说明'])
            self.assertNotIn('缺官方指数点位',tables['业务盈利'].iloc[0]['说明'])
            self.assertIn('HKD_FX_20261201.json',result.message)
            saved=pd.read_excel(result.files[0],sheet_name='业务盈利')
            self.assertTrue(pd.isna(saved.iloc[0]['金额USD']))
            self.assertFalse((Path(tmp)/'缓存/汇率/HKD_FX_20261201.json').exists())
            from tail_index.notebooks import show
            from IPython.display import Markdown
            with patch('IPython.display.display') as display:
                show(result,Path(tmp))
            text=''.join(call.args[0].data for call in display.call_args_list if isinstance(call.args[0],Markdown))
            self.assertIn('HKD_FX_20261201.json',text)
            self.assertIn('按原币核对业务损益',text)
            cache=Path(tmp)/'缓存/汇率/HKD_FX_20261201.json'
            cache.parent.mkdir(parents=True,exist_ok=True)
            cache.write_text('{}',encoding='utf8')
            with self.assertRaisesRegex(ValueError,'不能用于估值'):
                api.tracking(Path(tmp),'20261201')

    def test_offline_adjustments_and_hkd_only(self):
        reports,components,iq,sq=self.data()
        result=value_and_track(reports,components,iq,sq,'20261201',allow_missing_fx=True)
        adj=result['调整后逐股持仓'].set_index('证券代码').loc['00001']
        self.assertEqual(adj['调整后股票市值_原币'],10120)
        self.assertTrue(pd.isna(adj['调整后股票市值USD']))
        reports,components,iq,sq=self.data(False)
        reports.stock_trades=reports.stock_trades.iloc[1:]
        reports.index_trades=reports.index_trades.iloc[1:]
        only=value_and_track(reports,components.iloc[1:],iq.iloc[1:],sq.iloc[1:],'20261201',allow_missing_fx=True)
        self.assertTrue(only['各币种损益']['换算汇率_USD每原币'].isna().all())
        self.assertTrue(only['损益汇总']['累计盈亏USD'].isna().all())

    def test_native_inventory_and_fifo_not_labeled_usd(self):
        reports,*_=self.data()
        tables=build_holdings(reports)
        p=tables['汇总指数持仓'].set_index('指数代码')
        self.assertEqual(p.loc['H','币种'],'HKD')
        self.assertEqual(p.loc['H','剩余名义本金_原币'],8000)
        self.assertTrue(pd.isna(p.loc['H','剩余名义本金USD']))
        self.assertEqual(p.loc['U','剩余名义本金USD'],1000)
        self.assertEqual(p.loc['U','剩余名义本金_原币'],1000)
        s=tables['汇总股票持仓'].set_index('证券代码')
        self.assertEqual(s.loc['00001','证券数量'],11)
        self.assertEqual(s.loc['00001','买入金额_原币'],8900)
        self.assertTrue(pd.isna(s.loc['00001','买入金额USD']))
        _,lots,_=fifo_index_principal(reports.index_trades)
        h=lots.loc[lots['指数代码'].eq('H')].iloc[0]
        self.assertEqual(h['初始名义本金_原币'],8000)
        self.assertTrue(pd.isna(h['初始名义本金USD']))

    def test_valuation_currency_conversion_and_decomposed_summary(self):
        reports,components,iq,sq=self.data()
        r=value_and_track(reports,components,iq,sq,'20261201',fx_to_usd={'HKD':D('0.125')})
        h=r['汇总指数跟踪'].set_index('指数代码').loc['H']
        # HKD stock gain 1200, index gain 800; business 400 HKD => 50 USD.
        self.assertEqual(h['正股累计盈亏_原币'],1200)
        self.assertEqual(h['业务累计盈亏_原币'],400)
        self.assertEqual(h['业务累计盈亏USD'],50)
        self.assertEqual(h['指数市值USD'],1100)
        self.assertEqual(h['剩余名义本金USD'],1000)
        # USD base 20, HKD base 50, HKD adjust 20*0.125, USD migration 2.
        self.assertEqual(r['业务损益总览'].iloc[0]['调整后业务累计盈亏USD'],D('74.5'))
        s=r['损益汇总'].set_index('项目')
        self.assertEqual(s.loc['正股对冲','累计盈亏USD'],270)
        self.assertEqual(s.loc['客户指数（公司反向）','累计盈亏USD'],-200)
        self.assertEqual(s.loc['业务合计','累计盈亏USD'],D('74.5'))
        a=r['未分配调整损益'].set_index('证券代码').loc['00001']
        self.assertEqual(a['累计盈亏_原币'],20)
        self.assertEqual(a['累计盈亏USD'],D('2.5'))
        self.assertIn('各币种损益',r)
        self.assertEqual(next(iter(r)), '损益汇总')

    def test_combined_stock_realization_and_overlay_bridge(self):
        reports,components,iq,sq=self.data()
        # The HKD adjustment closes the assigned shares. Portfolio migration is flat.
        reports.adjustment_trades.loc[0,['买卖方向','交易数量','交易金额']]=['卖出',10,D('9000')]
        result=value_and_track(reports,components,iq,sq,'20261201',fx_to_usd={'HKD':D('0.125')})
        summary=result['损益汇总'].set_index('项目')
        actual=summary.loc['实际正股合计']
        self.assertEqual(actual['已实现盈亏USD'],127)
        self.assertEqual(actual['未实现盈亏USD'],120)
        self.assertEqual(summary.loc['业务合计','已实现盈亏USD'],127)
        self.assertEqual(summary.loc['业务合计','累计盈亏USD'],47)
        by_stock=result['逐股损益贡献'].set_index('证券代码')
        self.assertEqual(by_stock.loc['00001','股票合计已实现盈亏USD'],125)
        self.assertEqual(by_stock.loc['00001','股票合计未实现盈亏USD'],0)
        overlay=result['未分配调整损益'].set_index('证券代码').loc['00001']
        self.assertEqual(overlay['净股数'],-10)
        self.assertEqual(overlay['调整净现金流_原币'],9000)
        self.assertEqual(overlay['调整收盘市值_原币'],-9200)
        self.assertEqual(overlay['累计盈亏USD'],-25)
        self.assertEqual(summary.loc['独立对冲调整','口径'],'归属明细')

    def test_stock_book_uses_order_completion_times_and_paired_migration_cash(self):
        from tail_index.tracking import _actual_stock_pnl
        stocks=pd.DataFrame([
            ['A','买入',10,100,1,'2026-11-12T09:31:00-05:00'],
            ['A','买入',10,200,2,'2026-11-12T09:33:00-05:00'],
        ],columns=['证券代码','买卖方向','交易数量','交易金额','源行','末次成交时间_市场'])
        adjustments=pd.DataFrame([
            ['A','卖出',10,140,3,'2026-11-12T09:32:00-05:00','对冲调整'],
            ['A','卖出',10,210,4,'2026-11-12T09:34:00-05:00','组合迁移'],
            ['A','买入',10,209,5,'2026-11-12T09:34:00-05:00','组合迁移'],
        ],columns=[*stocks.columns,'调整类型'])
        stocks['日期']=adjustments['日期']=pd.Timestamp('2026-11-12')
        actual=_actual_stock_pnl(stocks,adjustments,{'A':18}).iloc[0]
        self.assertEqual(actual['已实现盈亏USD'],41)
        self.assertEqual(actual['未实现盈亏USD'],-20)
        self.assertEqual(actual['累计盈亏USD'],21)

    def test_missing_native_mark_leaves_total_unknown(self):
        reports,components,iq,sq=self.data()
        r=value_and_track(reports,components,iq[iq['指数代码'].ne('H')],sq,'20261201',fx_to_usd={'HKD':D('0.125')})
        h=r['汇总指数跟踪'].set_index('指数代码').loc['H']
        self.assertTrue(pd.isna(h['业务累计盈亏USD']))
        self.assertEqual(h['正股累计盈亏USD'],150)
        s=r['损益汇总'].set_index('项目')
        self.assertTrue(pd.isna(s.loc['业务合计','累计盈亏USD']))
        self.assertEqual(s.loc['客户指数（公司反向）','已实现盈亏USD'],0)
        self.assertEqual(s.loc['正股对冲','累计盈亏USD'],270)

    def test_day_report_precedes_overnight_source_row_numbers(self):
        trades=pd.DataFrame([
            ['甲','H','卖出',3,3600,'HKD','隔夜',2,'卖出平仓'],
            ['甲','H','买入',10,10000,'HKD','日间',99,'买入开仓']
        ],columns=['客户名称','指数代码','买卖方向','交易份数','交易金额','币种','成交时段','源行','原交易方向'])
        trades['日期']=pd.Timestamp('2026-12-01')
        f,lots,closed=fifo_index_principal(trades)
        self.assertEqual(f.iloc[0]['剩余名义本金_原币'],7000)
        self.assertEqual(closed.iloc[0]['核销原始本金_原币'],3000)
        pnl=moving_average_pnl(trades,['客户名称','指数代码'],'交易份数',{'H':1100})
        self.assertEqual(pnl.iloc[0]['已实现盈亏_原币'],600)
        self.assertEqual(pnl.iloc[0]['未实现盈亏_原币'],700)

    def test_independent_adjustments_direct_pnl_preserves_native_cash(self):
        from tail_index.hedge_adjustments import adjustment_pnl
        reports,*_=self.data()
        result=adjustment_pnl(reports.adjustment_trades,{'AAA':112,'00001':920})
        h=result.loc[result['证券代码'].eq('00001')].iloc[0]
        self.assertEqual(h['币种'],'HKD')
        self.assertEqual(h['买入成交金额_原币'],900)
        self.assertTrue(pd.isna(h['买入成交金额USD']))
        self.assertEqual(h['累计盈亏_原币'],20)

    def test_missing_fx_or_currency_conflict_not_silently_mixed(self):
        reports,components,iq,sq=self.data()
        with self.assertRaisesRegex(ValueError,'HKD.*汇率|汇率.*HKD'):
            value_and_track(reports,components,iq,sq,'20261201')
        wrong=reports.stock_trades.copy();wrong.loc[wrong['指数代码'].eq('H'),'币种']='USD'
        reports.stock_trades=wrong
        with self.assertRaisesRegex(ValueError,'币种'):
            value_and_track(reports,components,iq,sq,'20261201',fx_to_usd={'HKD':D('0.125')})
        trades=pd.DataFrame([['A','买入',10,100,'USD'],['A','卖出',5,50,'HKD']],
                            columns=['代码','买卖方向','数量','交易金额','币种'])
        with self.assertRaisesRegex(ValueError,'币种'):
            moving_average_pnl(trades,['代码'],'数量',{'A':10})

if __name__=='__main__': unittest.main()

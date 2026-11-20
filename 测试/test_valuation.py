import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import pandas as pd


class ValuationTests(unittest.TestCase):
    def test_fully_closed_positions_need_neither_baskets_nor_quotes(self):
        import json
        from test_reports import pair
        from openpyxl import load_workbook
        from tail_index.api import tracking
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reports = root/'输入/成交回报'
            reports.mkdir(parents=True)
            (root/'输入/客户映射.json').write_text(json.dumps({'客户简称':'客户组合'}),encoding='utf-8')
            pair(reports,'20261023')
            stock,_ = pair(reports,'20261026','卖出')
            book = load_workbook(stock);book.active['D2'] = 2;book.save(stock)
            with patch('tail_index.api.baskets',side_effect=AssertionError('零持仓不需篮子')), \
                 patch('tail_index.bloomberg_data.historical_prices',side_effect=AssertionError('零持仓不需行情')):
                result = tracking(root,'20261026')
            total = result.tables['汇总指数跟踪']
            self.assertEqual(len(total),1)
            self.assertEqual(total.iloc[0]['指数份数'],0.)
            self.assertEqual(total.iloc[0]['对冲误差（USD）'],0.)

    def test_us_intraday_and_future_date_cannot_be_called_close(self):
        from tail_index.market import require_completed_session
        for stamp in ('2026-10-26T12:00:00-04:00','2026-10-25T20:00:00-04:00'):
            with self.assertRaisesRegex(ValueError,'尚未完成'):require_completed_session('20261026',stamp)
        require_completed_session('20261026','2026-10-26T16:15:00-04:00')

    def test_real_tracking_works_independently_using_saved_exact_date_quotes(self):
        from tail_index.api import inventory,tracking
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder, patch('tail_index.bloomberg_data.historical_prices',side_effect=AssertionError('应使用已验证当日缓存')):
            holdings = inventory(root,'20261026',output_dir=folder)
            result = tracking(root,'20261026',output_dir=folder)
        self.assertEqual(len(holdings.tables['指数成交']),6)
        self.assertEqual(len(result.tables['汇总指数跟踪']),3)
        self.assertEqual(result.tables['客户指数跟踪']['客户名称'].unique().tolist(),['盘京-盛信+同魁'])
        self.assertTrue(result.tables['收盘行情']['价格日期'].eq('2026-10-26').all())

    def test_customer_deviations_are_absoluted_before_summing(self):
        from tail_index.tracking import value_and_track
        from tail_index.reports import Reports
        indices = pd.DataFrame([{'客户名称':c,'指数代码':'I','指数名称':'指数','买卖方向':'买入','交易份数':1.,'交易金额':100.}
                                for c in ('甲','乙')])
        stocks = pd.DataFrame([{'客户名称':c,'指数代码':'I','买卖方向':'买入','证券代码':'A','交易数量':q,'交易金额':100. if q else 0.}
                               for c,q in [('甲',2.),('乙',0.)]])
        reports = Reports(indices,stocks,pd.DataFrame(),pd.DataFrame())
        components = pd.DataFrame([{'指数代码':'I','证券代码':'A','证券名称':'A','每份指数股数':1.}])
        iq = pd.DataFrame([{'指数代码':'I','参考点位':100.}])
        sq = pd.DataFrame([{'证券代码':'A','证券名称':'A','当前价格':100.}])
        tables = value_and_track(reports,components,iq,sq,'20261026')
        self.assertEqual(tables['汇总指数跟踪'].iloc[0]['绝对对冲误差（USD）'],200.)
        self.assertEqual(tables['汇总指数跟踪'].iloc[0]['对冲误差（USD）'],0.)

    def test_wrong_quote_date_rejected(self):
        from tail_index.market import validate_closes
        frame = pd.DataFrame([{'代码':'A','价格':100.,'价格日期':'2026-10-23','来源':'测试','链接':'A UW Equity'}])
        with self.assertRaisesRegex(ValueError,'日期'): validate_closes(frame,['A'],'20261026')

    def test_missing_index_mark_keeps_stock_and_realized_pnl_and_blanks_rollup(self):
        from tail_index.reports import Reports
        from tail_index.tracking import value_and_track
        ids = ['I1','I2']
        indices = pd.DataFrame([{'客户名称':'甲','指数代码':c,'指数名称':c,'买卖方向':'买入',
                                 '交易份数':10,'交易金额':100} for c in ids])
        stocks = pd.DataFrame([{'客户名称':'甲','指数代码':c,'买卖方向':'买入','证券代码':'A',
                                '交易数量':10,'交易金额':100} for c in ids])
        reports = Reports(indices,stocks,pd.DataFrame(),pd.DataFrame())
        components = pd.DataFrame([{'指数代码':c,'证券代码':'A','每份指数股数':1} for c in ids])
        iq = pd.DataFrame([{'指数代码':'I1','参考点位':11.0}])
        sq = pd.DataFrame([{'证券代码':'A','证券名称':'A','当前价格':12.0}])
        r = value_and_track(reports,components,iq,sq,'20261026')
        summary = r['汇总指数跟踪'].set_index('指数代码')
        self.assertEqual(summary.loc['I1','业务累计盈亏USD'],10)
        miss = summary.loc['I2']
        self.assertEqual(miss['股票市值USD'],120)
        self.assertEqual(miss['正股累计盈亏USD'],20)
        self.assertEqual(miss['业务已实现盈亏USD'],0)
        for field in ('指数市值USD','指数未实现盈亏USD','业务累计盈亏USD','对冲误差（USD）','绝对对冲误差（bps）'):
            self.assertTrue(pd.isna(miss[field]),field)

    def test_tracking_fetches_stocks_even_if_no_index_mark_exists(self):
        from tail_index.market import closing_prices
        fetched={'AAA UW Equity':{'PX_LAST':21,'价格日期':'2026-11-19','来源':'腾讯财经日K'}}
        with tempfile.TemporaryDirectory() as tmp,patch('tail_index.tencent.stock_closes',return_value=(fetched,[])):
            i,s=closing_prices(Path(tmp),'20261119',['CCX1'],{'AAA':'AAA UW Equity'},allow_missing_indices=True)
        self.assertTrue(i.empty)
        self.assertEqual(s.iloc[0]['当前价格'],21)


if __name__=='__main__': unittest.main()

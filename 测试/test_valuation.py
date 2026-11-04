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


if __name__=='__main__': unittest.main()

"""yfinance最新汇率及两处业务接入，网络边界在测试中替换。"""
import ast
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


class FxTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('tail_index.fx'),'缺少统一yfinance汇率模块')
        from tail_index import fx
        self.fx = fx
        self.now = pd.Timestamp('2026-10-27T09:30:00Z')
        self.history = pd.DataFrame({'Close':[7.3,7.2]},index=pd.to_datetime(['2026-10-27T09:28Z','2026-10-27T09:29Z']))
        self.metadata = {'symbol':'CNY=X','currency':'CNY','exchangeTimezoneName':'Europe/London'}

    def fetch(self, history=None, metadata=None, cache_dir=None, *, raw=False):
        ticker = MagicMock()
        ticker.history.return_value = self.history if history is None else history
        ticker.get_history_metadata.return_value = self.metadata if metadata is None else metadata
        with patch('yfinance.Ticker',return_value=ticker), patch.object(self.fx,'_new_session'), \
             patch.object(self.fx,'_bloomberg_usd_cny',side_effect=RuntimeError('彭博备用不可用')) as backup:
            value = self.fx._yfinance_usd_cny(now=self.now) if raw else self.fx.latest_usd_cny(cache_dir,now=self.now)
            backup.assert_not_called()
        self.assertEqual(ticker.history.call_args.kwargs['interval'],'1m')
        return value

    def test_latest_valid_quote_has_direction_and_both_timestamps(self):
        result = self.fetch(self.history.iloc[::-1])
        self.assertEqual(result['rate'],7.2)
        self.assertEqual((result['base'],result['quote'],result['symbol']),('USD','CNY','CNY=X'))
        self.assertEqual(pd.Timestamp(result['quote_time']),self.history.index[-1])
        self.assertEqual(pd.Timestamp(result['fetched_at']),self.now)

    def test_bad_values_stale_future_and_wrong_currency_are_rejected(self):
        for value in [0,-1,float('inf')]:
            with self.subTest(value=value):
                history = self.history.copy()
                history.iloc[-1,0] = value
                with self.assertRaises(ValueError):self.fetch(history,raw=True)
        for index in [['2026-10-01T09:29Z'],['2026-10-28T09:29Z']]:
            with self.assertRaises(ValueError):self.fetch(pd.DataFrame({'Close':[7.2]},index=pd.to_datetime(index)),raw=True)
        with self.assertRaises(ValueError):self.fetch(metadata={**self.metadata,'currency':'USD'},raw=True)
        with self.assertRaises(ValueError):self.fetch(pd.DataFrame({'Close':[]}),raw=True)

    def test_snapshot_is_saved_only_after_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            quote = self.fetch(cache_dir=tmp)
            path = Path(quote['snapshot'])
            saved = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(saved['rate'],7.2)
            before = set(Path(tmp).iterdir())
            with self.assertRaises(RuntimeError):self.fetch(pd.DataFrame({'Close':[]}),cache_dir=tmp)
            self.assertEqual(set(Path(tmp).iterdir()),before)

    def test_both_provider_failures_do_not_reuse_old_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fetch(cache_dir=tmp)
            with patch('yfinance.Ticker',side_effect=RuntimeError('rate limited')), patch.object(self.fx,'_new_session'), \
                 patch.object(self.fx,'_bloomberg_usd_cny',side_effect=RuntimeError('no terminal')):
                with self.assertRaisesRegex(RuntimeError,'yfinance.*rate limited'):
                    self.fx.latest_usd_cny(tmp,now=self.now)

    def test_yahoo_failure_falls_back_to_latest_bloomberg_with_reason(self):
        self.assertTrue(hasattr(self.fx,'_bloomberg_usd_cny'),'缺少彭博备用汇率')
        backup = {'provider':'Bloomberg','symbol':'USDCNY Curncy','base':'USD','quote':'CNY',
            'rate':7.15,'quote_time':None,'quote_date':'2026-10-27','fetched_at':self.now.isoformat()}
        with patch('yfinance.Ticker',side_effect=RuntimeError('rate limited')), \
             patch.object(self.fx,'_new_session'), patch.object(self.fx,'_bloomberg_usd_cny',return_value=backup) as bbg:
            result = self.fx.latest_usd_cny(now=self.now)
        self.assertEqual(result['rate'],7.15)
        self.assertTrue(result['fallback_used'])
        self.assertIn('rate limited',result['fallback_reason'])
        bbg.assert_called_once()

    def test_bloomberg_fallback_preserves_date_precision_without_inventing_time(self):
        self.assertTrue(hasattr(self.fx,'_bloomberg_usd_cny'),'缺少彭博备用汇率')
        quotes = pd.DataFrame({'PX_LAST':[7.15],'CRNCY':['CNY'],'LAST_UPDATE_DT':['2026-10-27']},index=['USDCNY Curncy'])
        with patch('tail_index.index_reference.bloomberg_snapshot',return_value=(quotes,[],self.now)) as snapshot:
            result = self.fx._bloomberg_usd_cny(now=self.now)
        self.assertEqual(result['quote_date'],'2026-10-27')
        self.assertIsNone(result['quote_time'])
        self.assertEqual(snapshot.call_args.args[0],['USDCNY Curncy'])

    def test_cny_order_requires_explicit_fx_and_does_not_use_bloomberg_fx_row(self):
        from tail_index.orders import calculate_orders
        basket = pd.DataFrame({'证券代码':['AAA UW Equity'],'清单股数':[1],'调整后开盘参考价':[10]})
        quotes = pd.DataFrame({'PX_LAST':[10,99],'CRNCY':['USD','CNY'],
            'EQY_PRIM_EXCH_SHRT':['UW',None],'ID_MIC_PRIM_EXCH':['XNGS',None]},index=['AAA UW Equity','USDCNY Curncy'])
        _,result = calculate_orders(basket,quotes,'TEST Index','金额',72,'CNY',usd_cny=7.2)
        self.assertEqual(float(result['目标金额_USD']),10)
        with self.assertRaisesRegex(ValueError,'汇率'):
            calculate_orders(basket,quotes,'TEST Index','金额',72,'CNY')


if __name__=='__main__':unittest.main()

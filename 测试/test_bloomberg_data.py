"""不连接终端的行情解析测试；实盘连接另在环境检查中验证。"""
import ast
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
import contextlib,io

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


class BloombergDataTests(unittest.TestCase):
    def setUp(self):
        path=ROOT/'tail_index/bloomberg_data.py'
        self.assertTrue(path.exists(),'需要统一的官方blpapi历史行情读取模块')
        spec=importlib.util.spec_from_file_location('bloomberg_data',path)
        self.api=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.api)

    def test_exact_date_and_missing_security_are_kept_separate(self):
        messages=[{'securityData':{'security':'AMZN US Equity','fieldData':[{'date':'2026-10-23','PX_LAST':248.7}]}},
                  {'securityData':{'security':'MISSING Index','fieldData':[]}}]
        found,notes=self.api.parse_historical_response(messages,['AMZN US Equity','MISSING Index'],'2026-10-23')
        self.assertEqual(found['AMZN US Equity']['PX_LAST'],248.7)
        self.assertNotIn('MISSING Index',found)
        self.assertTrue(any('MISSING Index' in n for n in notes))

    def test_wrong_date_and_invalid_price_are_rejected(self):
        for date,price in [('2026-10-22',100),('2026-10-23',0),('2026-10-23',float('nan'))]:
            with self.subTest(date=date,price=price),self.assertRaises(ValueError):
                self.api.parse_historical_response([{'securityData':{'security':'A Index','fieldData':[{'date':date,'PX_LAST':price}]}}],['A Index'],'2026-10-23')

    def test_error_responses_do_not_become_zero_prices(self):
        found,notes=self.api.parse_historical_response([{'securityData':{'security':'A Index','securityError':{'message':'not entitled'}}}],['A Index'],'2026-10-23')
        self.assertFalse(found)
        self.assertTrue(any('not entitled' in n for n in notes))

    def test_conflicting_duplicate_prices_are_rejected(self):
        messages=[{'securityData':{'security':'A Index','fieldData':[{'date':'2026-10-23','PX_LAST':p}]}} for p in [100,101]]
        with self.assertRaises(ValueError):
            self.api.parse_historical_response(messages,['A Index'],'2026-10-23')


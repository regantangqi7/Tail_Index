from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from tail_index.reports import Reports


class CorrectionPairTests(unittest.TestCase):
    def setUp(self):
        self.original = dict(日期='2026-11-11',证券代码='ABC',币种='USD',买卖方向='卖出',
                             交易数量=100,交易金额=12000,源文件='original.xlsx',源行=5)
        self.adjustment = dict(self.original,日期='2026-11-12',买卖方向='买入',交易数量=80,
                               交易金额=9840,源文件='adjustment.xlsx',源行=8,调整类型='对冲调整')

    def calculate(self, rows):
        from tail_index.hedge_adjustments import correction_pairs
        reports = Reports(pd.DataFrame(),pd.DataFrame([self.original]),pd.DataFrame(),pd.DataFrame(),
                          adjustment_trades=pd.DataFrame([self.adjustment]))
        with TemporaryDirectory() as folder:
            path = Path(folder)/'pairs.csv'
            pd.DataFrame(rows,columns=['调整交易日','原成交文件','原成交行','调整成交文件','调整成交行','配对股数']).to_csv(path,index=False)
            return correction_pairs(reports,path,'20261112')

    def test_only_the_matched_quantity_and_execution_prices_count(self):
        pair = ['20261112','original.xlsx',5,'adjustment.xlsx',8,60]
        future = ['20261113','future.xlsx',2,'future-adjust.xlsx',3,20]
        result = self.calculate([pair,future])
        self.assertEqual(len(result),1)
        self.assertEqual(result.iloc[0]['纠错价差成本_原币'],Decimal('180'))
        self.assertEqual(result.iloc[0]['配对股数'],60)

    def test_rejects_reused_quantity_and_wrong_direction(self):
        pair = ['20261112','original.xlsx',5,'adjustment.xlsx',8,60]
        with self.assertRaises(ValueError):
            self.calculate([pair,pair])
        self.original['买卖方向'] = '买入'
        with self.assertRaises(ValueError):
            self.calculate([pair])

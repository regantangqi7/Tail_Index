from pathlib import Path
from decimal import Decimal as D
import tempfile,unittest
import pandas as pd
from openpyxl import load_workbook
from tail_index import adjustments

ROOT=Path(__file__).resolve().parents[1]


class AdjustmentTests(unittest.TestCase):
    def test_net_orders_and_cross_zero_short_flag(self):
        current={'A':D(5),'B':D(-2),'C':D(10)}
        target={'A':D(-3),'B':D(4),'C':D(10)}
        summary,orders=adjustments.plan_adjustments(target,current,{'A':'纳斯达克','B':'纽交所','C':'纳斯达克'})
        self.assertEqual(orders[['证券代码','委托方向','委托数量','沽空标识']].values.tolist(),
                         [['A','卖出',5,'否'],['A','卖出',3,'是'],['B','买入',6,'否']])
        self.assertTrue(summary['调整后差额'].eq(0).all())

    def test_actual_account_overrides_old_trade_ledger_and_preserves_template(self):
        _,orders=adjustments.plan_adjustments({'EBAY':2994},{'EBAY':2994},{'EBAY':'纳斯达克'})
        self.assertTrue(orders.empty)
        _,orders=adjustments.plan_adjustments({'EBAY':2994},{'EBAY':2332},{'EBAY':'纳斯达克'})
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'orders.xlsx'
            adjustments.export_adjustment_template(orders,p,ROOT/'输入/境外委托导入模板.xlsx','MOC')
            b=load_workbook(p,data_only=True)
            self.assertEqual(b.sheetnames,['委托信息','Sheet1','填写说明'])
            self.assertEqual(b['委托信息'].max_column,9)
            self.assertEqual(list(next(b['委托信息'].iter_rows(min_row=2,max_row=2,values_only=True))),
                             ['EBAY','纳斯达克','买入','MOC',None,662,None,None,'否'])
            self.assertEqual(len(b['委托信息'].data_validations.dataValidation),5)
            b.close()

    def test_market_missing_or_noninteger_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'市场'):
            adjustments.plan_adjustments({'A':10},{'A':5},{})
        with self.assertRaisesRegex(ValueError,'整数'):
            adjustments.plan_adjustments({'A':D('10.1')},{'A':5},{'A':'纳斯达克'})

    def test_pink_market_aliases_and_legacy_lkncy_export(self):
        from tail_index.quota import GAMS_MARKETS
        self.assertEqual(GAMS_MARKETS['粉单市场'],'US')
        self.assertEqual(GAMS_MARKETS['Pink粉单市场'],'US')
        for market in ['粉单市场','Pink粉单市场','纳斯达克']:
            with self.subTest(market=market),tempfile.TemporaryDirectory() as tmp:
                _,orders=adjustments.plan_adjustments({'LKNCY':12},{'LKNCY':10},{'LKNCY':market})
                self.assertEqual(orders.iloc[0]['交易市场'],'粉单市场')
                p=Path(tmp)/'orders.xlsx'
                adjustments.export_adjustment_template(orders,p,ROOT/'输入/境外委托导入模板.xlsx')
                b=load_workbook(p,data_only=True)
                self.assertEqual(b['委托信息']['B2'].value,'粉单市场')
                b.close()

    def test_fresh_system_position_prevents_repeating_executed_hedge_adjustment(self):
        from openpyxl import Workbook
        tables={
            '客户指数持仓':pd.DataFrame([['甲','N',10]],columns=['客户名称','指数代码','指数份数']),
            '股票成交':pd.DataFrame([['A','纳斯达克',pd.Timestamp('2026-11-11'),2]],columns=['证券代码','交易市场','日期','源行']),
            '汇总股票持仓':pd.DataFrame([['A',5]],columns=['证券代码','证券数量'])}
        components=pd.DataFrame([['N','A',1]],columns=['指数代码','证券代码','每份指数股数'])
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'position.xlsx';b=Workbook();s=b.active
            s.append(['日期','组合编号','证券代码','交易市场','证券类别','当前数量'])
            s.append(['20261112','600180','A','纳斯达克','股票',10]);b.save(p);b.close()
            orders,_=adjustments.inventory_suggestions(ROOT,'20261112',tables,components,position_file=p)
            self.assertEqual(tables['建议调整汇总'].iloc[0]['建议调整股数'],5)
            self.assertTrue(orders.empty)
            self.assertEqual(tables['账户建议调整'].iloc[0]['建议调整股数'],0)
            status=adjustments.inventory_check_status(tables,p,'600180')
            self.assertEqual(status['核对状态'],'已对齐理论')
            self.assertEqual(status['待核对证券数'],0)
            self.assertEqual(status['账户差异证券数'],1)
            from unittest.mock import patch
            unverified={k:v for k,v in tables.items() if k in {'客户指数持仓','股票成交','汇总股票持仓'}}
            with patch('tail_index.reports.sha256',side_effect=['before','after']):
                with self.assertRaisesRegex(ValueError,'读取期间系统持仓已变化'):
                    adjustments.inventory_suggestions(ROOT,'20261112',unverified,components,position_file=p)
            self.assertNotIn('账户建议调整',unverified)
            with self.assertRaisesRegex(ValueError,'持仓日期'):
                adjustments.inventory_suggestions(ROOT,'20261111',tables,components,position_file=p)

    def test_real_inventory_keeps_account_and_ledger_suggestions_separate(self):
        from tail_index import api
        source=ROOT/'输入/组合持仓/境外组合证券20261112.xlsx'
        if not source.exists(): self.skipTest('需要本机11月12日组合持仓样本')
        with tempfile.TemporaryDirectory() as tmp:
            result=api.inventory(ROOT,'20261111',adjustment_as_of='20261112',position_file=source,output_dir=tmp)
        row=result.tables['账户建议调整'].set_index('证券代码').loc['EBAY']
        self.assertEqual(row['建议调整股数'],662)
        self.assertEqual(result.tables['建议调整汇总'].set_index('证券代码').loc['EBAY','建议调整股数'],4254)
        self.assertEqual(len(result.files),1)  # default never exports an unreviewed market file

    def test_same_symbol_in_different_market_cannot_replace_us_component(self):
        from openpyxl import Workbook
        tables={'客户指数持仓':pd.DataFrame([['甲','N',10]],columns=['客户名称','指数代码','指数份数']),
                '股票成交':pd.DataFrame([['SHOP','纳斯达克',pd.Timestamp('2026-11-11'),2]],columns=['证券代码','交易市场','日期','源行']),
                '汇总股票持仓':pd.DataFrame([['SHOP',5]],columns=['证券代码','证券数量'])}
        components=pd.DataFrame([['N','SHOP',1]],columns=['指数代码','证券代码','每份指数股数'])
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'position.xlsx';b=Workbook();s=b.active
            s.append(['日期','组合编号','证券代码','交易市场','证券类别','当前数量'])
            s.append(['20261112','600180','SHOP','多伦多交易所','股票',5]);b.save(p);b.close()
            with self.assertRaisesRegex(ValueError,'跨市场|市场组'):
                adjustments.inventory_suggestions(ROOT,'20261112',tables,components,position_file=p)

    def test_missing_market_column_keeps_inventory_but_blocks_import(self):
        from openpyxl import Workbook
        from tail_index import api
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'position.xlsx';b=Workbook();s=b.active
            s.append(['日期','组合编号','证券代码','证券类别','当前数量'])
            s.append(['20261112','600180','EBAY','股票',2332]);b.save(p);b.close()
            result=api.inventory(ROOT,'20261111',adjustment_as_of='20261112',position_file=p,
                                 export_adjustment_import=True,output_dir=tmp)
        self.assertEqual(len(result.files),1)
        self.assertIn('交易市场',result.tables['调整导入说明'].iloc[0]['导入状态'])
        self.assertIn('客户指数持仓',result.tables)

    def test_bad_quantity_is_explicit_validation_error(self):
        for value in ('N/A',None,'NaN'):
            with self.subTest(value=value),self.assertRaises(ValueError):
                adjustments.integer(value,'实际股数')


if __name__=='__main__':unittest.main()

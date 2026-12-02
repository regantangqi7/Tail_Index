from pathlib import Path
import tempfile,unittest
from unittest.mock import patch
from tail_index import api

ROOT=Path(__file__).resolve().parents[1]


class CurrentChecksTests(unittest.TestCase):
    def test_empty_unavailable_suggestions_are_not_reported_as_aligned(self):
        import pandas as pd
        from tail_index.notebooks import show
        r=api.Result({'调整导入说明':pd.DataFrame([{'状态':'缺少清单'}]),
                      '建议调整汇总':pd.DataFrame(columns=['建议调整股数'])},[],'库存已读取')
        with patch('IPython.display.display') as display:show(r,ROOT)
        text='\n'.join(str(x.args[0].data) for x in display.call_args_list if hasattr(x.args[0],'data') and isinstance(x.args[0].data,str))
        self.assertNotIn('已对齐',text)
        self.assertIn('暂不能判断',text)

    def test_inventory_front_page_preserves_native_principal_and_missing_checks(self):
        import pandas as pd
        import json
        from openpyxl import load_workbook
        from test_reports import pair
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            inputs=root/'输入'
            inputs.mkdir()
            (inputs/'客户映射.json').write_text(json.dumps({'客户简称':'客户组合'}),encoding='utf-8')
            pair(inputs,units=4,price=25)
            result=api.inventory(root,'20261026',report_dir=inputs)
            self.assertEqual(next(iter(result.tables)),'库存总览')
            overview=result.tables['库存总览'].iloc[0]
            self.assertEqual((overview['客户名称'],overview['指数份数'],overview['币种']),('客户组合',4,'USD'))
            self.assertEqual(overview['FIFO剩余名义本金_原币'],100)
            self.assertTrue(pd.isna(overview['理论清单日']))
            checks=result.tables['调整导入说明'].iloc[0]
            self.assertTrue(pd.isna(checks['待核对证券数']))
            self.assertTrue(pd.isna(checks['账户差异证券数']))
            self.assertEqual(checks['核对状态'],'业务持仓核对未完成')
            book=load_workbook(result.files[0],read_only=True)
            self.assertEqual(book.sheetnames[:2],['库存总览','调整导入说明'])
            book.close()
            invalid=api.inventory(root,'20261026',adjustment_as_of='20261025',report_dir=inputs)
            state=invalid.tables['调整导入说明'].iloc[0]
            self.assertIn('早于最新成交日',state['导入状态'])
            self.assertTrue(pd.isna(state['待核对证券数']))
            self.assertEqual(invalid.tables['库存总览'].iloc[0]['指数份数'],4)

    def test_pre_adjustment_snapshot_cannot_request_a_repeat_trade(self):
        source=ROOT/'输入/组合持仓/境外组合证券20261112.xlsx'
        if not source.exists():self.skipTest('需要本机原调整前持仓文件')
        with tempfile.TemporaryDirectory() as tmp:
            r=api.inventory(ROOT,'20261112',adjustment_as_of='20261112',position_file=source,
                            export_adjustment_import=True,output_dir=tmp)
        self.assertEqual(len(r.files),1)
        self.assertIn('账户库存差异',r.tables)
        self.assertNotIn('账户建议调整',r.tables)
        status=r.tables['调整导入说明'].iloc[0]
        self.assertEqual(status['核对状态'],'先核对账户库存差异')
        self.assertGreater(status['账户差异证券数'],0)
        self.assertIsNone(status['待核对证券数'])
        self.assertTrue(r.tables['对冲持仓检查'].empty)

    def test_completed_adjustments_do_not_reappear_as_customer_trade_advice(self):
        for date in ['20261112','20261113']:
            with self.subTest(date=date),tempfile.TemporaryDirectory() as tmp:
                r=api.inventory(ROOT,'20261112',adjustment_as_of=date,output_dir=tmp)
                self.assertTrue(r.tables['对冲持仓检查'].empty)
                self.assertTrue(r.tables['建议调整汇总']['建议调整股数'].eq(0).all())
                allocation=r.tables['客户归属核查']
                self.assertNotIn('建议调整股数',allocation)
                self.assertNotIn('建议方向',allocation)
                self.assertGreater(len(allocation),0)
                from tail_index.notebooks import show
                with patch('IPython.display.display') as display: show(r,ROOT)
                text='\n'.join(str(x.args[0].data) for x in display.call_args_list if hasattr(x.args[0],'data') and isinstance(x.args[0].data,str))
                self.assertIn('无需重复调仓',text)
                self.assertNotIn('请核查是否对冲有误：对冲检查',text)

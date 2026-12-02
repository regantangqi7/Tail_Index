import ast
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import pandas as pd
import nbformat

ROOT = Path(__file__).resolve().parents[1]


class NotebookTests(unittest.TestCase):
    def test_inverse_result_displays_price_units_and_rounding_difference(self):
        from tail_index.api import Result
        from tail_index.notebooks import show
        from IPython.display import Markdown
        result = Result({'反算结果':pd.DataFrame([{'成交点位_USD':40,'成交份数':65,
            '实际成交金额_USD':2580,'指数名义成交金额_USD':2600,
            '名义与股票成交金额差_USD':20,'反算状态':'已按完整成分成交均价反算'}])},[],'完成')
        with patch('IPython.display.display') as display:
            show(result,ROOT)
        text = '\n'.join(call.args[0].data for call in display.call_args_list if isinstance(call.args[0],Markdown))
        self.assertIn('成交点位：40',text)
        self.assertIn('成交份数：65 份',text)
        self.assertIn('2,600.00 USD',text)
        self.assertIn('20.00 USD',text)

    def test_inverse_missing_price_explains_why_units_are_blank(self):
        from tail_index.api import Result
        from tail_index.notebooks import show
        from IPython.display import Markdown
        result = Result({'反算结果':pd.DataFrame([{'成交点位_USD':None,'成交份数':None,
            '反算状态':'成交价不完整','未成交成分':['BBB']}])},[],'完成')
        with patch('IPython.display.display') as display:
            show(result,ROOT)
        text = '\n'.join(call.args[0].data for call in display.call_args_list if isinstance(call.args[0],Markdown))
        self.assertIn('无法反算成交点位和份数',text)
        self.assertIn('BBB',text)

    def test_order_result_displays_locked_integer_units_and_notional(self):
        from tail_index.api import Result
        from tail_index.notebooks import show
        from IPython.display import Markdown
        result = Result({'委托摘要':pd.DataFrame([{'指数份数':2,'整数份数对应金额_USD':190,
                                                 '目标金额_USD':250}])},[],'完成')
        with patch('IPython.display.display') as display:
            show(result,ROOT)
        text = '\n'.join(call.args[0].data for call in display.call_args_list if isinstance(call.args[0],Markdown))
        self.assertIn('本次锁定指数份数：2 份',text)
        self.assertIn('190.00 USD',text)
        self.assertIn('250.00 USD',text)

    def test_entries_have_parameters_first_and_identical_structure(self):
        books = sorted(ROOT.glob('*.ipynb'))
        from tail_index.notebooks import SPECS
        self.assertEqual([book.stem for book in books],[spec[0] for spec in SPECS])
        structures = []
        from tail_index.notebooks import BOOTSTRAP
        for path in books:
            book = nbformat.read(path,as_version=4)
            nbformat.validate(book)
            structures.append([c.cell_type for c in book.cells])
            code = [c for c in book.cells if c.cell_type=='code']
            self.assertIn('parameters',code[0].metadata['tags'])
            self.assertTrue(all(isinstance(n,ast.Assign) for n in ast.parse(code[0].source).body))
            self.assertEqual(code[1].source,BOOTSTRAP)
            for cell in code: compile(cell.source,str(path),'exec')
        self.assertTrue(all(s==structures[0] for s in structures))

    def test_warm_kernel_cannot_keep_old_fx_signature(self):
        from tail_index.notebooks import BOOTSTRAP
        script = '''import types,sys,inspect
old = types.ModuleType('tail_index.fx')
old.latest_usd_cny = lambda cache_dir=None: 0
sys.modules['tail_index.fx'] = old
'''+BOOTSTRAP+'''
from tail_index.fx import latest_usd_cny
inspect.signature(latest_usd_cny).bind_partial(bbg_host='localhost',bbg_port=8194)
assert latest_usd_cny is not old.latest_usd_cny
assert str(api.__file__).startswith(str(ROOT))
'''
        result = subprocess.run([sys.executable,'-X','utf8','-c',script],cwd=ROOT,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)


if __name__=='__main__':unittest.main()

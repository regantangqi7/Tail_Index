from pathlib import Path
import hashlib
import json
import tempfile
import unittest
from zipfile import ZipFile

import pandas as pd

from tail_index.rebalance import preview_rebalance


class RebalanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / '变更.csv'
        self.units = pd.DataFrame({'指数代码':['IDX','IDX','SHORT'], '指数份数':[5,5,-12]})
        self.kw = dict(trade_date='20261130', decision_at='2026-11-30T15:00-05:00',
                       cutoff_at='2026-11-30T15:45-05:00', received_at='2026-11-30T19:00+08:00')
        self.cols = ['指数代码','证券代码','调仓收盘日','调整前每份股数','调整后每份股数','状态']

    def csv(self, rows):
        pd.DataFrame(rows, columns=self.cols).to_csv(self.path, index=False)

    def run_preview(self, **overrides):
        return preview_rebalance(self.units, review_file=self.path, **(self.kw | overrides))

    def test_entrants_exits_shorts_and_cross_index_net(self):
        self.csv([['IDX','AAA UN Equity','20261130',0,1,'正式'],
                  ['SHORT','AAA UN Equity','20261130',0,2,'正式'],
                  ['SHORT','BBB UW Equity','20261130',1,0,'正式']])
        t=self.run_preview()
        summary=t['MOC调整汇总'].set_index('证券代码')
        self.assertEqual(summary['建议净调整股数'].to_dict(),{'AAA':-14,'BBB':12})
        self.assertEqual(summary.loc['AAA','状态'],'正式')

    def test_review_reads_held_rows_without_footer_and_preserves_estimate(self):
        self.path=self.path.with_suffix('.xlsx')
        pd.DataFrame({'index_msci_code':[123,None], 'index_bbg_ticker':['IDX','IDX'],
                      'security_ticker':['AAA UW Equity',9999],
                      'number_of_shares_per_index':[1,None],
                      'number_of_shares_in_index_20261130E':[1.26,None],
                      'change_in_number_of_shares_per_index':[.26,None]}).to_excel(self.path,index=False)
        summary=self.run_preview()['MOC调整汇总']
        self.assertEqual(summary.iloc[0]['状态'],'预估')
        self.assertEqual(summary.iloc[0]['建议净调整股数'],3)
        self.assertTrue(self.run_preview(trade_date='20261201',cutoff_at='2026-12-01T15:45-05:00')['MOC调整汇总'].empty)

    def test_no_evidence_of_receipt_and_late_files_are_not_actionable(self):
        self.csv([['IDX','AAA UN Equity','20261130',0,1,'正式']])
        for overrides in ({'received_at':None},{'received_at':'2026-11-30T15:10-05:00'},
                          {'decision_at':'2026-11-30T15:45-05:00'},
                          {'cutoff_at':'2026-11-30T13:00-05:00'}):
            with self.subTest(overrides):
                result=self.run_preview(**overrides)
                self.assertTrue(result['MOC调整汇总'].empty)
                self.assertFalse(result['变更预告'].empty)
        with self.assertRaisesRegex(ValueError,'时区'):
            self.run_preview(cutoff_at='2026-11-30 15:00')

    def test_only_weights_are_watch_only(self):
        self.path=self.path.with_suffix('.xlsx')
        pd.DataFrame({'index_bbg_ticker':['IDX'], 'security_ticker':['AAA UW Equity'],
                      'current_weight':[.25],'pro_forma_weight':[.3]}).to_excel(self.path,index=False)
        t=self.run_preview()
        self.assertTrue(t['MOC调整汇总'].empty)
        self.assertTrue(t['变更预告'].to_string().find('权重')>=0)

    def test_hk_lots_and_otc(self):
        self.csv([['IDX','700 HK Equity','20261130',3,18.5,'正式']])
        kw={'market':'HK','received_at':'2026-11-30T08:00+08:00','decision_at':'2026-11-30T14:00+08:00',
            'cutoff_at':'2026-11-30T15:50+08:00'}
        r=self.run_preview(**kw,lots={'00700':100})['MOC调整汇总'].iloc[0]
        self.assertEqual((r['证券代码'],r['建议净调整股数']),('00700',100))
        r=self.run_preview(**kw)['MOC调整汇总'].iloc[0]
        self.assertEqual(r['状态'],'待确认')
        self.assertTrue(pd.isna(r['建议净调整股数']))
        self.csv([['IDX','TEST PQ Equity','20261130',1,2,'正式']])
        self.assertTrue(pd.isna(self.run_preview()['MOC调整汇总'].iloc[0]['建议净调整股数']))

    def test_reject_duplicate_bad_quantity_and_mixed_status(self):
        row=['IDX','AAA UW Equity','20261130',1,2,'正式']
        self.csv([row,row])
        with self.assertRaisesRegex(ValueError,'重复'):self.run_preview()
        self.csv([row, ['SHORT','AAA UW Equity','20261130',1,3,'预估']])
        self.assertEqual(self.run_preview()['MOC调整汇总'].iloc[0]['状态'],'预估')
        self.csv([row[:-2]+['NaN','正式']])
        with self.assertRaisesRegex(ValueError,'股数'):self.run_preview()

    def test_directory_uses_captured_version_and_does_not_block_supplied_review(self):
        folder=Path(self.temp.name)
        self.csv([['IDX','AAA UN Equity','20261130',1,2,'正式']])
        def snapshot(day, captured, name, file_date=None, **manifest_extra):
            parent='MSCI/AugmentedData/txt/指数成分股调整预警/'+day
            raw=json.dumps({'files':[{'dir':parent,'date':file_date or day,'name':name,'size':10,
                                     'path':parent+'/'+name,'mtime':'2026-11-20 19:00'}]}).encode()
            with ZipFile(folder/(day+'.zip'),'w') as z:
                z.writestr('indexdata_list.json',raw)
                z.writestr('manifest.json',json.dumps({'schema_version':1,'as_of':day,
                            'directory_sha256':hashlib.sha256(raw).hexdigest(),'files':[],'fetched_at':captured,
                            **manifest_extra}))
        snapshot('20261126','2026-11-26T19:00+08:00','IDX_成分股调整预警_20261126.txt')
        snapshot('20261127','2026-11-27T19:00+08:00','IDX_成分股调整预警_20261130.txt','20261130')
        snapshot('20261130','2026-12-01T17:00+08:00','IDX_成分股调整预警_20261201.txt','20261201')
        # 缺少manifest的另一日期压缩包也不应中断独立动态预案。
        with ZipFile(folder/'20261125.zip','w'): pass
        t=self.run_preview(website_dir=folder)
        alert=t['变更预告'].query("状态=='网站预警目录'").iloc[0]
        self.assertTrue(alert['来源'].endswith('20261130.txt'))
        self.assertNotIn('调整预警_20261201',t['变更预告'].to_string())
        self.assertEqual(t['MOC调整汇总'].iloc[0]['建议净调整股数'],10)

        snapshot('20261127','2026-11-27T19:00+08:00','IDX_成分股调整预警_20261126.txt','20261126')
        self.assertNotIn('指数成分股调整预警',self.run_preview(website_dir=folder)['变更预告'].to_string())
        snapshot('20261130','2026-11-30T14:55-05:00','IDX_成分股调整预警_20261201.txt','20261201',
                 supplemented_at='2026-11-30T15:02-05:00')
        self.assertNotIn('20261201.txt',self.run_preview(website_dir=folder)['变更预告'].to_string())

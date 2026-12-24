"""收益类型、点位与除数必须来自同一个指数版本。"""
import unittest
import pandas as pd

try:
    from tail_index.index_reference import msci_reference_basis
except ImportError:
    msci_reference_basis = None


class ReferenceBasisTests(unittest.TestCase):
    def test_zero_share_exit_requires_reconciled_change(self):
        from tail_index.index_reference import active_basket
        source=pd.DataFrame({'证券代码':['A','B'],'清单股数':[2,0],
            '前清单股数':[2,1],'清单股数变动':[0,-1]})
        active,exits=active_basket(source,'TEST')
        self.assertEqual(active['证券代码'].tolist(),['A'])
        self.assertEqual(exits[0]['证券代码'],'B')
        source.loc[1,'清单股数变动']=0
        with self.assertRaisesRegex(ValueError,'退出|股数变动'):
            active_basket(source,'TEST')

    def test_zero_share_carried_inactive_component_is_allowed(self):
        from tail_index.index_reference import active_basket
        source=pd.DataFrame({'证券代码':['A','B'],'清单股数':[2,0],
                             '前清单股数':[2,0],'清单股数变动':[0,0]})
        active,exits=active_basket(source,'TEST')
        self.assertEqual(active['证券代码'].tolist(),['A'])
        self.assertEqual(len(exits),1)

    def test_new_effective_shares_header_and_whitespace_are_supported(self):
        metadata,official=self.frames()
        official=official.rename(columns={'Effective Closing Number of Shares':' Effective\u00a0End Day Nb of Shares '})
        self.assertEqual(self.check(metadata,official)['收益类型'],'std')

    def test_conflicting_alias_columns_are_rejected(self):
        metadata,official=self.frames()
        official['Effective End Day Nb of Shares']=official['Effective Closing Number of Shares']+1
        with self.assertRaisesRegex(ValueError,'冲突'):
            self.check(metadata,official)

    def test_equal_alias_columns_are_supported(self):
        metadata,official=self.frames()
        official['Effective End Day Nb of Shares']=official['Effective Closing Number of Shares']
        self.assertEqual(self.check(metadata,official)['指数除数'],100)

    def test_all_cached_dates_and_indices_reconcile(self):
        from pathlib import Path
        from tail_index.website import open_snapshot
        from tail_index.indexdata import discover_indices
        from tail_index.index_reference import load_index_basket
        folder=Path(__file__).resolve().parents[1]/'缓存/网站'
        count=expected=0
        for path in sorted(folder.glob('*.zip')):
            snap=open_snapshot(folder,path.stem)
            codes=discover_indices(snap.directory,path.stem,required_providers=(),exclude_stale=True)
            expected+=len(codes)
            for code in codes:
                with self.subTest(day=path.stem,code=code):
                    basket,_,_=load_index_basket(code,path.stem,folder,snapshot=snap)
                    self.assertFalse(basket.empty)
                    count+=1
        self.assertGreater(expected,0)
        self.assertEqual(count,expected)

    def test_basket_loader_uses_only_calculation_file_and_native_korean_prices(self):
        from pathlib import Path
        from tail_index.index_reference import load_index_basket
        folder=Path(__file__).resolve().parents[1]/'缓存/网站'
        basket,date,sources=load_index_basket('NU116739','20261029',folder)
        self.assertEqual(len(sources),1)
        self.assertEqual(set(basket['报价币种']),{'KRW'})
        self.assertNotIn('调整后开盘参考价_USD',basket)
        self.assertEqual(basket.attrs['校验口径']['数据依据'],'仅计算清单')

    def setUp(self):
        self.assertTrue(callable(msci_reference_basis), '缺少按收益类型选择点位及除数的公共校验')

    def frames(self, return_type='std'):
        divisors = {'std':100, 'net':50, 'gross':40}
        levels = {'std':300, 'net':600, 'gross':750}
        metadata = pd.DataFrame({'Index Bloomberg Ticker':['ANYCODE']*2,
                                 'Index Return Type':[return_type]*2, 'MSCI Index Code':[101]*2})
        official = pd.DataFrame({'MSCI Index Code':[101]*2,
                                  'Effective Closing Number of Shares':[1000,1000],
                                  'Fraction of Shares Valid':[1000/divisors[return_type]]*2,
                                  'Index in USD':[levels[return_type]]*2,
                                  'Index Divisor USD':[divisors[return_type]]*2})
        for kind in divisors:
            official[f'Index in USD [{kind}]'] = levels[kind]
            official[f'Index Divisor USD [{kind}]'] = divisors[kind]
        return metadata, official

    def check(self, metadata, official):
        return msci_reference_basis('ANYCODE', metadata, official)

    def test_std_net_and_explicit_gross_select_matching_levels_and_divisors(self):
        for kind, level, divisor in [('std',300,100), ('net',600,50), ('gross',750,40)]:
            with self.subTest(kind=kind):
                basis = self.check(*self.frames(kind))
                self.assertEqual(basis['收益类型'], kind)
                self.assertEqual(basis['点位列'], f'Index in USD [{kind}]')
                self.assertEqual(basis['除数列'], f'Index Divisor USD [{kind}]')
                self.assertEqual(basis['基准点位'], level)
                self.assertEqual(basis['指数除数'], divisor)

    def test_std_does_not_require_net_fields(self):
        metadata, official = self.frames()
        official = official.drop(columns=['Index in USD [net]', 'Index Divisor USD [net]'])
        self.assertEqual(self.check(metadata, official)['收益类型'], 'std')

    def test_return_type_is_normalized_but_not_guessed_from_ticker(self):
        metadata, official = self.frames('net')
        metadata['Index Return Type'] = [' NET ', 'net']
        self.assertEqual(self.check(metadata, official)['收益类型'], 'net')

    def test_missing_unknown_conflicting_or_partially_missing_type_is_rejected(self):
        for values in [[None,None], ['unknown','unknown'], ['std','net'], ['std',None]]:
            with self.subTest(values=values):
                metadata, official = self.frames()
                metadata['Index Return Type'] = values
                with self.assertRaisesRegex(ValueError, '收益类型'):
                    self.check(metadata, official)

    def test_missing_target_ticker_or_type_column_is_rejected(self):
        metadata, official = self.frames()
        for altered in [metadata.iloc[:0], metadata.drop(columns='Index Return Type')]:
            with self.assertRaises(ValueError):
                self.check(altered, official)

    def test_metadata_and_verification_must_have_same_index_identity(self):
        metadata, official = self.frames()
        official['MSCI Index Code'] = 999
        with self.assertRaisesRegex(ValueError, '指数.*代码|身份'):
            self.check(metadata, official)

    def test_missing_selected_fields_does_not_fall_back_to_another_version(self):
        metadata, official = self.frames()
        for column in ['Index in USD [std]', 'Index Divisor USD [std]']:
            with self.assertRaisesRegex(ValueError, 'std|缺少'):
                self.check(metadata, official.drop(columns=column))

    def test_null_or_nonunique_level_and_divisor_are_rejected(self):
        for column, values in [('Index in USD [std]',[300,None]),
                               ('Index in USD [std]',[300,301]),
                               ('Index Divisor USD [std]',[100,101]),
                               ('Index Divisor USD [std]',[0,0])]:
            with self.subTest(column=column, values=values):
                metadata, official = self.frames()
                official[column] = values
                with self.assertRaises(ValueError):
                    self.check(metadata, official)

    def test_selected_divisor_must_reproduce_per_unit_shares(self):
        metadata, official = self.frames('net')
        official['Index Divisor USD [net]'] = 100
        official['Index Divisor USD'] = 100
        with self.assertRaisesRegex(ValueError, '股数|除数'):
            self.check(metadata, official)

    def test_generic_point_cannot_conflict_with_declared_version(self):
        metadata, official = self.frames()
        official['Index in USD'] = official['Index in USD [net]']
        with self.assertRaisesRegex(ValueError, '口径|版本'):
            self.check(metadata, official)

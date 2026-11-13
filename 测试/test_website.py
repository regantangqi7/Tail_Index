import io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
from zipfile import ZipFile,ZIP_DEFLATED
from tail_index.website import open_snapshot,update_website
def source(folder, name):
    raw = b'column,value\nA,1\n'
    return dict(dir=folder, name=name, path=folder+'/'+name, date='20261023', size=len(raw)), raw


class Session:
    def __init__(self):
        sources = [
            source('MSCI/AugmentedData/csv/指数计算清单', 'A_指数计算清单_20261023.csv'),
            source('Solactive/AugmentedData/csv/指数计算清单', 'B_指数计算清单_20261023.csv'),
            source('MSCI/AugmentedData/csv/指数计算清单验证', 'A_指数计算清单验证_20261023.csv'),
            source('MSCI/AugmentedData/csv/ConstituentWeight', 'MSCIIndexConstituentWeight_20261023.csv'),
            source('Solactive/AugmentedData/csv/opening', 'OPENINGVALUES_20261023.csv'),
            source('MSCI/FTPData/csv/D_5A', 'D_5A_20261023.csv'),
        ]
        self.directory = {'files': [item for item, raw in sources]}
        self.files = {item['path']: raw for item, raw in sources}
        self.downloads = []
        self.fail = None

    def open(self, url, timeout=30):
        if urlsplit(url).path == '/api/indexdata/list':
            return io.BytesIO(json.dumps(self.directory).encode())
        remote = parse_qs(urlsplit(url).query)['path'][0]
        self.downloads.append(remote)
        if remote == self.fail:
            raise OSError('模拟下载中断')
        return io.BytesIO(self.files[remote])



class WebsiteTests(unittest.TestCase):
    def test_ccx_mixed_nasdaq_nyse_codes_and_unknown_suffix(self):
        from tail_index.index_reference import load_index_basket
        from tail_index.order_template import resolve_order_identity
        for suffix in ['N','L']:
            with self.subTest(suffix=suffix),tempfile.TemporaryDirectory() as tmp:
                session=Session()
                item,_=source('CCX/AugmentedData/csv/指数计算清单','CCX45479_指数计算清单_20261023.csv')
                raw=('证券代码,证券简称,清单股数,调整后开盘参考价\nAAOI.O,AAOI,1,10\nCOHR.'+suffix+',Coherent,2,100\n').encode('utf-8')
                item['size']=len(raw);session.directory['files'].append(item);session.files[item['path']]=raw
                update_website('20261026',tmp,session=session)
                if suffix=='L':
                    with self.assertRaisesRegex(ValueError,'尚未映射'):
                        load_index_basket('CCX45479','20261026',tmp)
                else:
                    basket,_,_=load_index_basket('CCX45479','20261026',tmp)
                    self.assertEqual(basket['证券代码'].tolist(),['AAOI UW Equity','COHR UN Equity'])
                    self.assertEqual(basket['源证券代码'].tolist(),['AAOI.O','COHR.N'])
                    self.assertEqual(basket['报价币种'].tolist(),['USD','USD'])
                    identity=resolve_order_identity('COHR UN Equity',{'ID_MIC_PRIM_EXCH':'XNYS','EQY_PRIM_EXCH_SHRT':'UN'},{'纽交所'})
                    self.assertEqual(identity['交易市场'],'纽交所')

    def test_stale_baskets_are_excluded_but_seven_day_boundary_is_kept(self):
        from tail_index.indexdata import discover_indices
        session = Session()
        for code, date in [('C','20261024'), ('A','20261031'), ('B','20261031')]:
            provider = 'Solactive' if code == 'B' else 'MSCI'
            item, raw = source(provider+'/AugmentedData/csv/指数计算清单', f'{code}_指数计算清单_{date}.csv')
            item['date'] = date
            session.directory['files'].append(item)
            session.files[item['path']] = raw
        item, raw = source('MSCI/AugmentedData/csv/指数计算清单','OLD_指数计算清单_20261023.csv')
        session.directory['files'].append(item)
        session.files[item['path']] = raw
        excluded = []
        ready = discover_indices(session.directory,'20261031',exclude_stale=True,excluded=excluded)
        self.assertEqual(set(ready),{'A','B','C'})
        self.assertEqual(excluded[0]['指数代码'],'OLD')
        self.assertEqual(excluded[0]['过期天数'],8)
        with tempfile.TemporaryDirectory() as tmp:
            snap = update_website('20261031',tmp,session=session)
            self.assertEqual(len(snap.records),3)
            self.assertNotIn(item['path'],snap.records)

        # 剔除仅适用于过期材料，重复版本仍须报错。
        session.directory['files'].append(dict(ready['A']))
        with self.assertRaisesRegex(ValueError,'不唯一'):
            discover_indices(session.directory,'20261031',exclude_stale=True)

    def test_existing_snapshot_fetches_new_ccx_basket_and_normalizes_tickers(self):
        from tail_index.index_reference import load_index_basket
        from tail_index.website import ensure_snapshot, required_files

        session = Session()
        item, _ = source('CCX/AugmentedData/csv/指数计算清单', 'CCX45451_指数计算清单_20261023.csv')
        raw = ('证券代码,证券简称,清单股数,调整后开盘参考价,汇率\n'
               'MU.O,美光,2,100,6.66735\n').encode('utf-8')
        item['size'] = len(raw)
        session.directory['files'].append(item)
        session.files[item['path']] = raw
        with tempfile.TemporaryDirectory() as folder:
            def old_files(directory, as_of):
                return [entry for entry in required_files(directory, as_of)
                        if not entry['path'].startswith('CCX/')]

            with patch('tail_index.website.required_files', side_effect=old_files):
                old = update_website('20261026', folder, session=session)
            self.assertNotIn(item['path'], old.records)

            with patch('tail_index.website.login_website', return_value=session) as login:
                current = ensure_snapshot(folder, '20261026')
            login.assert_called_once()
            self.assertIn(item['path'], current.records)
            basket, date, _ = load_index_basket('CCX45451', '20261026', folder)
            self.assertEqual(date, '20261023')
            self.assertEqual(basket.attrs['校验口径']['供应商'], 'ccx')
            self.assertEqual(basket.iloc[0]['证券代码'], 'MU UW Equity')
            self.assertEqual(basket.iloc[0]['源证券代码'], 'MU.O')
            self.assertEqual(basket.iloc[0]['调整后开盘参考价_USD'], 100)

    def test_only_calculation_baskets_are_required(self):
        session=Session()
        session.directory['files']=[r for r in session.directory['files'] if '指数计算清单验证' not in r['dir'] and 'ConstituentWeight' not in r['dir'] and '/opening' not in r['dir']]
        with tempfile.TemporaryDirectory() as tmp:
            saved=update_website('20261026',tmp,session=session)
            self.assertEqual(len(saved.records),2)
            self.assertTrue(all('/指数计算清单/' in p for p in saved.records))

    def test_refresh_is_one_flat_zip_and_failed_refresh_preserves_it(self):
        with tempfile.TemporaryDirectory() as folder:
            session = Session()
            one = update_website('20261026',folder,session=session)
            self.assertEqual(len(list(Path(folder).iterdir())),1)
            before = one.folder.read_bytes()
            self.assertEqual(len(session.downloads),2)
            session.fail = list(session.files)[1]
            with self.assertRaises(OSError):update_website('20261026',folder,session=session)
            self.assertEqual(one.folder.read_bytes(),before)
            self.assertEqual(len(list(Path(folder).iterdir())),1)
            with self.assertRaises(FileNotFoundError):open_snapshot(folder,'20261027')

    def test_zip_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = update_website('20261026',folder,session=Session())
            item = next(r for r in saved.directory['files'] if r['path'] in saved.records)
            with ZipFile(saved.folder) as z: content = {name:z.read(name) for name in z.namelist()}
            content[item['path']] = content[item['path']].replace(b'A,1',b'A,2')
            with ZipFile(saved.folder,'w',ZIP_DEFLATED) as z:
                for name,raw in content.items():z.writestr(name,raw)
            with self.assertRaisesRegex(ValueError,'SHA256'):saved.read(item)

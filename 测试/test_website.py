import io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
from zipfile import ZipFile,ZIP_DEFLATED
from tail_index.website import ensure_snapshot,open_snapshot,update_website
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
    def test_recent_optional_rebalance_text_and_unreadable_notice(self):
        s=Session()
        def add_notice(code, date, raw):
            folder='MSCI/AugmentedData/txt/指数成分股调整预警/'+date
            item,_=source(folder,f'{code}_成分股调整预警_{date}.txt')
            item.update(date=date,size=len(raw))
            s.directory['files'].append(item)
            s.files[item['path']]=raw
            return item
        valid=add_notice('A','20261023','指数预告'.encode())
        invalid=add_notice('BAD','20261023',b'<HTML>login required</HTML>')
        old=add_notice('OLD','20260912',b'old notice')
        with tempfile.TemporaryDirectory() as folder:
            snap=update_website('20261026',folder,session=s)
            self.assertEqual(snap.read(valid),'指数预告'.encode())
            self.assertNotIn(invalid['path'],snap.records)
            self.assertNotIn(old['path'],s.downloads)
            self.assertIn(invalid['path'],snap.manifest['notice_errors'])

    def test_portable_snapshot_retains_manual_provenance(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = update_website('20261026',folder,session=Session())
            with ZipFile(saved.folder) as archive:
                files = {name:archive.read(name) for name in archive.namelist()}
            manifest = json.loads(files['manifest.json'])
            remote = manifest['files'][0]['path']
            manifest['files'][0]['source'] = 'manual_ccx_supplement'
            files['manifest.json'] = json.dumps(manifest).encode()
            with ZipFile(saved.folder,'w',ZIP_DEFLATED) as archive:
                for name,data in files.items():
                    archive.writestr(name,data)
            snapshot = ensure_snapshot(folder,'20261026')
            self.assertEqual(snapshot.source_info({'path':remote})['资料来源'],'人工补充清单')
            self.assertEqual(snapshot.source_info({'path':remote})['共享批次'],str(saved.folder))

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


    def test_valid_snapshot_is_reused_offline(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = update_website('20261026',folder,session=Session())
            with patch('tail_index.website.login_website') as login:
                current = ensure_snapshot(folder,'20261026')
            login.assert_not_called()
            self.assertEqual(current.records,saved.records)

    def test_invalid_snapshot_is_rebuilt_and_verified(self):
        for scenario in ('missing_manifest','missing_directory','bad_zip','bad_manifest',
                         'bad_directory_hash','missing_csv','modified_csv','wrong_date','duplicate_record'):
            with self.subTest(scenario=scenario),tempfile.TemporaryDirectory() as folder:
                session = Session()
                saved = update_website('20261026',folder,session=session)
                with ZipFile(saved.folder) as z:
                    content = {name:z.read(name) for name in z.namelist()}
                item = next(r for r in saved.directory['files'] if r['path'] in saved.records)
                if scenario == 'missing_manifest':
                    del content['manifest.json']
                elif scenario == 'missing_directory':
                    del content['indexdata_list.json']
                elif scenario == 'bad_manifest':
                    content['manifest.json'] = b'not json'
                elif scenario == 'bad_directory_hash':
                    content['indexdata_list.json'] += b' '
                elif scenario == 'missing_csv':
                    del content[item['path']]
                elif scenario == 'modified_csv':
                    content[item['path']] = b'column,value\nA,9\n'
                elif scenario in ('wrong_date','duplicate_record'):
                    manifest = json.loads(content['manifest.json'])
                    if scenario == 'wrong_date':
                        manifest['as_of'] = '20261025'
                    else:
                        manifest['files'].append(manifest['files'][0])
                    content['manifest.json'] = json.dumps(manifest).encode()
                if scenario == 'bad_zip':
                    saved.folder.write_bytes(b'PK\x03\x04')
                else:
                    with ZipFile(saved.folder,'w',ZIP_DEFLATED) as z:
                        for name,raw in content.items(): z.writestr(name,raw)
                with patch('tail_index.website.login_website',return_value=session) as login:
                    current = ensure_snapshot(folder,'20261026')
                login.assert_called_once()
                self.assertEqual(current.as_of,'20261026')
                self.assertEqual(current.read(item),session.files[item['path']])
                self.assertEqual(len(list(Path(folder).iterdir())),1)

    def test_missing_manifest_offline_has_actionable_error_without_deleting_zip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'20261026.zip'
            with ZipFile(path,'w',ZIP_DEFLATED) as z:
                z.writestr('some.csv','A,1')
            before = path.read_bytes()
            with self.assertRaisesRegex(ValueError,'manifest.json'):
                open_snapshot(folder,'20261026')
            with patch('tail_index.website.login_website',side_effect=OSError('模拟网络故障')):
                with self.assertRaisesRegex(ValueError,r'(?s)20261026.zip.*manifest.json.*模拟网络故障.*复制'):
                    ensure_snapshot(folder,'20261026')
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(len(list(Path(folder).iterdir())),1)


    def test_local_ccx_supplement_is_used_without_repacking_or_online_refresh(self):
        from tail_index.index_reference import load_index_basket
        from tail_index.indexdata import discover_indices
        with tempfile.TemporaryDirectory() as folder:
            saved = update_website('20261026',folder,session=Session())
            before = saved.folder.read_bytes()
            supplements = Path(folder)/'补充清单'
            supplements.mkdir()
            raw = '证券代码,证券简称,清单股数,调整后开盘参考价\nMU.O,美光科技,2,100\n'
            manual = supplements/'CCX45597_指数计算清单_20261026.csv'
            manual.write_text(raw,encoding='utf-8')
            (supplements/'CCX45599_指数计算清单_20261025.csv').write_text(raw,encoding='utf-8')
            with patch('tail_index.website.login_website') as login:
                snap = ensure_snapshot(folder,'20261026')
                available = discover_indices(snap.directory,'20261026',required_providers=(),exclude_stale=True)
                self.assertEqual(set(available),{'A','B','CCX45597'})
                basket,date,sources = load_index_basket('CCX45597','20261026',folder)
            login.assert_not_called()
            self.assertEqual(date,'20261026')
            self.assertEqual(basket['证券代码'].tolist(),['MU UW Equity'])
            self.assertEqual(sources[0]['资料来源'],'人工补充清单')
            self.assertEqual(sources[0]['共享批次'],str(manual.resolve()))
            self.assertEqual(saved.folder.read_bytes(),before)

    def test_official_same_date_ccx_file_takes_precedence(self):
        from tail_index.index_reference import load_index_basket
        session=Session()
        item,_=source('CCX/AugmentedData/csv/指数计算清单','CCX45597_指数计算清单_20261023.csv')
        raw='证券代码,证券简称,清单股数,调整后开盘参考价\nMU.O,美光科技,2,100\n'.encode()
        item['size']=len(raw)
        session.directory['files'].append(item)
        session.files[item['path']]=raw
        with tempfile.TemporaryDirectory() as folder:
            update_website('20261023',folder,session=session)
            supplements=Path(folder)/'补充清单'
            supplements.mkdir()
            (supplements/item['name']).write_text(raw.decode().replace('2,100','9,100'),encoding='utf-8')
            basket,_,sources=load_index_basket('CCX45597','20261023',folder)
            self.assertEqual(basket['清单股数'].tolist(),[2])
            self.assertEqual(sources[0]['资料来源'],'网站缓存')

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

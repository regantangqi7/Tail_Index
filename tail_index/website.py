"""每个日期一个可校验ZIP资料缓存，业务入口可自行补取。"""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlencode
from zipfile import ZipFile, ZIP_DEFLATED
from zoneinfo import ZoneInfo

from .indexdata import (SITE, cache_path, date_key, discover_indices,
                        login_website, read_directory, validate_csv_size)


def required_files(directory, as_of):
    # 清单股数由用户确认直接采用，不再下载验证、收益类型或开盘配套文件。
    return list(discover_indices(directory,as_of,exclude_stale=True).values())


class WebsiteSnapshot:
    def __init__(self, path, as_of):
        self.folder = Path(path).resolve()
        self.as_of = date_key(as_of)
        with ZipFile(self.folder) as archive:
            if len(archive.namelist()) != len(set(archive.namelist())):
                raise ValueError('资料ZIP存在重名成员')
            self.manifest = json.loads(archive.read('manifest.json'))
            raw = archive.read('indexdata_list.json')
        if self.manifest.get('schema_version')!=1 or self.manifest.get('as_of')!=self.as_of:
            raise ValueError('资料缓存版本或日期不符')
        if hashlib.sha256(raw).hexdigest()!=self.manifest['directory_sha256']:
            raise ValueError('资料目录SHA256不符；请明确刷新该日缓存')
        self.directory = json.loads(raw)
        self.records = {r['path']:r for r in self.manifest['files']}

    def read(self,item):
        remote = item['path']
        cache_path(self.folder.parent,remote)  # 仅校验路径；不解压至磁盘。
        record = self.records.get(remote)
        if record is None or record['date']!=item['date'] or record['directory_size']!=item['size']:
            raise ValueError(f'资料未绑定到本日缓存：{remote}')
        with ZipFile(self.folder) as archive: raw = archive.read(remote)
        if hashlib.sha256(raw).hexdigest()!=record['sha256']:
            raise ValueError(f'资料SHA256不符：{remote}')
        validate_csv_size(raw,item['size'],remote)
        return raw


def open_snapshot(data_dir,as_of):
    day = date_key(as_of)
    path = Path(data_dir).resolve()/(day+'.zip')
    if not path.is_file(): raise FileNotFoundError(f'缺少{day}网站资料')
    return WebsiteSnapshot(path,day)


def update_website(as_of,data_dir,*,session=None,site=SITE):
    day = date_key(as_of)
    session = session if session is not None else login_website(site)
    directory,raw_directory = read_directory(session,site)
    items = required_files(directory,day)
    folder = Path(data_dir).resolve()
    folder.mkdir(parents=True,exist_ok=True)
    fd,temp = tempfile.mkstemp(prefix='.网站_',suffix='.zip',dir=folder)
    os.close(fd)
    temp = Path(temp)
    try:
        records = []
        with ZipFile(temp,'w',ZIP_DEFLATED) as archive:
            for item in items:
                remote = item['path']
                cache_path(folder,remote)
                raw = session.open(site+'/api/indexdata/file?'+urlencode({'path':remote,'download':1}),timeout=45).read()
                validate_csv_size(raw,item['size'],remote)
                if not raw.strip() or raw.lstrip(b'\xef\xbb\xbf \r\n').lower().startswith((b'<html',b'<!doctype html')):
                    raise ValueError(f'网站未返回CSV：{remote}')
                archive.writestr(remote,raw)
                records.append(dict(path=remote,date=item['date'],directory_size=item['size'],
                                    bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest()))
            archive.writestr('indexdata_list.json',raw_directory)
            manifest = dict(schema_version=1,as_of=day,site=site,
                fetched_at=datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
                directory_sha256=hashlib.sha256(raw_directory).hexdigest(),files=records)
            archive.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
        verified = WebsiteSnapshot(temp,day)
        for item in items: verified.read(item)
        os.replace(temp,folder/(day+'.zip'))
    finally:
        temp.unlink(missing_ok=True)
    return open_snapshot(folder,day)


def ensure_snapshot(data_dir,as_of,*,refresh=False):
    path = Path(data_dir)/(date_key(as_of)+'.zip')
    if refresh or not path.exists():
        return update_website(as_of,data_dir)
    snapshot = open_snapshot(data_dir,as_of)
    selected = discover_indices(snapshot.directory,as_of,required_providers=(),exclude_stale=True)
    # 旧程序已保存网站目录，但可能未下载新支持的供应商清单。
    if any(item['path'] not in snapshot.records for item in selected.values()):
        return update_website(as_of,data_dir)
    return snapshot

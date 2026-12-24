"""每个日期一个可校验ZIP资料缓存，业务入口可自行补取。"""
from datetime import datetime, timedelta
from functools import cached_property
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlencode
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED
import warnings
import zlib
from zoneinfo import ZoneInfo

from .indexdata import (SITE, cache_path, date_key, discover_indices,
                        login_website, read_directory, validate_csv_size)


def required_files(directory, as_of):
    # 清单股数由用户确认直接采用，不再下载验证、收益类型或开盘配套文件。
    return list(discover_indices(directory,as_of,exclude_stale=True).values())


class SnapshotIntegrityError(ValueError):
    """缓存文件自身缺失、损坏或不符合当前格式；不可作为有效资料使用。"""


def _read_member(archive, member):
    try:
        return archive.read(member)
    except KeyError as error:
        raise SnapshotIntegrityError(f'ZIP缺少必要文件：{member}') from error
    except (BadZipFile, RuntimeError, NotImplementedError, zlib.error) as error:
        raise SnapshotIntegrityError(f'ZIP成员无法读取：{member}（{error}）') from error


def _read_json(raw, member):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise SnapshotIntegrityError(f'{member}格式不正确：{error}') from error


class WebsiteSnapshot:
    def __init__(self, path, as_of):
        self.folder = Path(path).resolve()
        self.as_of = date_key(as_of)
        try:
            with ZipFile(self.folder) as archive:
                names = archive.namelist()
                if len(names) != len(set(names)):
                    raise SnapshotIntegrityError('资料ZIP存在重名成员')
                self.manifest = _read_json(_read_member(archive,'manifest.json'),'manifest.json')
                raw = _read_member(archive,'indexdata_list.json')
        except BadZipFile as error:
            raise SnapshotIntegrityError(f'资料ZIP损坏或格式错误：{self.folder.name}') from error
        if (not isinstance(self.manifest,dict) or self.manifest.get('schema_version')!=1
                or self.manifest.get('as_of')!=self.as_of):
            raise SnapshotIntegrityError('资料缓存版本或日期不符')
        if hashlib.sha256(raw).hexdigest()!=self.manifest.get('directory_sha256'):
            raise SnapshotIntegrityError('资料目录SHA256不符；请明确刷新该日缓存')
        self.directory = _read_json(raw,'indexdata_list.json')
        if not isinstance(self.directory,dict) or not isinstance(self.directory.get('files'),list):
            raise SnapshotIntegrityError('资料目录格式错误：缺少files清单')
        for item in self.directory['files']:
            if (not isinstance(item,dict)
                    or any(not isinstance(item.get(k),str) or not item[k] for k in ('dir','name','path'))
                    or 'date' not in item or 'size' not in item):
                raise SnapshotIntegrityError('网站目录格式错误：文件记录字段不完整')
        records = self.manifest.get('files')
        if not isinstance(records,list):
            raise SnapshotIntegrityError('manifest.json缺少files清单')
        self.records = {}
        self.manual_files = {}
        for record in records:
            if (not isinstance(record,dict)
                    or any(not isinstance(record.get(k),str) or not record[k] for k in ('path','date','sha256'))
                    or 'directory_size' not in record):
                raise SnapshotIntegrityError('manifest.json文件记录字段不完整')
            if record['path'] in self.records:
                raise SnapshotIntegrityError(f'manifest.json存在重名文件：{record["path"]}')
            self.records[record['path']] = record

    def include_manual_ccx(self):
        """仅补充本日、网站未发布同日版本的CCX清单，不修改原ZIP或官方目录校验值。"""
        folder = self.folder.parent/'补充清单'
        if not folder.is_dir():
            return
        provider_dir = 'CCX/AugmentedData/csv/指数计算清单'
        official = {item['name'].casefold() for item in self.directory['files']
                    if item['dir'].casefold()==provider_dir.casefold()}
        for path in sorted(folder.iterdir()):
            match = re.fullmatch(r'(CCX[A-Z0-9]+)_指数计算清单_(\d{8})\.csv',path.name,re.I)
            if not path.is_file() or not match or match[2]!=self.as_of:
                continue
            name = f'{match[1].upper()}_指数计算清单_{self.as_of}.csv'
            if name.casefold() in official:
                continue  # 同日正式网站版本优先；人工文件不能覆盖它。
            remote = provider_dir+'/'+name
            if remote in self.manual_files:
                raise ValueError(f'人工补充清单同日文件重复：{name}')
            raw = path.read_bytes()
            try:
                validate_csv_size(raw,len(raw),path.name)
            except ValueError as error:
                raise ValueError(f'人工补充清单无法读取：{path}（{error}）') from error
            if not raw.strip() or raw.lstrip(b'\xef\xbb\xbf \r\n').lower().startswith((b'<html',b'<!doctype html')):
                raise ValueError(f'人工补充清单不是有效CSV：{path}')
            self.manual_files[remote] = (raw,path.resolve())
            self.directory['files'].append(dict(dir=provider_dir,name=name,path=remote,
                                                date=self.as_of,size=len(raw)))

    @cached_property
    def index_catalog(self):
        """仅本次打开的同日快照共享目录。各文件仍在 read 时核对内容。"""
        excluded = []
        selected = discover_indices(self.directory,self.as_of,required_providers=(),
                                    exclude_stale=True,excluded=excluded)
        return selected,excluded

    def source_info(self,item):
        if item['path'] in self.manual_files:
            return {'资料来源':'人工补充清单','共享批次':str(self.manual_files[item['path']][1])}
        if self.records[item['path']].get('source') == 'manual_ccx_supplement':
            return {'资料来源':'人工补充清单','共享批次':str(self.folder)}
        return {'资料来源':'网站缓存','共享批次':str(self.folder)}

    def read(self,item):
        remote = item['path']
        cache_path(self.folder.parent,remote)  # 仅校验路径；不解压至磁盘。
        if remote in self.manual_files:
            return self.manual_files[remote][0]
        record = self.records.get(remote)
        if record is None or record['date']!=item['date'] or record['directory_size']!=item['size']:
            raise SnapshotIntegrityError(f'资料未绑定到本日缓存：{remote}')
        try:
            with ZipFile(self.folder) as archive: raw = _read_member(archive,remote)
        except BadZipFile as error:
            raise SnapshotIntegrityError(f'资料ZIP损坏或格式错误：{self.folder.name}') from error
        if hashlib.sha256(raw).hexdigest()!=record['sha256']:
            raise SnapshotIntegrityError(f'资料SHA256不符：{remote}')
        try:
            validate_csv_size(raw,item['size'],remote)
        except (ValueError,TypeError) as error:
            raise SnapshotIntegrityError(f'资料内容或大小校验不符：{remote}（{error}）') from error
        return raw


def open_snapshot(data_dir,as_of):
    day = date_key(as_of)
    path = Path(data_dir).resolve()/(day+'.zip')
    if not path.is_file(): raise FileNotFoundError(f'缺少{day}网站资料')
    snapshot = WebsiteSnapshot(path,day)
    snapshot.include_manual_ccx()
    return snapshot


def _recent_notices(directory, day):
    cutoff = datetime.strptime(day,'%Y%m%d')
    first = (cutoff-timedelta(days=7)).strftime('%Y%m%d')
    last = (cutoff+timedelta(days=7)).strftime('%Y%m%d')
    for item in directory['files']:
        date = item.get('date') or ''
        if not isinstance(date,str) or not re.fullmatch(r'\d{8}',date) or not first<=date<=last:
            continue
        if not re.fullmatch(r'(?:MSCI|Solactive|CCX)/AugmentedData/txt/指数成分股调整预警/'+date, item['dir']):
            continue
        if (re.fullmatch(r'[A-Z0-9]+_成分股调整预警_'+date+r'\.txt',item['name'])
                and item['path']==item['dir']+'/'+item['name']):
            yield item


def _store_website_file(archive, session, site, folder, item, *, notice=False):
    remote = item['path']
    cache_path(folder,remote)
    if notice and not 0<int(item['size'])<=65536:
        raise ValueError('预警大小不在短文本范围内')
    url = site+'/api/indexdata/file?'+urlencode({'path':remote,'download':1})
    with session.open(url,timeout=12 if notice else 45) as response:
        raw = response.read(65540) if notice else response.read()
    validate_csv_size(raw,item['size'],remote)
    payload=raw.removeprefix(b'\xef\xbb\xbf').strip()
    if not payload or payload.lower().startswith((b'<html',b'<!doctype html')):
        raise ValueError(f'网站返回空文件或HTML：{remote}')
    if notice and any(ord(c)<32 and c not in '\r\n\t' for c in payload.decode('utf-8')):
        raise ValueError('预警包含非文本控制字符')
    archive.writestr(remote,raw)
    return dict(path=remote,date=item['date'],directory_size=item['size'],bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest())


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
                records.append(_store_website_file(archive,session,site,folder,item))
            notice_errors = {}
            denied = set()
            processed = set()
            for item in _recent_notices(directory,day):
                remote = item['path']
                category = (item['dir'].split('/')[0],item.get('hc'))
                if remote in processed:
                    continue
                processed.add(remote)
                if category in denied:
                    notice_errors[remote] = '同类预警正文下载未获授权'
                    continue
                try:
                    record = _store_website_file(archive,session,site,folder,item,notice=True)
                except HTTPError as error:
                    notice_errors[remote] = f'HTTP {error.code}'
                    if error.code in (401,403):
                        denied.add(category)
                except (ValueError,OSError,TypeError,HTTPException) as error:
                    notice_errors[remote] = str(error)
                else:
                    records.append(record)
            archive.writestr('indexdata_list.json',raw_directory)
            manifest = dict(schema_version=1,as_of=day,site=site,
                fetched_at=datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
                directory_sha256=hashlib.sha256(raw_directory).hexdigest(),files=records)
            if notice_errors:
                manifest['notice_errors'] = notice_errors
            archive.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
        verified = WebsiteSnapshot(temp,day)
        for item in items: verified.read(item)
        os.replace(temp,folder/(day+'.zip'))
    finally:
        temp.unlink(missing_ok=True)
    return open_snapshot(folder,day)


def ensure_snapshot(data_dir,as_of,*,refresh=False):
    day = date_key(as_of)
    path = Path(data_dir).resolve()/(day+'.zip')
    if refresh or not path.exists():
        return update_website(day,data_dir)
    try:
        snapshot = open_snapshot(data_dir,day)
        # 校验当前受支持、不过期的全部必要清单，包括实际CSV及SHA。
        # 旧程序保存过目录却未下载新供应商清单，也会触发自动重建。
        selected,_ = snapshot.index_catalog
        for item in selected.values():
            snapshot.read(item)
    except SnapshotIntegrityError as error:
        warnings.warn(f'{path.name}网站缓存校验不通过：{error}；正在尝试重新获取同日资料。',
                      RuntimeWarning,stacklevel=2)
        try:
            return update_website(day,data_dir)
        except Exception as refresh_error:
            # 更新使用临时ZIP校验后原子替换；网络失败时不删除旧文件，也不使用坏缓存。
            raise SnapshotIntegrityError(
                f'{path.name}网站缓存不可用：{error}。自动重新获取失败：{refresh_error}。'
                f'请将可联网电脑生成的完整同日ZIP复制到 {path.parent}，覆盖 {path.name} 后重跑；'
                '不要解压或重新打包。'
            ) from refresh_error
    return snapshot

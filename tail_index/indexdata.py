"""指数网站的公共目录、日期选择和登录规则。库存不使用网站。"""
from datetime import datetime
from getpass import getpass
import http.cookiejar
import json
import os
from pathlib import Path
import re
import urllib.parse
import urllib.request
from urllib.error import URLError
from .network import https_context,certificate_error

SITE = 'https://laofish.synology.me:2611'
CORE_PROVIDERS = ('msci', 'solactive')
PROVIDERS = (*CORE_PROVIDERS, 'ccx')


def date_key(value):
    """接受YYYYMMDD或YYYY-MM-DD；统一为可排序的8位日期。"""
    text = str(value).replace('-', '')
    parsed = datetime.strptime(text, '%Y%m%d')
    if parsed.strftime('%Y%m%d') != text:
        raise ValueError(f'日期格式不符：{value}')
    return text


def cache_path(folder, remote):
    """网站路径只能落在指定缓存目录内部。"""
    parts = str(remote).split('/')
    if any(p in {'', '.', '..'} for p in parts) or any(c in str(remote) for c in '\\:\x00'):
        raise ValueError(f'网站文件路径越界或格式不符：{remote}')
    base = Path(folder).resolve()
    local = base.joinpath(*parts).resolve()
    if not local.is_relative_to(base):
        raise ValueError('网站文件路径越界')
    return local


def website_password(*,prompt=True):
    """先读运行环境，再读Windows用户环境；旧Jupyter进程也能取得新设置。"""
    password = os.getenv('INDEXDATA_PASSWORD')
    if not password and os.name == 'nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
                password = winreg.QueryValueEx(key, 'INDEXDATA_PASSWORD')[0]
        except FileNotFoundError:
            pass
    return password or (getpass('指数网站访问密码：') if prompt else None)


def login_website(site=SITE,*,password=None):
    """登录后复用同一会话；不保存密码或登录凭证到业务文件。"""
    session = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        urllib.request.HTTPSHandler(context=https_context()))
    body = urllib.parse.urlencode({'password': website_password() if password is None else password}).encode()
    try:
        response = session.open(site + '/login', body, timeout=30)
        response.read()
    except URLError as error:
        explained=certificate_error(site,error)
        if explained is error: raise
        raise explained from error
    if '/login' in response.url:
        raise RuntimeError('指数网站登录失败，请检查INDEXDATA_PASSWORD。')
    return session


def read_directory(session, site=SITE):
    """每次在线运行重新取得目录，避免从旧目录遗漏新日期或新代码。"""
    raw = session.open(site + '/api/indexdata/list', timeout=30).read()
    directory = json.loads(raw)
    if not isinstance(directory, dict) or not isinstance(directory.get('files'), list):
        raise ValueError('网站未返回有效文件目录。')
    return directory, raw


def validate_csv_size(raw, expected, name):
    """网站目录与下载接口存在3字节BOM差异；不改写下载内容或其SHA。"""
    raw.decode('utf-8-sig')  # 必须是有效UTF-8；不使用忽略错误的解码。
    sizes = {len(raw)}
    sizes.add(len(raw)-3 if raw.startswith(b'\xef\xbb\xbf') else len(raw)+3)
    if int(expected) not in sizes:
        raise ValueError(f'文件大小与网站目录不符：{name}，目录{expected}，实际{len(raw)}')


class StaleMaterialError(ValueError):
    def __init__(self, item, age):
        self.item = item
        self.age = age
        super().__init__(f'材料过旧，超过7日：{item["path"]}')


def latest_file(directory, folder, prefixes, as_of):
    """在精确目录内取不晚于目标日的最新文件；重名、过旧、路径不符均停止。"""
    cutoff = date_key(as_of)
    prefixes = (prefixes,) if isinstance(prefixes, str) else tuple(prefixes)
    matches = []
    for entry in directory['files']:
        if entry['dir'].casefold() != folder.casefold():
            continue
        if not entry['name'].casefold().startswith(tuple(p.casefold() for p in prefixes)):
            continue
        date = date_key(entry['date'])
        if date > cutoff:
            continue
        if entry['path'] != entry['dir'] + '/' + entry['name']:
            raise ValueError('网站目录与文件路径不符')
        cache_path(Path.cwd(), entry['path'])
        matches.append(entry)
    if not matches:
        raise FileNotFoundError(f'缺少截至{cutoff}的材料：{folder}/{prefixes}')
    latest = max(date_key(f['date']) for f in matches)
    selected = [f for f in matches if date_key(f['date']) == latest]
    if len(selected) != 1:
        raise ValueError(f'同日源文件不唯一：{folder}/{prefixes}，请先核对。')
    age = (datetime.strptime(cutoff, '%Y%m%d') - datetime.strptime(latest, '%Y%m%d')).days
    if age > 7:
        raise StaleMaterialError(selected[0], age)
    return selected[0]


def discover_indices(directory, as_of, required_providers=CORE_PROVIDERS, *, exclude_stale=False, excluded=None):
    """计算清单文件按供应商和代码归并；历史版本不会增加指数数量。"""
    cutoff = date_key(as_of)
    groups = {}
    for entry in directory['files']:
        parts = entry['dir'].split('/')
        if len(parts) != 4 or parts[0].casefold() not in PROVIDERS:
            continue
        if [p.casefold() for p in parts[1:]] != ['augmenteddata', 'csv', '指数计算清单']:
            continue  # 不将“指数计算清单验证”等其他目录当作成分来源。
        match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9._-]*)_指数计算清单_(\d{8})\.csv', entry['name'], re.I)
        if not match or match[2] != date_key(entry['date']):
            raise ValueError(f'计算清单文件名与日期格式不符：{entry["name"]}')
        if match[2] <= cutoff:
            groups.setdefault((parts[0].casefold(), match[1].upper()), entry['dir'])
    found = {provider for provider, code in groups}
    for provider in required_providers:
        if provider not in found:
            raise ValueError(f'网站目录缺少{provider}截至测算日的指数计算清单。')
    result = {}
    seen = set()
    for (provider, code), folder in sorted(groups.items()):
        if code in seen:
            raise ValueError(f'不同供应商出现相同指数代码：{code}，请核对。')
        seen.add(code)
        try:
            selected = latest_file(directory, folder, code + '_指数计算清单_', cutoff)
        except StaleMaterialError as error:
            if not exclude_stale:
                raise
            if excluded is not None:
                excluded.append({'指数代码':code,'供应商':provider,'清单日期':error.item['date'],
                                 '测算日期':cutoff,'过期天数':error.age,
                                 '剔除原因':str(error),'文件':error.item['path']})
            continue
        result[code] = dict(selected, provider=provider)
    return result

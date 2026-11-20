"""从网站的供应商材料提取已核验的美元指数收盘点位。"""
from datetime import datetime, timedelta
from io import BytesIO
from urllib.parse import urlencode

import pandas as pd

from .indexdata import SITE, cache_path, login_website, read_directory, validate_csv_size, website_password
from .index_reference import _unique_value, msci_reference_basis, normalize_msci_columns, positive_decimal


def dated_rows(frame,ticker_field,code,day):
    rows = frame.loc[frame[ticker_field].str.strip().str.upper().eq(code)].copy()
    if rows.empty or not rows['Calculation Date'].astype(str).str.replace('-','',regex=False).eq(day).all():
        raise ValueError(f'{code}没有可核验的{day}计算日期记录')
    return rows


def solactive_close(frame,code,day):
    rows = dated_rows(frame,'Index BBG Ticker',code,day)
    if not rows['Currency'].eq('USD').all():
        raise ValueError(f'{code}收盘材料币种不是USD')
    return float(positive_decimal(_unique_value(rows,'Index Value',code),code))


def msci_close(metadata,verification,code,day):
    # 验证表的文件日期是开盘清单日。用估值日本身的成分权重表核对其上一收盘数据。
    metadata = dated_rows(normalize_msci_columns(metadata),'Index Bloomberg Ticker',code,day)
    official = normalize_msci_columns(verification)
    metadata = metadata.set_index('Security Ticker',verify_integrity=True)
    official = official.set_index('Security Ticker',verify_integrity=True)
    if set(metadata.index)!=set(official.index):
        raise ValueError(f'{code}估值日成分与验证文件不一致')
    for field in ('Price','Foreign Exchange Rate'):
        a = metadata[field].map(lambda v:positive_decimal(v,field))
        b = official[field].reindex(a.index).map(lambda v:positive_decimal(v,field))
        if not a.eq(b).all():
            raise ValueError(f'{code}估值日成分价格或汇率与验证文件不一致：{field}')
    return msci_reference_basis(code,metadata,official)['基准点位']


def fetch_index_closes(day,providers,*,session=None):
    """有网站凭据时按需读取供应商材料。返回找到的点位和未能核验的原因。"""
    managed = {code:p for code,p in providers.items() if p in {'msci','solactive'}}
    points,notes = {},{}
    if not managed:
        return points,notes
    if session is None:
        password = website_password(prompt=False)
        if not password:
            return points,dict.fromkeys(managed,'未配置网站访问凭据，无法自动读取供应商收盘材料')
    try:
        if session is None:
            session = login_website(password=password)
        directory,_ = read_directory(session)
    except (OSError,ValueError,RuntimeError) as error:
        return points,dict.fromkeys(managed,f'供应商网站读取失败：{error}')

    files = directory['files']
    frames = {}

    def read(folder,name,date):
        path = folder+'/'+name
        matches = [r for r in files if r['path']==path and r['date']==date]
        if len(matches)!=1:
            raise ValueError(f'缺少或无法唯一识别供应商材料：{path}')
        if path not in frames:
            cache_path('.',path)
            url = SITE+'/api/indexdata/file?'+urlencode({'path':path,'download':1})
            with session.open(url,timeout=15) as response:
                raw = response.read()
            validate_csv_size(raw,matches[0]['size'],path)
            frames[path] = pd.read_csv(BytesIO(raw),encoding='utf-8-sig',dtype=str)
        return frames[path],path

    cutoff = (datetime.strptime(day,'%Y%m%d')+timedelta(days=7)).strftime('%Y%m%d')
    msci_weights = 'MSCI/AugmentedData/csv/ConstituentWeight'
    msci_verification = 'MSCI/AugmentedData/csv/指数计算清单验证'
    for code,provider in managed.items():
        try:
            if provider=='solactive':
                source_date = day
                frame,path = read('Solactive/AugmentedData/csv/CLOSING',f'CLOSINGVALUES_{day}.csv',day)
                level = solactive_close(frame,code,day)
                source = 'Solactive CLOSINGVALUES'
            else:
                names = (f'IndexConstituentWeight_{day}.csv',f'MSCIIndexConstituentWeight_{day}.csv',
                         f'MSCIUSIndexConstituentWeight_{day}.csv')
                found = {r['name'] for r in files if r['dir']==msci_weights and r['date']==day}
                weight_name = next((name for name in names if name in found),names[0])
                metadata,weights_path = read(msci_weights,weight_name,day)
                dates = sorted({r['date'] for r in files if r['dir']==msci_verification and day<r['date']<=cutoff
                                and r['name']==f'{code}_指数计算清单验证_{r["date"]}.csv'})
                if not dates:
                    raise ValueError(f'{code}缺少估值日之后发布的收盘验证材料')
                source_date = dates[0]
                verification,path = read(msci_verification,f'{code}_指数计算清单验证_{source_date}.csv',source_date)
                level = msci_close(metadata,verification,code,day)
                path = path+'；'+weights_path
                source = 'MSCI 验证点位（已核对估值日成分权重表）'
            points[code] = {'参考点位':level,'来源':source,'来源文件':path,'文件日期':source_date}
        except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as error:
            notes[code] = str(error)
    return points,notes

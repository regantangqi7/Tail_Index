"""腾讯财经美港股快照、未复权日线及明确币对汇率。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import URLError
from .network import https_context,certificate_error
from .symbols import BRK_CLASS_PATTERN, us_quote_symbol

import pandas as pd

QUOTE_URL = 'https://qt.gtimg.cn/q='
DAY_URL = 'https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?'
QUOTE_ROWS = re.compile(r'v_([A-Za-z0-9._-]+)="([^"]*)"')
US_TICKER = re.compile(rf'([A-Z0-9][A-Z0-9.-]*|{BRK_CLASS_PATTERN}) (U[A-Z]|PQ) Equity')
HK_TICKER = re.compile(r'(\d{5}) HK Equity')
# 腾讯返回的市场代码，按市场核对清单，保留供应商真实代码用于审计。
US_MARKETS = {
    'OQ': ({'UW','UQ','UR'}, '纳斯达克'),
    'N': ({'UN'}, '纽交所'),
    'P': ({'UP'}, '纽交所'),
    'PS': ({'PQ','UV'}, '粉单市场'),
    'PK': ({'PQ','UV'}, '粉单市场'),
}


def get_bytes(url):
    request = Request(url, headers={'User-Agent':'Mozilla/5.0'})
    try:
        with urlopen(request, timeout=9, context=https_context()) as response:
            return response.read()
    except URLError as error:
        explained=certificate_error(url,error)
        if explained is error: raise
        raise explained from error


def utc_now(now=None):
    stamp = pd.Timestamp(now if now is not None else datetime.now(timezone.utc))
    return stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')


def positive(value):
    price = float(value)
    if not math.isfinite(price) or price <= 0:
        raise ValueError('价格不是有效正数')
    return price


def us_market(ticker, raw_code):
    match = US_TICKER.fullmatch(ticker)
    symbol, _, venue = str(raw_code).rpartition('.')
    if match is None or symbol != us_quote_symbol(match[1]):
        raise ValueError(f'清单代码{ticker}与腾讯证券代码{raw_code}冲突')
    if venue not in US_MARKETS:
        raise ValueError(f'{ticker}腾讯市场代码{venue}尚未映射')
    expected, market = US_MARKETS[venue]
    if match[2] not in expected|{'US'} or (symbol=='LKNCY' and venue not in {'PS','PK'}):
        raise ValueError(f'清单代码{ticker}与腾讯证券代码{raw_code}的市场冲突')
    return symbol, market


def equity_market(ticker, raw_code):
    '''依据腾讯市场与真实证券代码确认证券身份。'''
    hk = HK_TICKER.fullmatch(ticker)
    if hk:
        if str(raw_code) != hk[1]:
            raise ValueError(f'清单代码{ticker}与腾讯证券代码{raw_code}冲突')
        return hk[1], '港交所'
    return us_market(ticker, raw_code)


def _equity_rows(tickers, now):
    requests = {}
    for ticker in dict.fromkeys(tickers):
        hk = HK_TICKER.fullmatch(ticker)
        us = US_TICKER.fullmatch(ticker)
        if not hk and not us:
            raise ValueError(f'{ticker}不在当前美港股行情范围')
        requests.setdefault(('hk'+hk[1]) if hk else ('us'+us_quote_symbol(us[1])), []).append(ticker)
    keys = list(requests)
    if not keys:
        return {}, []
    batches = math.ceil(len(keys)/60)
    size = math.ceil(len(keys)/batches)
    groups = [keys[i:i+size] for i in range(0,len(keys),size)]

    def fetch(batch):
        try:
            raw = get_bytes(QUOTE_URL+','.join(batch)).decode('gbk')
            fields = {}
            for key, value in QUOTE_ROWS.findall(raw):
                if key not in batch:
                    continue
                if key in fields:
                    raise ValueError(f'腾讯返回重复代码{key}')
                fields[key] = value.split('~')
            return fields, []
        except (OSError, ValueError) as error:
            return {}, [f'腾讯行情批次请求失败：{error}']

    data, notes = {}, []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for fields, errors in pool.map(fetch,groups):
            data.update(fields)
            notes.extend(errors)
    result = {}
    for key, linked_tickers in requests.items():
        for ticker in linked_tickers:
            f = data.get(key, [])
            try:
                hk=bool(HK_TICKER.fullmatch(ticker))
                currency='HKD' if hk else 'USD'
                if hk:
                    # 港股报价使用实测字段：0为港股行情标识，75为货币，60为每手股数。
                    # 不能把同一港股的人民币/美元柜台误当港元股票。
                    if len(f)<76 or f[0]!='100' or f[75]!='HKD':
                        raise ValueError('缺少港股报价、字段不足或币种不是HKD')
                    lot=positive(f[60])
                    if not lot.is_integer():
                        raise ValueError('港股每手股数必须为正整数')
                    stamp=pd.Timestamp(datetime.strptime(f[30],'%Y/%m/%d %H:%M:%S')).tz_localize('Asia/Hong_Kong')
                else:
                    if len(f)<36 or f[35]!='USD':
                        raise ValueError('缺少报价、字段不足或币种不是USD')
                    stamp=pd.Timestamp(datetime.strptime(f[30],'%Y-%m-%d %H:%M:%S')).tz_localize('America/New_York')
                equity_market(ticker,f[2])
                price = positive(f[3])
                if not -pd.Timedelta(minutes=5) <= now-stamp <= pd.Timedelta(days=7):
                    raise ValueError(f'报价时间异常或过旧：{stamp}')
                result[ticker] = {'PX_LAST':price,'CRNCY':currency,'NAME':f[1],
                    'LAST_UPDATE_DT':stamp.date().isoformat(),'报价时间':stamp.isoformat(),
                    '行情来源':'腾讯财经','腾讯代码':f[2]}
                if hk:
                    result[ticker]['手数单位']=int(lot)
            except (ValueError, OverflowError) as error:
                notes.append(f'{ticker}：{error}')
    return result, notes


def equity_snapshot(tickers, *, now=None):
    stamp = utc_now(now)
    rows, notes = _equity_rows(tickers,stamp)
    if set(tickers)-rows.keys():
        raise ValueError('腾讯缺少可用成分行情：'+'；'.join(notes))
    frame = pd.DataFrame.from_dict(rows,orient='index').rename_axis('行情标识')
    return frame,notes,stamp


def stock_closes(tickers, as_of):
    target = datetime.strptime(as_of,'%Y%m%d').date()
    quotes, notes = _equity_rows(tickers,utc_now())

    def fetch(item):
        ticker, quote = item
        key = ('hk' if quote['CRNCY']=='HKD' else 'us')+quote['腾讯代码']
        # 此端点的结束日期不包含在结果中。只读取 day，排除复权序列及 qt 快照。
        query = urlencode({'param':f'{key},day,{target},{target+timedelta(days=1)},3,'})
        try:
            body = json.loads(get_bytes(DAY_URL+query))
            if body['code']!=0:
                raise ValueError('日线接口未返回数据')
            days = body['data'][key]['day']
            rows = [row for row in days if row[0]==target.isoformat()]
            if len(rows)!=1:
                raise ValueError('该日未复权日线缺失或重复')
            return ticker, {'PX_LAST':positive(rows[0][2]),'价格日期':target.isoformat(),
                '来源':f'腾讯财经日K（{quote["CRNCY"]}，未复权）','证券名称':quote['NAME'],'行情代码':key,'币种':quote['CRNCY']}, None
        except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
            return ticker, None, f'{ticker}：{error}'

    result = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for ticker,row,error in pool.map(fetch,quotes.items()):
            if error: notes.append(error)
            else: result[ticker] = row
    return result,notes


def currency_pairs(pairs,*,now=None):
    """读取明确的腾讯汇率币对（每一单位base对应quote），拒绝未返回或错误市场/时点。"""
    pairs=list(dict.fromkeys(pairs))
    if not pairs or not all(re.fullmatch(r'[A-Z]{6}', p) for p in pairs):
        raise ValueError('汇率币对代码无效')
    raw=get_bytes(QUOTE_URL+','.join('fx'+p for p in pairs)).decode('gbk')
    payload=QUOTE_ROWS.findall(raw)
    clock=utc_now(now)
    result={}
    for pair in pairs:
        key='fx'+pair
        quotes=[v.split('~') for k,v in payload if k==key]
        if len(quotes)!=1 or len(quotes[0])<6 or quotes[0][0]!='310' or quotes[0][2]!=pair:
            raise ValueError(f'腾讯未返回唯一有效的{pair[:3]}/{pair[3:]}币对')
        fields=quotes[0]
        rate=positive(fields[3])
        stamp=pd.Timestamp(datetime.strptime(fields[5],'%Y%m%d%H%M%S'),tz='Asia/Shanghai')
        if not -pd.Timedelta(minutes=5) <= clock-stamp <= pd.Timedelta(days=7):
            raise ValueError(f'腾讯{pair[:3]}/{pair[3:]}报价时间异常或过旧：{stamp}')
        result[pair]={'provider':'腾讯财经','symbol':key,'base':pair[:3],'quote':pair[3:],'rate':rate,
                      'quote_time':stamp.isoformat(),'quote_date':stamp.date().isoformat(),
                      'fetched_at':clock.isoformat(),'time_precision':'second','interval':'latest'}
    return result


def usd_cny(*,now=None):
    return currency_pairs(['USDCNY'],now=now)['USDCNY']

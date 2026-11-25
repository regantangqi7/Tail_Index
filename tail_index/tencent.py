"""腾讯财经美股快照、未复权日线及在岸美元兑人民币。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd

QUOTE_URL = 'https://qt.gtimg.cn/q='
DAY_URL = 'https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?'
QUOTE_ROWS = re.compile(r'v_([A-Za-z0-9._-]+)="([^"]*)"')
US_TICKER = re.compile(r'([A-Z0-9][A-Z0-9.-]*) (U[A-Z]|PQ) Equity')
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
    with urlopen(request, timeout=9) as response:
        return response.read()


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
    if match is None or symbol != match[1]:
        raise ValueError(f'清单代码{ticker}与腾讯证券代码{raw_code}冲突')
    if venue not in US_MARKETS:
        raise ValueError(f'{ticker}腾讯市场代码{venue}尚未映射')
    expected, market = US_MARKETS[venue]
    if match[2] not in expected|{'US'} or (symbol=='LKNCY' and venue not in {'PS','PK'}):
        raise ValueError(f'清单代码{ticker}与腾讯证券代码{raw_code}的市场冲突')
    return symbol, market


def _equity_rows(tickers, now):
    requests = {}
    for ticker in dict.fromkeys(tickers):
        match = US_TICKER.fullmatch(ticker)
        if match is None:
            raise ValueError(f'{ticker}不在当前美元股票行情范围')
        requests.setdefault('us'+match[1], []).append(ticker)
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
                if len(f)<36 or f[35]!='USD':
                    raise ValueError('缺少报价、字段不足或币种不是USD')
                us_market(ticker,f[2])
                price = positive(f[3])
                stamp = pd.Timestamp(datetime.strptime(f[30],'%Y-%m-%d %H:%M:%S')).tz_localize('America/New_York')
                if not -pd.Timedelta(minutes=5) <= now-stamp <= pd.Timedelta(days=7):
                    raise ValueError(f'报价时间异常或过旧：{stamp}')
                result[ticker] = {'PX_LAST':price,'CRNCY':'USD','NAME':f[1],
                    'LAST_UPDATE_DT':stamp.date().isoformat(),'报价时间':stamp.isoformat(),
                    '行情来源':'腾讯财经','腾讯代码':f[2]}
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
        key = 'us'+quote['腾讯代码']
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
                '来源':'腾讯财经日K（USD，未复权）','证券名称':quote['NAME'],'行情代码':key}, None
        except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
            return ticker, None, f'{ticker}：{error}'

    result = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for ticker,row,error in pool.map(fetch,quotes.items()):
            if error: notes.append(error)
            else: result[ticker] = row
    return result,notes


def usd_cny(*,now=None):
    raw = get_bytes(QUOTE_URL+'fxUSDCNY').decode('gbk')
    quotes = [v.split('~') for k,v in QUOTE_ROWS.findall(raw) if k=='fxUSDCNY']
    if len(quotes)!=1 or len(quotes[0])<6 or quotes[0][2]!='USDCNY':
        raise ValueError('腾讯未返回唯一有效的USD/CNY币对')
    fields = quotes[0]
    rate = positive(fields[3])
    stamp = pd.Timestamp(datetime.strptime(fields[5],'%Y%m%d%H%M%S'),tz='Asia/Shanghai')
    clock = utc_now(now)
    if not -pd.Timedelta(minutes=5) <= clock-stamp <= pd.Timedelta(days=7):
        raise ValueError(f'腾讯USD/CNY报价时间异常或过旧：{stamp}')
    return {'provider':'腾讯财经','symbol':'fxUSDCNY','base':'USD','quote':'CNY','rate':rate,
            'quote_time':stamp.isoformat(),'quote_date':stamp.date().isoformat(),
            'fetched_at':clock.isoformat(),'time_precision':'second','interval':'latest'}

"""收盘估值只使用指定日期；当前参考行情另由实时入口获取。"""
import json
from datetime import datetime, time
from zoneinfo import ZoneInfo
from pathlib import Path
import numpy as np
import pandas as pd

from .reports import day
from .storage import atomic_json


def require_completed_session(as_of,now=None):
    current = pd.Timestamp(now if now is not None else datetime.now(ZoneInfo('America/New_York')))
    if current.tzinfo is None: raise ValueError('收盘时间校验需要带时区的当前时间')
    current = current.tz_convert('America/New_York')
    target = datetime.strptime(day(as_of),'%Y%m%d').date()
    if target > current.date() or (target==current.date() and current.time()<time(16,15)):
        raise ValueError('指定美股交易日尚未完成：请在纽约时间16:15后生成收盘跟踪，或选择此前已结束的交易日')


def validate_closes(frame,codes,as_of):
    required = {'代码','价格','价格日期','来源','链接'}
    if not required.issubset(frame.columns): raise ValueError('收盘行情缺少必要字段')
    if frame['代码'].duplicated().any(): raise ValueError('收盘行情有重复代码')
    selected = frame.loc[frame['代码'].isin(codes)].copy()
    if set(codes)-set(selected['代码']): raise ValueError(f'缺少收盘行情：{sorted(set(codes)-set(selected["代码"]))}')
    dates = pd.to_datetime(selected['价格日期'],errors='coerce')
    if dates.isna().any() or not dates.dt.strftime('%Y%m%d').eq(day(as_of)).all():
        raise ValueError('收盘行情日期与指定估值日不同，禁止以前日替代')
    price = pd.to_numeric(selected['价格'],errors='coerce')
    if not np.isfinite(price).all() or price.le(0).any(): raise ValueError('收盘价格应为有效正数')
    if selected[['来源','链接']].isna().any().any(): raise ValueError('收盘行情缺少来源')
    selected['价格'] = price
    selected['价格日期'] = dates.dt.strftime('%Y-%m-%d')
    return selected


def closing_prices(root,as_of,index_codes,stock_links,*,refresh=False,manual_indices='',host='localhost',port=8194):
    from .bloomberg_data import historical_prices
    require_completed_session(as_of)
    daykey = day(as_of)
    date = pd.Timestamp(daykey).strftime('%Y-%m-%d')
    path = Path(root)/'缓存/行情'/f'行情快照_{date}.json'
    cache = {'估值日':date,'指数':[],'股票':[],'说明':[]}
    if path.exists() and not refresh:
        cache = json.loads(path.read_text(encoding='utf-8'))
        if cache.get('估值日')!=date: raise ValueError('行情缓存估值日不符，请明确刷新')
    idx = pd.DataFrame(cache['指数'],columns=['指数代码','参考点位','价格日期','来源','链接'])
    stk = pd.DataFrame(cache['股票'],columns=['证券代码','证券名称','当前价格','价格日期','来源','链接'])
    if manual_indices:
        manual = pd.read_csv(manual_indices,dtype={'指数代码':str},encoding='utf-8-sig')
        needed = {'指数代码','收盘点位','价格日期','来源'}
        if not needed.issubset(manual): raise ValueError('指数收盘价CSV需要指数代码、收盘点位、价格日期、来源')
        manual = manual.rename(columns={'收盘点位':'参考点位'})
        manual['链接'] = manual['指数代码']+' Index'
        validate_closes(manual.rename(columns={'指数代码':'代码','参考点位':'价格'}),list(manual['指数代码']),daykey)
        idx = pd.concat([idx.loc[~idx['指数代码'].isin(manual['指数代码'])],manual],ignore_index=True)
    links = {**{c:c+' Index' for c in index_codes},**stock_links}
    if set(index_codes)&set(stock_links): raise ValueError('指数与股票代码冲突')
    cached = pd.concat([idx.rename(columns={'指数代码':'代码','参考点位':'价格'}),
                        stk.rename(columns={'证券代码':'代码','当前价格':'价格'})],ignore_index=True)
    missing = set(links)-set(cached['代码'])
    if missing:
        fetched,notes = historical_prices([links[c] for c in sorted(missing)],daykey,host,port)
        absent = [c for c in missing if links[c] not in fetched]
        if absent: raise ValueError(f'{date}缺少收盘行情：{sorted(absent)}；指数可在输入参数指定收盘价CSV。'+ '; '.join(notes))
        for code in sorted(missing):
            q = fetched[links[code]]
            common = {'价格日期':q['价格日期'],'来源':'彭博历史PX_LAST（USD，未复权）','链接':links[code]}
            if code in index_codes:
                idx.loc[len(idx)] = {'指数代码':code,'参考点位':q['PX_LAST'],**common}
            else:
                stk.loc[len(stk)] = {'证券代码':code,'证券名称':code,'当前价格':q['PX_LAST'],**common}
    iq = validate_closes(idx.rename(columns={'指数代码':'代码','参考点位':'价格'}),list(index_codes),daykey)
    sq = validate_closes(stk.rename(columns={'证券代码':'代码','当前价格':'价格'}),list(stock_links),daykey)
    for _,row in pd.concat([iq,sq]).iterrows():
        if row['链接'] != links[row['代码']]: raise ValueError(f'{row["代码"]}缓存行情链接与本次估值证券不同，请刷新行情')
    if missing or refresh:
        atomic_json(path,{'估值日':date,'获取时间':datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
                          '收盘时间校验':'已过纽约时间16:15；只接受指定日PX_LAST',
                          '指数':idx.to_dict('records'),'股票':stk.to_dict('records'),
                          '说明':['指定日PX_LAST；库存不依赖该缓存']})
    return (iq.rename(columns={'代码':'指数代码','价格':'参考点位'}),
            sq.rename(columns={'代码':'证券代码','价格':'当前价格'}))

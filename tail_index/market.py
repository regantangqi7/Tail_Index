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


def closing_prices(root,as_of,index_codes,stock_links,*,refresh=False,manual_indices='',manual_stocks='',
                   quote_source='tencent',host='localhost',port=8194,allow_missing_indices=False,supplier_indices=None,expected_stock_markets=None):
    require_completed_session(as_of)
    daykey = day(as_of)
    date = pd.Timestamp(daykey).strftime('%Y-%m-%d')
    path = Path(root)/'缓存/行情'/f'行情快照_{date}.json'
    cache = {'估值日':date,'指数':[],'股票':[],'说明':[]}
    if path.exists() and not refresh:
        cache = json.loads(path.read_text(encoding='utf-8'))
        if cache.get('估值日')!=date: raise ValueError('行情缓存估值日不符，请明确刷新')
    idx_columns=['指数代码','参考点位','价格日期','来源','链接','来源文件','文件日期']
    idx = pd.DataFrame(cache['指数'],columns=idx_columns)
    if not manual_indices:
        local = Path(root)/'输入/指数收盘点位'/f'指数收盘点位_{daykey}.csv'
        if local.is_file(): manual_indices=local
    stk_columns=['证券代码','证券名称','当前价格','价格日期','来源','链接','行情代码']
    stk = pd.DataFrame(cache['股票'],columns=stk_columns)
    if manual_indices:
        manual = pd.read_csv(manual_indices,dtype={'指数代码':str,'文件日期':str},encoding='utf-8-sig')
        needed = {'指数代码','收盘点位','价格日期','来源'}
        if not needed.issubset(manual): raise ValueError('指数收盘价CSV需要指数代码、收盘点位、价格日期、来源')
        manual = manual.rename(columns={'收盘点位':'参考点位'})
        manual['链接'] = manual['指数代码']+' Index'
        validate_closes(manual.rename(columns={'指数代码':'代码','参考点位':'价格'}),list(manual['指数代码']),daykey)
        idx = pd.concat([idx.loc[~idx['指数代码'].isin(manual['指数代码'])],manual.reindex(columns=idx_columns)],ignore_index=True)
    index_notes = {}
    supplier_points = {}
    if quote_source=='tencent' and supplier_indices:
        requested = {c:supplier_indices[c] for c in index_codes if c in supplier_indices and c not in set(idx['指数代码'])}
        if requested:
            from .index_closes import fetch_index_closes
            supplier_points,index_notes = fetch_index_closes(daykey,requested)
            if supplier_points:
                rows = [{'指数代码':c,'价格日期':date,'链接':c+' Index',**quote} for c,quote in supplier_points.items()]
                idx = pd.concat([idx,pd.DataFrame(rows,columns=idx_columns)],ignore_index=True)
    if manual_stocks:
        manual = pd.read_csv(manual_stocks,dtype={'证券代码':str},encoding='utf-8-sig')
        required = {'证券代码','收盘价USD','价格日期','来源'}
        if not required.issubset(manual): raise ValueError(f'股票收盘价CSV缺少字段：{sorted(required-set(manual))}')
        manual['链接'] = manual['证券代码'].map(stock_links)
        manual['证券名称'] = manual['证券代码']
        manual = manual.loc[manual['链接'].notna()].rename(columns={'收盘价USD':'当前价格'}).reindex(columns=stk_columns)
        validate_closes(manual.rename(columns={'证券代码':'代码','当前价格':'价格'}),manual['证券代码'],daykey)
        stk = pd.concat([stk.loc[~stk['证券代码'].isin(manual['证券代码'])],manual],ignore_index=True)
    links = {**{c:c+' Index' for c in index_codes},**stock_links}
    if set(index_codes)&set(stock_links): raise ValueError('指数与股票代码冲突')
    cached = pd.concat([idx.rename(columns={'指数代码':'代码','参考点位':'价格'}),
                        stk.rename(columns={'证券代码':'代码','当前价格':'价格'})],ignore_index=True)
    missing = set(links)-set(cached['代码'])
    if missing:
        if quote_source=='tencent':
            from .tencent import stock_closes
            missing_indices=sorted(set(index_codes)&missing)
            if missing_indices and not allow_missing_indices:
                raise ValueError(f'{date}缺少定制指数收盘点位：{missing_indices}。请通过INDEX_CLOSE_FILE提供同日供应商收盘点位CSV。')
            missing -= set(missing_indices)
            fetched,notes = stock_closes([links[c] for c in sorted(missing)],daykey) if missing else ({},[])
        elif quote_source=='bloomberg':
            from .bloomberg_data import historical_prices
            fetched,notes = historical_prices([links[c] for c in sorted(missing)],daykey,host,port)
        else:
            raise ValueError('收盘行情来源须为tencent或bloomberg')
        absent = [c for c in missing if links[c] not in fetched]
        if absent: raise ValueError(f'{date}缺少收盘行情：{sorted(absent)}。可通过STOCK_CLOSE_FILE补入同日USD收盘价。'+ '; '.join(notes))
        for code in sorted(missing):
            q = fetched[links[code]]
            common = {'价格日期':q['价格日期'],'来源':q.get('来源','彭博历史PX_LAST（USD，未复权）'),'链接':links[code]}
            if code in index_codes:
                idx.loc[len(idx)] = {'指数代码':code,'参考点位':q['PX_LAST'],**common}
            else:
                stk.loc[len(stk)] = {'证券代码':code,'证券名称':q.get('证券名称',code),'当前价格':q['PX_LAST'],
                                     '行情代码':q.get('行情代码'),**common}
    available_indices=[code for code in index_codes if not allow_missing_indices or code in set(idx['指数代码'])]
    iq = validate_closes(idx.rename(columns={'指数代码':'代码','参考点位':'价格'}),available_indices,daykey)
    sq = validate_closes(stk.rename(columns={'证券代码':'代码','当前价格':'价格'}),list(stock_links),daykey)
    for _,row in pd.concat([iq,sq]).iterrows():
        if row['链接'] != links[row['代码']]: raise ValueError(f'{row["代码"]}缓存行情链接与本次估值证券不同，请刷新行情')
    # 既有US行情标识仍可复用；若有腾讯真实行情代码，核实其市场与当前清单一致。
    from .tencent import us_market
    for _,row in sq.iterrows():
        expected=(expected_stock_markets or {}).get(row['代码'])
        raw=row.get('行情代码')
        if expected and isinstance(raw,str) and raw.startswith('us'):
            _,market=us_market(links[row['代码']],raw[2:])
            if market!=expected:
                raise ValueError(f'{row["代码"]}清单市场{expected}与收盘行情市场{market}冲突，请核对')
    if missing or refresh or manual_indices or manual_stocks or supplier_points:
        atomic_json(path,{'估值日':date,'获取时间':datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),
                          '收盘时间校验':'已过指定日纽约时间16:15；只接受指定日收盘价',
                          '指数':idx.to_dict('records'),'股票':stk.to_dict('records'),
                          '说明':['指定日USD收盘价；库存不依赖该缓存']})
    iq.attrs['未取到点位原因'] = index_notes
    return (iq.rename(columns={'代码':'指数代码','价格':'参考点位'}),
            sq.rename(columns={'代码':'证券代码','价格':'当前价格'}))

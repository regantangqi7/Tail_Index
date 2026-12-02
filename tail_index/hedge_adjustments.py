"""独立对冲调整与跨券商迁移：保留真实金额，不猜客户或指数归属。"""
from decimal import Decimal
import pandas as pd

TAGS={'定制化指数对冲调整':'对冲调整','定制化指数组合调整':'组合迁移'}


def correction_pairs(reports, path, as_of):
    """以用户明确指定的源行和数量计算往返价差，供执行复盘。"""
    from collections import defaultdict
    from .reports import day, number

    pairs = pd.read_csv(path, dtype=str, keep_default_na=False, encoding='utf-8-sig')
    columns = ['调整交易日','原成交文件','原成交行','调整成交文件','调整成交行','配对股数']
    if not set(columns).issubset(pairs):
        raise ValueError('纠错配对CSV需要列：'+'、'.join(columns))
    fills = defaultdict(list)
    adjustments = getattr(reports,'adjustment_trades',None)
    for frame, is_adjustment in [(reports.stock_trades,False),(adjustments,True)]:
        if frame is None or frame.empty:
            continue
        for fill in frame.to_dict('records'):
            if is_adjustment and fill['调整类型'] != '对冲调整':
                continue
            fills[str(fill['源文件']),int(fill['源行'])].append((fill,is_adjustment))

    def locate(filename, line):
        key = (filename.strip(),int(line))
        if len(fills.get(key,())) != 1:
            raise ValueError(f'纠错配对无法唯一定位 {filename}!{line}')
        return key, *fills[key][0]

    used = defaultdict(Decimal)
    seen_pairs = set()
    result = []
    for date, source, line, target, target_line, shares in pairs[columns].itertuples(index=False,name=None):
        if day(date) > day(as_of):
            continue
        original_key, original, _ = locate(source,line)
        adjusted_key, adjusted, is_adjustment = locate(target,target_line)
        if (original_key,adjusted_key) in seen_pairs:
            raise ValueError('纠错配对的两笔源成交重复，请将配对数量汇总到一行')
        seen_pairs.add((original_key,adjusted_key))
        if not is_adjustment or day(adjusted['日期']) != day(date):
            raise ValueError(f'{target}!{target_line}未找到指定日的对冲调整成交')
        if (original['证券代码'] != adjusted['证券代码'] or original['买卖方向'] == adjusted['买卖方向']
                or original['币种'] != adjusted['币种']):
            raise ValueError(f'{source}!{line}与{target}!{target_line}的证券、方向或币种不符合纠错配对')
        if day(original['日期']) > day(date):
            raise ValueError('纠错配对的原成交晚于调整')
        if day(original['日期']) == day(date):
            end = pd.to_datetime(original.get('末次成交时间_市场'),utc=True)
            start = pd.to_datetime(adjusted.get('首次成交时间_市场'),utc=True)
            if pd.isna(end) or pd.isna(start) or end > start:
                raise ValueError('同日纠错配对需要可核对先后顺序的实际成交时间')
        qty = number(shares,'纠错配对股数')
        for key,fill in [(original_key,original),(adjusted_key,adjusted)]:
            used[key] += qty
            if used[key] > number(fill['交易数量'],'成交数量'):
                raise ValueError(f'{key}累计配对数量超过实际成交')
        original_price = number(original['交易金额'],'成交金额')/number(original['交易数量'],'成交数量')
        adjusted_price = number(adjusted['交易金额'],'成交金额')/number(adjusted['交易数量'],'成交数量')
        sign = 1 if adjusted['买卖方向']=='买入' else -1
        result.append(dict(zip(columns,[date,source,line,target,target_line,qty]),
            证券代码=adjusted['证券代码'],币种=adjusted['币种'],调整方向=adjusted['买卖方向'],
            原成交均价=original_price,调整成交均价=adjusted_price,
            纠错价差成本_原币=qty*(adjusted_price-original_price)*sign))
    return pd.DataFrame(result,columns=[*columns,'证券代码','币种','调整方向','原成交均价','调整成交均价','纠错价差成本_原币'])


def validate_migrations(frame):
    for key,g in frame.loc[frame['调整类型'].eq('组合迁移')].groupby(['日期','证券代码'],sort=False):
        qty=sum((Decimal(str(r['交易数量']))*(1 if r['买卖方向']=='买入' else -1) for _,r in g.iterrows()),Decimal(0))
        if qty: raise ValueError(f'{key}组合迁移买卖股数未配平，请补齐各经纪商实际成交，不能当作对冲调仓')


def load_adjustments(files):
    from .reports import execution_rows_for_day,raw_execution_rows
    frames=[]
    for date,path in files:
        rows,_=execution_rows_for_day(path,date)
        tagged=[(n,r) for n,r in rows if str(r.get('备注') or '').strip() in TAGS]
        if not tagged: continue
        transformed=[(n,dict(r,备注='ADJUSTMENT_1')) for n,r in tagged]
        frame,_=raw_execution_rows(path,date,['ADJUSTMENT'],currency='AUTO',source_rows=transformed)
        if frame.empty:continue
        originals={n:r for n,r in tagged}
        frame['备注']=[str(originals[n]['备注']).strip() for n in frame['源行']]
        frame['调整类型']=frame['备注'].map(TAGS)
        frame['归属状态']='未分配客户/指数，仅纳入业务汇总'
        frame=frame.drop(columns=['指数代码'])
        frames.append(frame)
    if not frames:return pd.DataFrame(columns=['日期','调整类型','证券代码','买卖方向','交易数量','交易金额'])
    out=pd.concat(frames,ignore_index=True)
    validate_migrations(out)
    return out


def adjustment_pnl(frame,prices):
    """独立调整子账的损益贡献；原币现金流及损益不得直接标成USD。"""
    from .holdings import moving_average_pnl,currency_map,native_amounts
    keys=['调整类型','证券代码']
    by_code=currency_map(frame,'证券代码')
    explicit=set(by_code.values())-{'USD'}
    if explicit:
        parts=[]
        for currency in dict.fromkeys(by_code.values()):
            part=frame.loc[frame['证券代码'].map(by_code).eq(currency)].drop(columns=['币种'],errors='ignore')
            parts.append(native_amounts(adjustment_pnl(part,prices),currency,explicit=True))
        return pd.concat(parts,ignore_index=True)
    pnl=moving_average_pnl(frame,keys,'交易数量',prices)
    totals=[]
    for key,g in frame.groupby(keys,sort=False):
        buy=g.loc[g['买卖方向'].eq('买入')];sell=g.loc[g['买卖方向'].eq('卖出')]
        qty=buy['交易数量'].sum()-sell['交易数量'].sum()
        totals.append(dict(zip(keys,key),净股数=qty,买入成交金额USD=buy['交易金额'].sum(),
                           卖出成交金额USD=sell['交易金额'].sum()))
    return pd.DataFrame(totals).merge(pnl,on=keys,validate='one_to_one')

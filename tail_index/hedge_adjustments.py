"""独立对冲调整与跨券商迁移：保留真实金额，不猜客户或指数归属。"""
from decimal import Decimal
import pandas as pd

TAGS={'定制化指数对冲调整':'对冲调整','定制化指数组合调整':'组合迁移'}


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

"""指定日收盘估值及逐客户、指数、证券的对冲偏差。"""
import numpy as np
import pandas as pd
from .holdings import build_holdings,moving_average_pnl


def value_and_track(reports,components,index_quotes,stock_quotes,as_of):
    from .hedge import position_checks
    holdings = build_holdings(reports)
    principal_fields = ['FIFO剩余成本USD','剩余名义本金USD']
    clients = holdings['客户指数持仓'][['客户名称','指数名称','指数代码','指数份数',*principal_fields]].copy()
    actual = holdings['客户指数股票持仓'][['客户名称','指数代码','证券代码','证券数量']].copy()
    for frame,col in [(clients,'指数份数'),(actual,'证券数量')]: frame[col] = frame[col].astype(float)
    keys = ['客户名称','指数代码','证券代码']
    if components.duplicated(['指数代码','证券代码']).any(): raise ValueError('成分股重复')
    coeff = pd.to_numeric(components['每份指数股数'],errors='coerce')
    if not np.isfinite(coeff).all() or coeff.le(0).any(): raise ValueError('成分每份股数无效')
    active = set(clients.loc[clients['指数份数'].ne(0),'指数代码'])
    if active-set(components['指数代码']): raise ValueError('非零指数持仓缺少完整成分清单')
    expected = clients.merge(components,on='指数代码',how='inner')
    expected['理论证券数量'] = expected['指数份数']*expected['每份指数股数'].astype(float)
    detail = actual.merge(expected[keys+['理论证券数量']],on=keys,how='outer',validate='one_to_one')
    detail[['证券数量','理论证券数量']] = detail[['证券数量','理论证券数量']].fillna(0.)
    if index_quotes['指数代码'].duplicated().any() or stock_quotes['证券代码'].duplicated().any(): raise ValueError('估值价格重复')
    prices = stock_quotes.set_index('证券代码')['当前价格']
    detail['收盘价USD'] = pd.to_numeric(detail['证券代码'].map(prices),errors='coerce')
    needed = detail['证券数量'].ne(0)|detail['理论证券数量'].ne(0)
    if (needed & (~np.isfinite(detail['收盘价USD'])|detail['收盘价USD'].le(0))).any(): raise ValueError('实际或理论非零持仓缺少收盘价')
    detail['证券名称'] = detail['证券代码'].map(stock_quotes.set_index('证券代码')['证券名称']).fillna(detail['证券代码'])
    detail['股票市值USD'] = (detail['证券数量']*detail['收盘价USD']).where(detail['证券数量'].ne(0),0.)
    detail['证券误差数量'] = detail['证券数量']-detail['理论证券数量']
    detail['绝对偏差USD'] = (detail['证券误差数量'].abs()*detail['收盘价USD']).where(needed,0.)
    amounts = detail.groupby(['客户名称','指数代码'],sort=False,as_index=False)[['股票市值USD','绝对偏差USD']].sum()
    clients = clients.merge(amounts,on=['客户名称','指数代码'],how='left',validate='one_to_one')
    clients[['股票市值USD','绝对偏差USD']] = clients[['股票市值USD','绝对偏差USD']].fillna(0.)
    clients['收盘点位USD'] = pd.to_numeric(clients['指数代码'].map(index_quotes.set_index('指数代码')['参考点位']),errors='coerce')
    needed = clients['指数份数'].ne(0)
    marks=clients['收盘点位USD'].dropna()
    if (~np.isfinite(marks)|marks.le(0)).any(): raise ValueError('指数收盘点位必须为有效正数')
    missing_codes=set(clients.loc[needed&clients['收盘点位USD'].isna(),'指数代码'])
    clients['指数市值USD'] = (clients['指数份数']*clients['收盘点位USD']).where(needed,0.)
    total = clients.groupby(['指数名称','指数代码'],sort=False,as_index=False)[['指数份数','股票市值USD','指数市值USD','绝对偏差USD',*principal_fields]].sum()
    total.loc[total['指数代码'].isin(missing_codes),'指数市值USD']=np.nan
    total['收盘点位USD'] = total['指数代码'].map(index_quotes.set_index('指数代码')['参考点位'])
    for table in (clients,total):
        table.insert(0,'估值日',pd.Timestamp(str(as_of)))
        table['对冲误差（USD）'] = table['股票市值USD']-table['指数市值USD']
        denominator = table['指数市值USD'].abs().where(table['指数市值USD'].ne(0))
        table['对冲误差（bps）'] = table['对冲误差（USD）']/denominator*10000
        table['绝对对冲误差（USD）'] = table.pop('绝对偏差USD')
        table['绝对对冲误差（bps）'] = table['绝对对冲误差（USD）']/denominator*10000
    ip=moving_average_pnl(reports.index_trades,['客户名称','指数代码'],'交易份数',
                         index_quotes.dropna(subset=['参考点位']).set_index('指数代码')['参考点位'].to_dict(),allow_missing_marks=True)
    sp=moving_average_pnl(reports.stock_trades,keys,'交易数量',prices.to_dict())
    fields=['剩余成本USD','已实现盈亏USD','未实现盈亏USD','累计盈亏USD']
    detail=detail.merge(sp.rename(columns={f:'正股'+f for f in fields}),on=keys,how='left')
    stock_totals=sp.groupby(['客户名称','指数代码'],sort=False,as_index=False)[fields].sum()
    clients=clients.merge(ip.rename(columns={f:'指数'+f for f in fields}),on=['客户名称','指数代码'],how='left')
    clients=clients.merge(stock_totals.rename(columns={f:'正股'+f for f in fields}),on=['客户名称','指数代码'],how='left')
    pnl_fields=['指数'+f for f in fields]+['正股'+f for f in fields]
    for name in ('已实现盈亏USD','未实现盈亏USD','累计盈亏USD'):
        clients['业务'+name]=clients['正股'+name]-clients['指数'+name]
        pnl_fields.append('业务'+name)
    nonzero=set(map(tuple,detail.loc[detail['证券数量'].ne(0),['客户名称','指数代码']].values))
    clients['持仓状态']=clients.apply(lambda r:'已平仓' if r['指数份数']==0 and
        (r['客户名称'],r['指数代码']) not in nonzero else '持仓中',axis=1)
    totals=clients.groupby(['指数名称','指数代码'],sort=False,as_index=False)[pnl_fields].sum()
    mark_dependent=[f'{leg}{field}' for leg in ('指数','业务') for field in ('未实现盈亏USD','累计盈亏USD')]
    totals.loc[totals['指数代码'].isin(missing_codes),mark_dependent]=np.nan
    total=total.merge(totals,on=['指数名称','指数代码'],how='left')
    states=clients.groupby('指数代码')['持仓状态'].agg(lambda s:'已平仓' if s.eq('已平仓').all() else '持仓中')
    total['持仓状态']=total['指数代码'].map(states)
    first=['估值日','指数名称','指数代码','持仓状态','业务累计盈亏USD','业务已实现盈亏USD',
           '业务未实现盈亏USD','正股累计盈亏USD','指数累计盈亏USD']
    total=total[[c for c in first if c in total]+[c for c in total if c not in first]]
    clients=clients[[c for c in ['客户名称',*first] if c in clients]+
                    [c for c in clients if c not in ['客户名称',*first]]]
    checks=position_checks(holdings['客户指数持仓'],holdings['客户指数股票持仓'],components)
    detail=detail.merge(checks[keys+['理论取整股数','建议方向','建议调整股数']],on=keys,how='left',validate='one_to_one')
    result={'汇总指数跟踪':total,'客户指数跟踪':clients,'客户逐股偏差':detail,
            '对冲检查':holdings['对冲检查'],'对冲持仓检查':checks,
            '指数本金批次':holdings['指数本金批次'],'指数本金核销':holdings['指数本金核销'],
            '双回报核对':reports.checks,'来源文件':reports.sources}
    adjustments=getattr(reports,'adjustment_trades',None)
    if adjustments is not None and not adjustments.empty:
        from .hedge_adjustments import adjustment_pnl
        from .adjustments import theoretical_positions,plan_adjustments,retain_allocation_checks,current_checks
        from decimal import Decimal
        retain_allocation_checks(result)
        detail.rename(columns={'建议方向':'归属差异方向','建议调整股数':'归属差异股数'},inplace=True)
        for frame in (clients,total):frame['归属口径']='客户/指数原账，未分配独立调整；不据此生成交易'
        target,raw_target=theoretical_positions(holdings['客户指数持仓'],components)
        current=holdings['汇总股票持仓'].set_index('证券代码')['证券数量'].to_dict()
        summary,_=plan_adjustments(target,current,{},require_market=False)
        result['建议调整汇总']=summary
        current_checks(result,summary,raw_target)
        overlay=adjustment_pnl(adjustments,prices.to_dict())
        base=None if missing_codes else sum((Decimal(str(v)) for v in clients['业务累计盈亏USD']),Decimal(0))
        extra=overlay['累计盈亏USD'].sum()
        overview=pd.DataFrame([{'估值日':pd.Timestamp(str(as_of)),
            '客户已归属业务累计盈亏USD':base,'未分配调整累计盈亏USD':extra,
            '调整后业务累计盈亏USD':base+extra if base is not None else None,
            '归属口径':'独立调整未分配客户/指数；子账盈亏单列，不重写客户指数结算价'}])
        adjusted=holdings['汇总股票持仓'][['证券代码','证券数量']].copy()
        theory=expected.groupby('证券代码',as_index=False)['理论证券数量'].sum()
        adjusted=adjusted.merge(theory,on='证券代码',how='outer',validate='one_to_one')
        adjusted[['证券数量','理论证券数量']]=adjusted[['证券数量','理论证券数量']].fillna(0)
        adjusted['数量偏差']=adjusted['证券数量'].astype(float)-adjusted['理论证券数量']
        adjusted['收盘价USD']=adjusted['证券代码'].map(prices)
        adjusted['调整后股票市值USD']=[Decimal(str(q))*Decimal(str(prices[t])) if q else Decimal(0)
                                     for t,q in zip(adjusted['证券代码'],adjusted['证券数量'])]
        adjusted=adjusted.merge(summary[['证券代码','理论取整股数','建议方向','建议调整股数']],on='证券代码',how='left',validate='one_to_one')
        result={'业务损益总览':overview,**result,'未分配调整损益':overlay,
                '调整后逐股持仓':adjusted,'独立调整成交':adjustments.copy()}
    return result

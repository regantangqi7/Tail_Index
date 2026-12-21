"""指定日收盘估值及逐客户、指数、证券的对冲偏差。"""
from decimal import Decimal

import numpy as np
import pandas as pd
from .holdings import build_holdings,moving_average_pnl,report_currency_maps,native_amounts,chronological


def _value_and_track_native(reports,components,index_quotes,stock_quotes,as_of):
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
    detail=detail.merge(sp.rename(columns={f:'正股'+f for f in fields}),on=keys,how='left',indicator='_stock_history')
    # A component never traded has zero realized and unrealized P&L, distinct from unavailable marks.
    detail.loc[detail['_stock_history'].eq('left_only'),['正股'+f for f in fields]]=0
    detail=detail.drop(columns=['_stock_history'])
    stock_totals=sp.groupby(['客户名称','指数代码'],sort=False,as_index=False)[fields].sum(min_count=1)
    clients=clients.merge(ip.rename(columns={f:'指数'+f for f in fields}),on=['客户名称','指数代码'],how='left')
    clients=clients.merge(stock_totals.rename(columns={f:'正股'+f for f in fields}),on=['客户名称','指数代码'],how='left',
                          indicator='_stock_history')
    clients.loc[clients['_stock_history'].eq('left_only'),['正股'+f for f in fields]]=0
    clients=clients.drop(columns=['_stock_history'])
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
        adjusted=holdings['汇总股票持仓'][['证券代码','证券数量']].copy()
        theory=expected.groupby('证券代码',as_index=False)['理论证券数量'].sum()
        adjusted=adjusted.merge(theory,on='证券代码',how='outer',validate='one_to_one')
        adjusted[['证券数量','理论证券数量']]=adjusted[['证券数量','理论证券数量']].fillna(0)
        adjusted['数量偏差']=adjusted['证券数量'].astype(float)-adjusted['理论证券数量']
        adjusted['收盘价USD']=adjusted['证券代码'].map(prices)
        adjusted['调整后股票市值USD']=[Decimal(str(q))*Decimal(str(prices[t])) if q else Decimal(0)
                                     for t,q in zip(adjusted['证券代码'],adjusted['证券数量'])]
        adjusted=adjusted.merge(summary[['证券代码','理论取整股数','建议方向','建议调整股数']],on='证券代码',how='left',validate='one_to_one')
        result.update({'未分配调整损益':overlay,
                       '调整后逐股持仓':adjusted,'独立调整成交':adjustments.copy()})
    return result

def _strict_sum(values):
    """An unavailable mark must stay unavailable at every rollup, rather than becoming zero."""
    from decimal import Decimal
    entries=list(values)
    if any(pd.isna(v) for v in entries): return None
    return sum((Decimal(str(v)) for v in entries),Decimal(0))


def _actual_stock_pnl(stocks, adjustments, prices):
    """One moving-average stock book for the business, within a single native currency."""
    from .hedge_adjustments import validate_migrations

    frames = [stocks]
    migration_cash = {}
    if adjustments is not None and not adjustments.empty:
        corrections = adjustments.loc[adjustments['调整类型'].eq('对冲调整')]
        frames.append(corrections)
        migrations = adjustments.loc[adjustments['调整类型'].eq('组合迁移')]
        if not migrations.empty:
            if '日期' in migrations:
                validate_migrations(migrations)
            for symbol, group in migrations.groupby('证券代码'):
                side = group['买卖方向'].map({'买入': -1, '卖出': 1})
                if (group['交易数量'] * side).sum() != 0:
                    raise ValueError(f'{symbol}组合迁移股数未配平，无法归集整仓损益')
                migration_cash[symbol] = (group['交易金额'] * side).sum()

    ledger = chronological(pd.concat(frames,ignore_index=True)).reset_index(drop=True)
    if '末次成交时间_市场' in ledger and '日期' in ledger:
        # The source rows are order aggregates. Use completion time only when every
        # order in the symbol/day is timestamped. Otherwise preserve the report order.
        stamp = pd.to_datetime(ledger['末次成交时间_市场'],utc=True,errors='coerce',format='mixed')
        fully_timed = stamp.notna().groupby([ledger['证券代码'],ledger['日期']]).transform('all')
        ledger = ledger.assign(_completed=stamp.where(fully_timed)).sort_values(
            ['日期','证券代码','_completed'],kind='stable')
    columns = ['证券代码','交易数量','交易金额','买卖方向']
    combined = moving_average_pnl(ledger[columns],['证券代码'],'交易数量',prices).set_index('证券代码')
    # Paired transfers carry the existing business-level inventory basis forward.
    # Only their cash spread is realized by the business.
    for symbol, cash in migration_cash.items():
        if symbol not in combined.index:
            combined.loc[symbol] = Decimal(0)
        for field in ('已实现盈亏USD','累计盈亏USD'):
            combined.at[symbol,field] += Decimal(str(cash))
    return combined.reset_index()


def _add_stock_accounting(tables, stocks, adjustments, stock_quotes):
    prices = stock_quotes.set_index('证券代码')['当前价格'].to_dict()
    tables['实际正股损益'] = _actual_stock_pnl(stocks, adjustments, prices)
    overlay = tables.get('未分配调整损益')
    if overlay is None or overlay.empty:
        return
    overlay['调整净现金流USD'] = overlay['卖出成交金额USD'] - overlay['买入成交金额USD']
    overlay['调整收盘市值USD'] = [
        Decimal(str(qty))*Decimal(str(prices[symbol])) if qty else Decimal(0)
        for symbol, qty in zip(overlay['证券代码'], overlay['净股数'])
    ]
    overlay['纠错成本核对'] = overlay['调整类型'].map({
        '对冲调整':'按确认的错单、纠正成交及配对股数核对，见纠错成交核对（如有）',
        '组合迁移':'配平迁移以实际买卖净现金流核对',
    })
    first = ['调整类型','证券代码','净股数','调整净现金流USD','调整收盘市值USD','累计盈亏USD','纠错成本核对']
    tables['未分配调整损益'] = overlay[first+[c for c in overlay if c not in first]]


def _pnl_breakdown(native_tables):
    from decimal import Decimal
    clients=native_tables.get('客户指数跟踪',pd.DataFrame())
    overlay=native_tables.get('未分配调整损益',pd.DataFrame())
    fields=['已实现盈亏USD','未实现盈亏USD','累计盈亏USD']
    def leg(frame,prefix=''):
        if frame.empty: return dict.fromkeys(fields,Decimal(0))
        return {f:_strict_sum(frame[prefix+f]) for f in fields}
    stock=leg(clients,'正股')
    index={f:(-v if v is not None else None) for f,v in leg(clients,'指数').items()}
    def add(*parts):
        return {f:_strict_sum(p[f] for p in parts) for f in fields}
    assigned=add(stock,index)
    adjustments=leg(overlay.loc[overlay['调整类型'].eq('对冲调整')] if not overlay.empty else overlay)
    migration=leg(overlay.loc[overlay['调整类型'].eq('组合迁移')] if not overlay.empty else overlay)
    if not overlay.empty and not overlay['调整类型'].isin(['对冲调整','组合迁移']).all():
        raise ValueError('独立调整包含未知类型，无法完整解释业务损益')
    extra=add(adjustments,migration)
    actual=leg(native_tables['实际正股损益'])
    bridge=add(stock,extra)
    if abs(actual['累计盈亏USD']-bridge['累计盈亏USD']) > Decimal('0.005'):
        raise ValueError('整仓正股累计损益与归属贡献之和不一致，请核对成交和调整归属')
    return pd.DataFrame([
        {'项目':'业务合计','口径':'业务合计','说明':'实际正股合计加公司指数损益',**add(actual,index)},
        {'项目':'实际正股合计','口径':'合计分项','说明':'按证券合并移动均价。委托按末次成交排序，同日时间不全时按回报行序。交错成交的实现拆分为估算',**actual},
        {'项目':'客户指数（公司反向）','口径':'合计分项','说明':'按客户指数持仓结算，损益取公司方向',**index},
        {'项目':'正股对冲','口径':'归属明细','说明':'客户及指数名下的正股成交贡献',**stock},
        {'项目':'独立对冲调整','口径':'归属明细','说明':'调整成交净现金流加剩余股数收盘市值。纠错成本须逐笔配对',**adjustments},
        {'项目':'组合迁移','口径':'归属明细','说明':'配平迁移的买卖净价差',**migration},
        {'项目':'已归属业务小计','口径':'归属小计','说明':'已归属正股和客户指数反向损益',**assigned},
        {'项目':'未分配调整小计','口径':'归属小计','说明':'独立对冲调整和组合迁移的贡献',**extra},
    ])


def security_pnl_breakdown(tables):
    """按证券归并不同客户/指数正股损益及独立调整；严格传播缺失值。"""
    from decimal import Decimal
    detail=tables.get('客户逐股偏差',pd.DataFrame())
    overlay=tables.get('未分配调整损益',pd.DataFrame())
    fields=('已实现盈亏USD','未实现盈亏USD','累计盈亏USD')
    actual=tables.get('实际正股损益',pd.DataFrame())
    actual=actual.set_index('证券代码') if not actual.empty else actual
    symbols=set(detail.get('证券代码',[]))|set(overlay.get('证券代码',[]))
    rows=[]
    for symbol in sorted(symbols):
        d=detail.loc[detail['证券代码'].eq(symbol)] if not detail.empty else detail
        a=overlay.loc[overlay['证券代码'].eq(symbol)] if not overlay.empty else overlay
        currencies=set(d.get('币种',pd.Series(dtype=str)).dropna())|set(a.get('币种',pd.Series(dtype=str)).dropna())
        if len(currencies)>1: raise ValueError(f'{symbol}逐股损益币种冲突')
        row={'证券代码':symbol,'币种':next(iter(currencies),'USD')}
        legs={'已归属股票':(d,'正股'),
              '独立对冲调整':(a[a['调整类型'].eq('对冲调整')] if not a.empty else a,''),
              '组合迁移':(a[a['调整类型'].eq('组合迁移')] if not a.empty else a,'')}
        for f in fields:
            for name,(frame,prefix) in legs.items():
                row[name+f]=_strict_sum(frame[prefix+f]) if not frame.empty else Decimal(0)
            row['股票合计'+f]=(actual.at[symbol,f] if symbol in actual.index else
                            _strict_sum(row[name+f] for name in legs))
        rows.append(row)
    if not rows: return pd.DataFrame(columns=['证券代码','币种','股票合计累计盈亏USD'])
    return pd.DataFrame(rows).sort_values('股票合计累计盈亏USD',na_position='last').reset_index(drop=True)


def _with_pnl_overview(result,native_breakdowns,as_of):
    """USD first page and separate native currency contributions; no duplicate adjustment P&L."""
    native=pd.concat(native_breakdowns,ignore_index=True)
    native.insert(0,'估值日',pd.Timestamp(str(as_of)))
    fields=['已实现盈亏USD','未实现盈亏USD','累计盈亏USD']
    rows=[]
    for item,part in native.groupby('项目',sort=False):
        rows.append({'项目':item,'口径':part.iloc[0]['口径'],'说明':part.iloc[0]['说明'],
                     **{field:_strict_sum(part[field]) for field in fields}})
    summary=pd.DataFrame(rows)
    summary.insert(0,'估值日',pd.Timestamp(str(as_of)))
    summary['汇总币种']='USD'
    summary['完整性']=summary[fields].isna().any(axis=1).map({True:'缺少估值，不作零处理',False:'完整'})
    summary=summary[['估值日','口径','项目',*fields,'汇总币种','完整性','说明']]
    native['完整性']=native[fields].isna().any(axis=1).map({True:'缺少估值，不作零处理',False:'完整'})
    native=native[['估值日','币种','口径','项目',*[f.replace('USD','_原币') for f in fields],
                   '换算汇率_USD每原币',*fields,'完整性','说明']]
    indexed=summary.set_index('项目')
    overview={'估值日':pd.Timestamp(str(as_of)),
              '客户已归属业务累计盈亏USD':indexed.loc['已归属业务小计','累计盈亏USD'],
              '未分配调整累计盈亏USD':indexed.loc['未分配调整小计','累计盈亏USD'],
              '调整后业务累计盈亏USD':indexed.loc['业务合计','累计盈亏USD'],
              '归属口径':'独立调整未分配客户/指数；公司指数损益按客户指数反向；原币汇总按估值日汇率折USD，不包含独立汇兑损益'}
    for item,prefix in [('正股对冲','正股对冲'),('客户指数（公司反向）','公司指数'),
                        ('业务合计','业务')]:
        for f in fields: overview[prefix+f]=indexed.loc[item,f]
    return {'损益汇总':summary,'各币种损益':native,'逐股损益贡献':security_pnl_breakdown(result),
            '业务损益总览':pd.DataFrame([overview]),
            **{k:v for k,v in result.items() if k not in {'业务损益总览','实际正股损益'}}}


def _validate_native_quotes(frame,key,expected):
    if frame[key].duplicated().any():
        raise ValueError(f'{key}估值价格重复')
    actual=frame.loc[frame[key].isin(expected)]
    if '币种' not in actual:
        if any(expected[k]!='USD' for k in actual[key]):
            raise ValueError(f'{key}港元行情缺少币种，不能按美元估值')
        return
    for _,r in actual.iterrows():
        if pd.isna(r['币种']) or str(r['币种']).strip().upper()!=expected[r[key]]:
            raise ValueError(f'{r[key]}行情币种{r["币种"]}与持仓币种{expected[r[key]]}不一致')


def _adjustment_only_native(adjustments,stock_quotes):
    """A currency may have historical independent cash flows even if no index trades exist."""
    from .hedge_adjustments import adjustment_pnl
    prices=stock_quotes.set_index('证券代码')['当前价格'].to_dict()
    return {'未分配调整损益':adjustment_pnl(adjustments,prices)}


def value_and_track(reports,components,index_quotes,stock_quotes,as_of,*,fx_to_usd=None,allow_missing_fx=False):
    """Calculate each currency natively, then translate valuation-day values to USD.

    Only homogeneous native-currency index baskets are supported. Raw fills, FIFO,
    and moving-average accounting remain in the actual report currency.
    """
    from dataclasses import replace
    from decimal import Decimal
    index_ccy,stock_ccy=report_currency_maps(reports)
    adjustments=getattr(reports,'adjustment_trades',None)
    # A theoretical component can be missing from actual trades; it still has the index's currency.
    for _,r in components.iterrows():
        ccy=index_ccy.get(r['指数代码'])
        if ccy is None: continue
        stated=r.get('报价币种',ccy)
        if pd.notna(stated) and stated!=ccy:
            raise ValueError(f'{r["指数代码"]}/{r["证券代码"]}清单与成交币种不一致')
        previous=stock_ccy.setdefault(r['证券代码'],ccy)
        if previous!=ccy: raise ValueError(f'{r["证券代码"]}理论成分与持仓币种不一致')
    _validate_native_quotes(index_quotes,'指数代码',index_ccy)
    _validate_native_quotes(stock_quotes,'证券代码',stock_ccy)
    all_ccy=set(index_ccy.values())|set(stock_ccy.values())
    if all_ccy<={'USD'}:
        result=_value_and_track_native(reports,components,index_quotes,stock_quotes,as_of)
        _add_stock_accounting(result,reports.stock_trades,adjustments,stock_quotes)
        native=native_amounts(_pnl_breakdown(result),'USD',fx_to_usd=Decimal(1),explicit=True)
        return _with_pnl_overview(result,[native],as_of)
    rates={'USD':Decimal(1)}
    for ccy in sorted(all_ccy-{'USD'}):
        if allow_missing_fx and ccy not in (fx_to_usd or {}):
            rates[ccy]=None
            continue
        try:
            rate=Decimal(str((fx_to_usd or {}).get(ccy)))
            if not rate.is_finite() or rate<=0: raise ValueError()
        except (ArithmeticError,ValueError):
            raise ValueError(f'缺少有效的估值日{ccy}兑USD汇率；不能将原币损益视为美元') from None
        rates[ccy]=rate
    collected={}
    breakdown=[]
    for ccy in sorted(all_ccy,key=lambda c: c!='USD'):
        codes=[k for k,v in index_ccy.items() if v==ccy]
        symbols=[k for k,v in stock_ccy.items() if v==ccy]
        def strip(frame,key,selected):
            if frame is None: return None
            return frame.loc[frame[key].isin(selected)].drop(columns=['币种'],errors='ignore').copy()
        native_adj=strip(adjustments,'证券代码',symbols) if adjustments is not None else None
        native_index=strip(reports.index_trades,'指数代码',codes)
        native_stock=strip(reports.stock_trades,'指数代码',codes)
        native_sq=stock_quotes.loc[stock_quotes['证券代码'].isin(symbols)].copy()
        if native_index.empty:
            if native_adj is None or native_adj.empty: continue
            tables=_adjustment_only_native(native_adj,native_sq)
        else:
            native_report=replace(reports,index_trades=native_index,stock_trades=native_stock,
                                  adjustment_trades=native_adj)
            tables=_value_and_track_native(native_report,components.loc[components['指数代码'].isin(codes)],
                                           index_quotes.loc[index_quotes['指数代码'].isin(codes)],
                                           native_sq,as_of)
        _add_stock_accounting(tables,native_stock,native_adj,native_sq)
        native=native_amounts(_pnl_breakdown(tables),ccy,fx_to_usd=rates[ccy],explicit=True)
        native['换算汇率_USD每原币']=rates[ccy]
        breakdown.append(native)
        for name,table in tables.items():
            if name in {'双回报核对','来源文件','业务损益总览','独立调整成交'}: continue
            converted=native_amounts(table,ccy,fx_to_usd=rates[ccy],explicit=True)
            if adjustments is not None and not adjustments.empty:
                if name in ('客户逐股偏差','客户归属核查'):
                    converted=converted.rename(columns={'建议方向':'归属差异方向','建议调整股数':'归属差异股数'})
                if name in ('客户指数跟踪','汇总指数跟踪'):
                    converted['归属口径']='客户/指数原账，未分配独立调整；不据此生成交易'
            collected.setdefault(name,[]).append(converted)
    result={k:pd.concat(parts,ignore_index=True) for k,parts in collected.items()}
    result['双回报核对']=reports.checks
    result['来源文件']=reports.sources
    if adjustments is not None and not adjustments.empty:
        # Use aggregate actual securities, including independent adjustments, as current hedge check.
        from .hedge import position_checks
        from .adjustments import theoretical_positions,plan_adjustments,retain_allocation_checks,current_checks
        h=build_holdings(reports)
        result['对冲持仓检查']=position_checks(h['客户指数持仓'],h['客户指数股票持仓'],components)
        retain_allocation_checks(result)
        target,raw_target=theoretical_positions(h['客户指数持仓'],components)
        current=h['汇总股票持仓'].set_index('证券代码')['证券数量'].to_dict()
        summary,_=plan_adjustments(target,current,{},require_market=False)
        summary['币种']=summary['证券代码'].map(stock_ccy)
        result['建议调整汇总']=summary
        current_checks(result,summary,raw_target)
        combined=h['汇总股票持仓'][['证券代码','证券数量','币种']].copy()
        theory=pd.DataFrame({'证券代码':list(raw_target),'理论证券数量':list(raw_target.values())})
        combined=combined.merge(theory,on='证券代码',how='outer',validate='one_to_one')
        combined[['证券数量','理论证券数量']]=combined[['证券数量','理论证券数量']].fillna(0)
        combined['币种']=combined['证券代码'].map(stock_ccy)
        combined['数量偏差']=combined['证券数量'].astype(float)-combined['理论证券数量'].astype(float)
        combined['收盘价_原币']=combined['证券代码'].map(stock_quotes.set_index('证券代码')['当前价格'])
        combined['换算汇率_USD每原币']=combined['币种'].map(rates)
        combined['收盘价USD']=[Decimal(str(p))*r if pd.notna(p) and pd.notna(r) else None
                               for p,r in zip(combined['收盘价_原币'],combined['换算汇率_USD每原币'])]
        combined['调整后股票市值_原币']=[Decimal(str(q))*Decimal(str(p)) if q else Decimal(0)
                                          for q,p in zip(combined['证券数量'],combined['收盘价_原币'])]
        combined['调整后股票市值USD']=[v*r if pd.notna(r) else None
                                      for v,r in zip(combined['调整后股票市值_原币'],combined['换算汇率_USD每原币'])]
        result['调整后逐股持仓']=combined.merge(summary[['证券代码','理论取整股数','建议方向','建议调整股数']],
                                             on='证券代码',how='left',validate='one_to_one')
        result['独立调整成交']=adjustments.copy()
    return _with_pnl_overview(result,breakdown,as_of)

"""纯交易库存。成交金额为买入减卖出净流出，不作为剩余持仓成本。"""
from decimal import Decimal
from collections import deque
import pandas as pd


def currencies(frame, *, allowed_currencies=('USD','HKD')):
    """Historical reports without a currency column are USD; never guess a non-USD currency."""
    if frame is None:
        return pd.Series(dtype='object')
    values = (frame['币种'].fillna('USD').astype(str).str.strip().str.upper()
              if '币种' in frame else pd.Series('USD',index=frame.index,dtype='object'))
    invalid = set(values)-set(allowed_currencies)
    if invalid: raise ValueError(f'库存/估值不支持的交易币种：{sorted(invalid)}')
    return values


def currency_map(frame, key, *, allowed_currencies=('USD','HKD')):
    """One instrument must retain the same native currency over the full history."""
    if frame is None or frame.empty: return {}
    data=pd.DataFrame({'标识':frame[key],'币种':currencies(frame,allowed_currencies=allowed_currencies)})
    grouped=data.groupby('标识',sort=False)['币种'].agg(lambda s: tuple(dict.fromkeys(s)))
    inconsistent=grouped.loc[grouped.map(len).ne(1)]
    if not inconsistent.empty:
        raise ValueError(f'同一{key}交易币种不一致：{inconsistent.to_dict()}，不能混合原币成本')
    return {k:v[0] for k,v in grouped.items()}


def report_currency_maps(reports):
    indices=currency_map(reports.index_trades,'指数代码')
    stocks=reports.stock_trades
    if not stocks.empty:
        own=currencies(stocks)
        expected=stocks['指数代码'].map(indices)
        if expected.isna().any() or own.ne(expected).any():
            raise ValueError('指数与成分股票成交币种不一致；当前支持各指数同一原币（USD或HKD），不可混合原币匹配')
    adjustments=getattr(reports,'adjustment_trades',None)
    merged=pd.concat([stocks,adjustments],ignore_index=True) if adjustments is not None and not adjustments.empty else stocks
    return indices,currency_map(merged,'证券代码')


def native_money_column(column):
    """Existing USD labels are translated only on the output side of native calculations."""
    if column.endswith('USD'): return column[:-3].rstrip('_')+'_原币'
    if column.endswith('（USD）'): return column[:-5]+'（原币）'
    return None


def native_amounts(frame,currency,*,fx_to_usd=None,explicit=False):
    """Keep native cash values and add USD only at an explicitly supplied valuation-day FX."""
    if not explicit and currency=='USD': return frame
    data=frame.copy()
    data['币种']=currency
    if fx_to_usd is not None or currency=='USD':
        rate=Decimal(1) if currency=='USD' else Decimal(str(fx_to_usd))
        if not rate.is_finite() or rate<=0:
            raise ValueError(f'{currency}兑USD汇率必须为有效正数')
    else:
        rate=None
    for column in list(frame):
        original=native_money_column(column)
        if original is None: continue
        data[original]=frame[column]
        if rate is None:
            data[column]=None
        elif rate!=1:
            data[column]=frame[column].map(lambda x: None if pd.isna(x) else Decimal(str(x))*rate)
    if fx_to_usd is not None:
        data['换算汇率_USD每原币']=rate
    return data


def chronological(frame):
    """交易日内先日间、再隔夜；两个回报的源行号不可跨文件直接排序。"""
    order=[c for c in ('日期',) if c in frame]
    data=frame
    if '成交时段' in frame:
        data=frame.copy()
        session=data['成交时段'].map({'日间':0,'隔夜':1})
        if (session.isna() & data['成交时段'].notna()).any():
            raise ValueError('成交时段未识别，无法可靠排序原币成本')
        data['__时段顺序']=session.fillna(1)
        order.append('__时段顺序')
    if '源行' in data: order.append('源行')
    if order:
        data=data.sort_values(order,kind='stable')
    return data.drop(columns=['__时段顺序'],errors='ignore')


def fifo_index_principal(frame, *, allowed_currencies=('USD','HKD')):
    """FIFO using original currency, retaining legacy USD fields only when meaningful."""
    by_code=currency_map(frame,'指数代码',allowed_currencies=allowed_currencies)
    if set(by_code.values())<={'USD'}: return _fifo_index_principal_native(frame)
    chunks=[]
    for currency in dict.fromkeys(by_code.values()):
        group=frame.loc[frame['指数代码'].map(by_code).eq(currency)]
        chunks.append(tuple(native_amounts(t,currency,explicit=True)
                            for t in _fifo_index_principal_native(group)))
    return tuple(pd.concat(p,ignore_index=True) for p in zip(*chunks))


def _fifo_index_principal_native(frame):
    """逐客户、完整指数代码按先入先出核销；本金取隔夜原金额，不取卖出回款。"""
    keys = ['客户名称','指数代码']
    fields = keys+['指数份数','FIFO剩余成本USD','剩余名义本金USD']
    lot_fields = keys+['开仓流水编号','开仓日期','开仓方向','初始份数','初始名义本金USD',
                       '剩余份数','剩余名义本金USD']
    close_fields = keys+['开仓流水编号','平仓流水编号','平仓日期','核销份数','核销原始本金USD']
    if frame.empty:
        return pd.DataFrame(columns=fields),pd.DataFrame(columns=lot_fields),pd.DataFrame(columns=close_fields)
    data=chronological(frame)
    summaries,lots,closed = [],[],[]
    for key,group in data.groupby(keys,sort=False):
        labels = dict(zip(keys,key))
        queue = deque()
        position = Decimal(0)
        for index,row in group.iterrows():
            qty,amount = Decimal(str(row['交易份数'])),Decimal(str(row['交易金额']))
            side = row['买卖方向']
            if side not in {'买入','卖出'} or not qty.is_finite() or not amount.is_finite() or qty<=0 or amount<=0:
                raise ValueError(f'{key}指数成交数量、金额或方向无效')
            sign = 1 if side=='买入' else -1
            identifier = row.get('指数流水编号',f'行{index}')
            original = str(row.get('原交易方向',''))
            if '平仓' in original and (position*sign>=0 or qty>abs(position)):
                raise ValueError(f'{key}/{identifier}平仓库存不足：当前{position}份，{original}{qty}份，请核对完整历史回报')
            if '开仓' in original and position*sign<0:
                raise ValueError(f'{key}/{identifier}开仓方向与现有持仓相反，请核对开平标志或分开提供多空账户')
            remaining = qty
            while queue and queue[0]['开仓方向']!=side and remaining:
                lot = queue[0]
                count = min(remaining,lot['剩余份数'])
                # 整批核销直接取剩余原金额，避免反复分摊后的小数残余。
                released = (lot['剩余名义本金USD'] if count==lot['剩余份数'] else
                            lot['剩余名义本金USD']*count/lot['剩余份数'])
                lot['剩余份数']-=count
                lot['剩余名义本金USD']-=released
                remaining-=count
                closed.append({**labels,'开仓流水编号':lot['开仓流水编号'],'平仓流水编号':identifier,
                               '平仓日期':row.get('日期'),'核销份数':count,'核销原始本金USD':released})
                if not lot['剩余份数']: queue.popleft()
            if remaining:
                principal = amount if remaining==qty else amount*remaining/qty
                lot = {**labels,'开仓流水编号':identifier,'开仓日期':row.get('日期'),'开仓方向':side,
                       '初始份数':remaining,'初始名义本金USD':principal,
                       '剩余份数':remaining,'剩余名义本金USD':principal}
                queue.append(lot)
                lots.append(lot)
            position+=sign*qty
        principal = sum((lot['剩余名义本金USD'] for lot in queue),Decimal(0))
        summaries.append({**labels,'指数份数':position,'FIFO剩余成本USD':principal*(1 if position>=0 else -1),
                          '剩余名义本金USD':principal})
    return (pd.DataFrame(summaries,columns=fields),pd.DataFrame(lots,columns=lot_fields),
            pd.DataFrame(closed,columns=close_fields))


def moving_average_pnl(frame,keys,quantity,prices,*,allow_missing_marks=False):
    """Native-price P&L. Different currencies for the same security/index are invalid."""
    by_code=currency_map(frame,keys[-1])
    if set(by_code.values())<={'USD'}:
        return _moving_average_pnl_native(frame,keys,quantity,prices,allow_missing_marks=allow_missing_marks)
    return pd.concat([native_amounts(_moving_average_pnl_native(
        frame.loc[frame[keys[-1]].map(by_code).eq(currency)],keys,quantity,prices,
        allow_missing_marks=allow_missing_marks),currency,explicit=True)
        for currency in dict.fromkeys(by_code.values())],ignore_index=True)


def _moving_average_pnl_native(frame,keys,quantity,prices,*,allow_missing_marks=False):
    """原回报金额计成本，按日期及原文件行序移动加权；支持跨零反向持仓。"""
    output=[]
    data=chronological(frame)
    for key,group in data.groupby(keys,sort=False):
        if not isinstance(key,tuple): key=(key,)
        qty=cost=realized=cash=Decimal(0)
        for _,row in group.iterrows():
            count=Decimal(str(row[quantity]));amount=Decimal(str(row['交易金额']))
            if count==0:
                if amount: raise ValueError('零成交数量不能带有成交金额')
                continue
            sign=1 if row['买卖方向']=='买入' else -1
            delta=sign*count;price=amount/count;cash-=sign*amount
            if not qty or qty*delta>0:
                qty+=delta;cost+=sign*amount
            else:
                old_sign=1 if qty>0 else -1
                closing=min(abs(qty),count);average=cost/qty
                realized+=closing*(price-average)*old_sign
                remaining=count-closing
                cost-=closing*average*old_sign;qty+=delta
                if remaining: cost=qty*price
                if not qty: cost=Decimal(0);realized=cash
        if qty and allow_missing_marks and key[-1] not in prices:
            total=unrealized=None
        else:
            mark=Decimal(str(prices[key[-1]])) if qty else Decimal(0)
            total=cash+qty*mark
            unrealized=total-realized
        output.append({**dict(zip(keys,key)),'剩余成本USD':cost,'已实现盈亏USD':realized,
                       '未实现盈亏USD':unrealized,'累计盈亏USD':total})
    return pd.DataFrame(output,columns=[*keys,'剩余成本USD','已实现盈亏USD','未实现盈亏USD','累计盈亏USD'])


def build_holdings(reports):
    index_currencies,stock_currencies=report_currency_maps(reports)
    explicit=set(index_currencies.values())|set(stock_currencies.values())!={'USD'}
    names = reports.index_trades.drop_duplicates('指数代码',keep='last').set_index('指数代码')['指数名称']

    def aggregate_native(frame, keys, quantity):
        data = frame.copy()
        sign = data['买卖方向'].map({'买入':1,'卖出':-1})
        data['净数量'] = data[quantity]*sign
        data['净成交流出USD'] = data['交易金额']*sign
        data['买入数量'] = data[quantity].where(sign.eq(1),Decimal(0))
        data['卖出数量'] = data[quantity].where(sign.eq(-1),Decimal(0))
        data['买入金额USD'] = data['交易金额'].where(sign.eq(1),Decimal(0))
        data['卖出金额USD'] = data['交易金额'].where(sign.eq(-1),Decimal(0))
        fields = ['净数量','净成交流出USD','买入数量','卖出数量','买入金额USD','卖出金额USD']
        out = data.groupby(keys,sort=False,as_index=False)[fields].sum()
        for side in ('买入','卖出'):
            out[side+'加权均价'] = [a/q if q else None for a,q in zip(out[side+'金额USD'],out[side+'数量'])]
        if '指数代码' in out: out.insert(out.columns.get_loc('指数代码'), '指数名称',out['指数代码'].map(names))
        return out.rename(columns={'净数量':'指数份数' if quantity=='交易份数' else '证券数量'})

    def aggregate(frame, keys, quantity):
        if not explicit: return aggregate_native(frame,keys,quantity)
        parts=[]
        for currency in dict.fromkeys(currencies(frame)):
            group=frame.loc[currencies(frame).eq(currency)]
            data=native_amounts(aggregate_native(group,keys,quantity),currency,explicit=True)
            for col in ('买入加权均价','卖出加权均价'):
                data[col+'_原币']=data[col]
            parts.append(data)
        if not parts: return native_amounts(aggregate_native(frame,keys,quantity),'USD',explicit=True)
        return pd.concat(parts,ignore_index=True)

    adjustments=getattr(reports,'adjustment_trades',None)
    all_stocks=(pd.concat([reports.stock_trades,adjustments],ignore_index=True)
                if adjustments is not None and not adjustments.empty else reports.stock_trades)
    tables = {'汇总指数持仓':aggregate(reports.index_trades,['指数代码'],'交易份数'),
            '汇总股票持仓':aggregate(all_stocks,['证券代码'],'交易数量'),
            '客户指数持仓':aggregate(reports.index_trades,['客户名称','指数代码'],'交易份数'),
            '客户指数股票持仓':aggregate(reports.stock_trades,['客户名称','指数代码','证券代码'],'交易数量'),
            '指数成交':reports.index_trades.copy(),'股票成交':reports.stock_trades.copy(),
            '双回报核对':reports.checks.copy(),'来源文件':reports.sources.copy()}
    principal,lots,closed = fifo_index_principal(reports.index_trades)
    fields = ['FIFO剩余成本USD','剩余名义本金USD']
    if explicit:
        if '币种' not in principal: principal=native_amounts(principal,'USD',explicit=True)
        if '币种' not in lots: lots=native_amounts(lots,'USD',explicit=True)
        if '币种' not in closed: closed=native_amounts(closed,'USD',explicit=True)
        fields += ['FIFO剩余成本_原币','剩余名义本金_原币']
    for name,keys in [('客户指数持仓',['客户名称','指数代码']),('汇总指数持仓',['指数代码'])]:
        amounts = principal.groupby(keys,as_index=False,sort=False)[fields].sum(min_count=1)
        tables[name] = tables[name].merge(amounts,on=keys,how='left',validate='one_to_one')
    tables['指数本金批次'] = lots
    tables['指数本金核销'] = closed
    from .hedge import execution_warnings,position_checks
    tables['对冲检查'] = execution_warnings(reports.stock_trades)
    tables['对冲持仓检查'] = position_checks(tables['客户指数持仓'],tables['客户指数股票持仓'])
    if adjustments is not None and not adjustments.empty:
        tables['独立调整成交']=adjustments.copy()
    if reports.raw_checks is not None and not reports.raw_checks.empty:
        tables['原始明细核对']=reports.raw_checks.copy()
    return tables


def inventory_overview(tables, cutoff):
    """客户、指数粒度的未平仓库存，剩余名义本金沿用 FIFO 原币金额。"""
    positions = tables['客户指数持仓']
    current = positions.loc[positions['指数份数'].ne(0)].copy()
    current['库存截止日'] = cutoff
    current['方向'] = current['指数份数'].map(lambda qty: '多头' if qty > 0 else '空头')
    current['币种'] = currencies(current)
    principal = '剩余名义本金_原币' if '剩余名义本金_原币' in current else '剩余名义本金USD'
    current['FIFO剩余名义本金_原币'] = current[principal]
    basis = tables.get('理论清单依据')
    dates = {}
    if basis is not None and '理论清单日期' in basis:
        dates = basis.dropna(subset=['理论清单日期']).set_index('指数代码')['理论清单日期'].to_dict()
    current['理论清单日'] = current['指数代码'].map(dates)
    columns = ['库存截止日','客户名称','指数代码','方向','指数份数','币种',
               'FIFO剩余名义本金_原币','理论清单日']
    return current[columns].sort_values(['客户名称','指数代码']).reset_index(drop=True)

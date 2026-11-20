"""纯交易库存。成交金额为买入减卖出净流出，不作为剩余持仓成本。"""
from decimal import Decimal
from collections import deque
import pandas as pd


def fifo_index_principal(frame):
    """逐客户、完整指数代码按先入先出核销；本金取隔夜原金额，不取卖出回款。"""
    keys = ['客户名称','指数代码']
    fields = keys+['指数份数','FIFO剩余成本USD','剩余名义本金USD']
    lot_fields = keys+['开仓流水编号','开仓日期','开仓方向','初始份数','初始名义本金USD',
                       '剩余份数','剩余名义本金USD']
    close_fields = keys+['开仓流水编号','平仓流水编号','平仓日期','核销份数','核销原始本金USD']
    if frame.empty:
        return pd.DataFrame(columns=fields),pd.DataFrame(columns=lot_fields),pd.DataFrame(columns=close_fields)
    order = [c for c in ('日期','源行') if c in frame]
    data = frame.sort_values(order,kind='stable') if order else frame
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
    """原回报金额计成本，按日期及原文件行序移动加权；支持跨零反向持仓。"""
    output=[]
    order=[c for c in ('日期','源行') if c in frame]
    data=frame.sort_values(order,kind='stable') if order else frame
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
    return pd.DataFrame(output)


def build_holdings(reports):
    names = reports.index_trades.drop_duplicates('指数代码',keep='last').set_index('指数代码')['指数名称']

    def aggregate(frame, keys, quantity):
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
    for name,keys in [('客户指数持仓',['客户名称','指数代码']),('汇总指数持仓',['指数代码'])]:
        amounts = principal.groupby(keys,as_index=False,sort=False)[fields].sum()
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

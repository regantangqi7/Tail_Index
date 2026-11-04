"""纯交易库存。成交金额为买入减卖出净流出，不作为剩余持仓成本。"""
from decimal import Decimal
import pandas as pd


def moving_average_pnl(frame,keys,quantity,prices):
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
        mark=Decimal(str(prices[key[-1]])) if qty else Decimal(0)
        total=cash+qty*mark
        output.append({**dict(zip(keys,key)),'剩余成本USD':cost,'已实现盈亏USD':realized,
                       '未实现盈亏USD':total-realized,'累计盈亏USD':total})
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

    tables = {'汇总指数持仓':aggregate(reports.index_trades,['指数代码'],'交易份数'),
            '汇总股票持仓':aggregate(reports.stock_trades,['证券代码'],'交易数量'),
            '客户指数持仓':aggregate(reports.index_trades,['客户名称','指数代码'],'交易份数'),
            '客户指数股票持仓':aggregate(reports.stock_trades,['客户名称','指数代码','证券代码'],'交易数量'),
            '指数成交':reports.index_trades.copy(),'股票成交':reports.stock_trades.copy(),
            '双回报核对':reports.checks.copy(),'来源文件':reports.sources.copy()}
    if reports.raw_checks is not None and not reports.raw_checks.empty:
        tables['原始明细核对']=reports.raw_checks.copy()
    return tables

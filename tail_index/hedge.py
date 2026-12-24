"""真实成交保留，异常对冲及理论调整建议独立列示；不生成交易指令。"""
from decimal import Decimal, ROUND_HALF_UP
import pandas as pd
from .symbols import component_symbol


def execution_warnings(stocks):
    from .reports import hedge_batch_side
    keys = [c for c in ('日期','客户名称','指数代码','备注') if c in stocks]
    fields = keys+['证券代码','买入股数','卖出股数','净成交股数','提示']
    output = []
    for key,group in stocks.groupby(keys,sort=False):
        if group['买卖方向'].nunique()!=2: continue
        side = hedge_batch_side(group,str(key))
        for ticker,legs in group.groupby('证券代码',sort=False):
            buy = sum((Decimal(str(q)) for q in legs.loc[legs['买卖方向'].eq('买入'),'交易数量']),Decimal(0))
            sell = sum((Decimal(str(q)) for q in legs.loc[legs['买卖方向'].eq('卖出'),'交易数量']),Decimal(0))
            issues = []
            net = (buy-sell)*(1 if side=='买入' else -1)
            if net<0: issues.append('净股数与本批主方向相反，已保留真实净头寸；请核查是否对冲有误')
            if net==0: issues.append('本批该股净数量为零，净金额可能含交易损益；请核查反算依据')
            first,last = '首次成交时间_北京时间','末次成交时间_北京时间'
            original,reverse = legs.loc[legs['买卖方向'].eq(side)],legs.loc[legs['买卖方向'].ne(side)]
            if first in legs and last in legs and not original.empty and not reverse.empty:
                if reverse[first].min()<original[last].max():
                    issues.append('买卖成交时间区间重叠，汇总明细无法核定逐笔先后；请核查是否对冲有误')
            if issues:
                output.append({**dict(zip(keys,key if isinstance(key,tuple) else (key,))),
                               '证券代码':ticker,'买入股数':buy,'卖出股数':sell,
                               '净成交股数':buy-sell,'提示':'；'.join(issues)})
    return pd.DataFrame(output,columns=fields)


def position_checks(index_holdings, stock_holdings, components=None):
    """只列需要核查的仓位；理论先保留小数，再按原交易清单口径取整股。"""
    keys = ['客户名称','指数代码']
    coefficients = {} if components is None else {
        (r['指数代码'],component_symbol(r['证券代码'])):Decimal(str(r['每份指数股数']))
        for _,r in components.iterrows()}
    covered = {code for code,_ in coefficients}
    quantities = index_holdings.set_index(keys)['指数份数'].to_dict()
    records = stock_holdings.to_dict('records')
    existing = {(r['客户名称'],r['指数代码'],r['证券代码']) for r in records}
    for (client,code),units in quantities.items():
        if not units: continue
        for index,ticker in coefficients:
            if code==index and (client,code,ticker) not in existing:
                records.append({'客户名称':client,'指数代码':code,'证券代码':ticker,'证券数量':0})
    output=[]
    for row in records:
        units = Decimal(str(quantities.get((row['客户名称'],row['指数代码']),0)))
        actual = Decimal(str(row['证券数量']))
        coeff = coefficients.get((row['指数代码'],row['证券代码']),
                                 Decimal(0) if row['指数代码'] in covered else None)
        theoretical = Decimal(0) if units==0 else units*coeff if coeff is not None else None
        target = theoretical.quantize(Decimal(1),rounding=ROUND_HALF_UP) if theoretical is not None else None
        if not (units*actual<0 or (units==0 and actual!=0) or (target is not None and target!=actual)):
            continue
        adjustment = target-actual if target is not None else None
        issue = ('正股方向与指数持仓相反' if units*actual<0 else
                 '指数已平仓但正股仍有余额' if units==0 else '实际股数与理论取整股数不一致')
        output.append({**{k:row[k] for k in keys},'证券代码':row['证券代码'],
                       '指数份数':units,'实际股数':actual,'理论股数':theoretical,'理论取整股数':target,
                       '建议方向':('买入' if adjustment>0 else '卖出' if adjustment<0 else '无需调整') if adjustment is not None else '待取得清单',
                       '建议调整股数':abs(adjustment) if adjustment is not None else None,
                       '提示':issue+'，请核查是否对冲有误；仅供核查，不自动下单'+('；缺少本日清单，无法计算理论股数' if theoretical is None else '')})
    return pd.DataFrame(output,columns=keys+['证券代码','指数份数','实际股数','理论股数','理论取整股数','建议方向','建议调整股数','提示'])


def inventory_checks(root,as_of,tables):
    """库存只读本日已缓存的清单，缺失时提示，不联网、不影响真实流水入库。"""
    from pathlib import Path
    from zipfile import BadZipFile
    from .index_reference import load_index_basket
    from .quota import security_market_group
    components,sources = [],[]
    positions=tables['客户指数持仓']
    active=positions.loc[positions['指数份数'].ne(0),'指数代码'].unique()
    folder=Path(root)/'缓存/网站'
    if (folder/(as_of+'.zip')).is_file():
        for code in active:
            try:
                basket,date,files=load_index_basket(code,as_of,folder)
                if date!=as_of: raise ValueError(f'本日清单缺失，缓存清单日期为{date}')
                components.extend({'指数代码':code,'证券代码':component_symbol(r['证券代码']),
                                   '每份指数股数':r['清单股数'],
                                   '市场组':security_market_group(r['证券代码']),
                                   '清单交易市场':r.get('清单交易市场','')}
                                  for _,r in basket.iterrows())
                sources.extend({'指数代码':code,'理论清单日期':date,**f} for f in files)
            except (ValueError,OSError,KeyError,BadZipFile) as error:
                sources.append({'指数代码':code,'读取状态':'未采用：'+str(error)})
    else:
        sources.extend({'指数代码':code,'读取状态':f'未采用：缺少本日网站缓存{as_of}.zip'} for code in active)
    tables['对冲持仓检查']=position_checks(positions,tables['客户指数股票持仓'],pd.DataFrame(components))
    if '独立调整成交' in tables and not tables['独立调整成交'].empty:
        from .adjustments import retain_allocation_checks
        retain_allocation_checks(tables)
    tables['理论清单依据']=pd.DataFrame(sources,columns=None if sources else ['指数代码','理论清单日期','读取状态'])
    return pd.DataFrame(components)

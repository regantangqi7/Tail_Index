"""按成分成交均价合成点位，再以实际成交金额折算整数份数。"""
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import pandas as pd
from .symbols import component_symbol

def read_number(value, label, *, allow_zero=False):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f'{label}不是有效数值。') from error
    if not number.is_finite() or number < 0 or (number == 0 and not allow_zero):
        raise ValueError(f'{label}应为' + ('非负数。' if allow_zero else '正数。'))
    return number


def infer_index_price(fills, basket, locked_units=None, *, allow_signed=False):
    """点位按原单系数合成；金额/点位按0.5进1取整，不受计划份数限制。"""
    required = ['证券代码','交易市场','委托方向','委托数量','成交数量','成交均价']
    if not set(required).issubset(fills.columns):
        raise ValueError(f'成交文件缺少列：{sorted(set(required)-set(fills.columns))}')
    columns = required + (['成交金额'] if '成交金额' in fills else [])
    fills = fills[columns].dropna(how='all').copy()
    if fills.empty or basket.empty:
        raise ValueError('成交文件或原清单为空。')
    for column in ['证券代码','交易市场','委托方向']:
        if fills[column].isna().any():
            raise ValueError(f'{column}不可为空。')
        fills[column] = fills[column].astype(str).str.strip()
    fills['证券代码'] = fills['证券代码'].str.upper()
    if fills['委托方向'].nunique() != 1 or not fills['委托方向'].isin(['买入','卖出']).all():
        raise ValueError('一次只计算一个指数、一个买卖方向的成交。')
    if basket['证券代码'].duplicated().any():
        raise ValueError('原清单证券代码重复。')
    lookup = basket.set_index('证券代码')
    grouped = {}
    for number, row in fills.iterrows():
        symbol = row['证券代码']
        if symbol not in lookup.index or row['交易市场'] != lookup.loc[symbol,'交易市场']:
            raise ValueError(f'第{number+2}行证券或交易市场与原清单不一致：{symbol}')
        def value(raw,label):
            if not allow_signed: return read_number(raw,label,allow_zero=True)
            parsed = Decimal(str(raw))
            if not parsed.is_finite(): raise ValueError(f'{label}必须为有限数')
            return parsed
        ordered = value(row['委托数量'],f'{symbol}委托数量')
        executed = value(row['成交数量'],f'{symbol}成交数量')
        if ordered != ordered.to_integral_value() or executed != executed.to_integral_value():
            raise ValueError('本版成交与委托数量均须为整数股。')
        if abs(executed) > abs(ordered):
            raise ValueError(f'{symbol}成交数量超过该行委托数量。')
        price = (value(row['成交均价'],f'{symbol}成交均价') if allow_signed else
                 read_number(row['成交均价'],f'{symbol}成交均价')) if executed else Decimal(0)
        amount = executed * price
        if '成交金额' in fills:
            amount = value(row['成交金额'],f'{symbol}成交金额') if allow_signed else read_number(row['成交金额'],f'{symbol}成交金额',allow_zero=not executed)
            if ((not executed and amount) or abs(amount-executed*price)>Decimal('.01')) and not (allow_signed and not executed):
                raise ValueError(f'{symbol}成交金额与成交数量、均价不一致。')
        entry = grouped.setdefault(symbol, {'ordered':Decimal(0),'executed':Decimal(0),'amount':Decimal(0)})
        entry['ordered'] += ordered
        entry['executed'] += executed
        entry['amount'] += amount

    rows, missing, exact_point = [], [], Fraction(0)
    for _,row in basket.iterrows():
        symbol = row['证券代码']
        per_unit = read_number(row['每份股数'],f'{symbol}每份股数')
        entry = grouped.get(symbol, {'ordered':Decimal(0),'executed':Decimal(0),'amount':Decimal(0)})
        average = entry['amount']/entry['executed'] if entry['executed'] else None
        contribution = (Fraction(per_unit)*Fraction(entry['amount'])/Fraction(entry['executed'])
                        if average is not None and average>0 else None)
        if contribution is None:
            missing.append(symbol)
        else:
            exact_point += contribution
        rows.append({'证券代码':symbol,'交易市场':row['交易市场'],'每份股数':float(per_unit),
            '委托数量':int(entry['ordered']),'成交数量':int(entry['executed']),
            '成交均价_USD':float(average) if average is not None else None,
            '成交金额_USD':float(entry['amount']),
            '点位贡献':float(contribution) if contribution is not None else None})
    detail = pd.DataFrame(rows)
    total_amount = sum((e['amount'] for e in grouped.values()),Decimal(0))
    all_filled = not missing and all(e['ordered']==e['executed'] for e in grouped.values())
    point = Decimal(exact_point.numerator)/Decimal(exact_point.denominator) if not missing else None
    summary = {'成交点位_USD':point,'成交份数':None,'取整前成交份数':None,
        '指数名义成交金额_USD':None,'名义与股票成交金额差_USD':None,
        '实际成交金额_USD':total_amount,'原委托全部成交':all_filled,
        '已获得成交价成分数':len(basket)-len(missing),'总成分数':len(basket),'未成交成分':missing,
        '份数取整方式':'四舍五入（0.5进1）','原计划指数份数':None,'成交与计划份数差':None,
        '反算状态':'成交价不完整，无法反算成交点位和份数'}
    units = None
    if not missing and (total_amount<=0 or exact_point<=0):
        summary['成交点位_USD']=None
        summary['反算状态']='净金额或合成点位非正，无法反算，请核查对冲'
    elif not missing:
        # 保留原金额及均价的精确有理数，避免循环小数令恰好半份被错误舍去。
        ratio = Fraction(total_amount)/exact_point
        units = (2*ratio.numerator+ratio.denominator)//(2*ratio.denominator)
        summary.update({'成交份数':units,
            '取整前成交份数':Decimal(ratio.numerator)/Decimal(ratio.denominator),
            '指数名义成交金额_USD':units*point,
            '名义与股票成交金额差_USD':units*point-total_amount,
            '反算状态':'已按完整成分成交均价反算' if units else '金额不足半份，四舍五入为0份'})
    detail['反算份数理论股数'] = [float(Decimal(str(q))*units) if units is not None else None
                                  for q in basket['每份股数']]
    detail['股数偏差'] = detail['成交数量']-detail['反算份数理论股数']
    detail['偏差金额_USD'] = detail['股数偏差']*detail['成交均价_USD']
    if locked_units is not None:
        planned = read_number(locked_units,'原计划指数份数')
        summary['原计划指数份数'] = planned
        summary['成交与计划份数差'] = units-planned if units is not None else None
    return detail,summary


def prepare_inverse_trades(stocks):
    """同批回补按实际净股数、净金额反算，独立备注分别保留方向。"""
    from .reports import stock_amount_in_direction, hedge_batch_side
    stocks = stocks.copy()
    for side in ('买入','卖出'):
        stocks[f'原始{side}金额_USD'] = stocks['交易金额'].where(stocks['买卖方向'].eq(side), Decimal(0))
    stocks['对冲回补已净额处理'] = False
    keys = (['客户名称'] if '客户名称' in stocks else []) + ['指数代码','备注']
    output = []
    for key, group in stocks.groupby(keys,sort=False):
        if group['买卖方向'].nunique() == 1:
            output.append(group)
            continue
        side = hedge_batch_side(group,str(key))
        net_rows = []
        for ticker, legs in group.groupby('证券代码',sort=False):
            quantity = sum((qty if direction==side else -qty
                            for qty,direction in zip(legs['交易数量'],legs['买卖方向'])),Decimal(0))
            amount = stock_amount_in_direction(legs,side)
            row = legs.iloc[0].to_dict()
            row.update({'买卖方向':side,'交易数量':quantity,'交易金额':amount,'对冲回补已净额处理':True})
            for direction in ('买入','卖出'):
                column = f'原始{direction}金额_USD'
                row[column] = sum(legs[column],Decimal(0))
            net_rows.append(row)
        output.append(pd.DataFrame(net_rows))
    return pd.concat(output,ignore_index=True)


def infer_report_groups(stocks, baskets):
    """按指数/备注/方向分笔，含客户列时另分客户；汇总重算逐股VWAP。"""
    original_stocks = stocks.copy()
    stocks = prepare_inverse_trades(stocks)
    batches,totals,clients,details = [],[],[],[]
    batch_keys=(['客户名称'] if '客户名称' in stocks else [])+['指数代码','备注','买卖方向']
    levels=[('分笔',batch_keys,batches)]
    if '客户名称' in stocks:
        levels.append(('客户指数汇总',['客户名称','指数代码','买卖方向'],clients))
    levels.append(('指数汇总',['指数代码','买卖方向'],totals))
    for level,keys,target in levels:
        for key,group in stocks.groupby(keys,sort=False):
            labels = dict(zip(keys,key))
            code = labels['指数代码']
            basket = baskets[code].copy()
            currencies=set(group['币种'].fillna('USD')) if '币种' in group else {'USD'}
            if len(currencies)!=1:
                raise ValueError(f'{code}同一指数混有多个成交币种，禁止混算点位或金额')
            currency=next(iter(currencies))
            if currency in {'USD','HKD'} and '报价币种' in basket and set(basket['报价币种'])!={currency}:
                raise ValueError(f'{code}成交币种{currency}与当日成分清单报价币种不符')
            if '交易市场' in group:
                from .quota import security_market_group,GAMS_MARKETS
                expected={component_symbol(t):security_market_group(t) for t in basket['证券代码']}
                for _,r in group.iterrows():
                    if pd.isna(r['交易市场']) and currency=='USD' and pd.isna(r.get('委托序号')):
                        continue  # 旧美元简版无市场，原始委托明细仍逐行验证。
                    actual=GAMS_MARKETS.get(r['交易市场'])
                    if actual is None or actual!=expected.get(r['证券代码']):
                        raise ValueError(f'{code}/{r["证券代码"]}回报交易市场与成分清单不符：{r["交易市场"]}')
            basket['证券代码'] = basket['证券代码'].map(component_symbol)
            basket['每份股数'] = basket['清单股数']
            if basket['证券代码'].duplicated().any():
                raise ValueError(f'{code}成分存在跨市场同代码，当前回报不能唯一识别')
            unknown = set(group['证券代码'])-set(basket['证券代码'])
            if unknown: raise ValueError(f'{code}成交证券不在当日清单：{sorted(unknown)}')
            basket['交易市场'] = '回报反算'
            fills = []
            for _,row in basket.iterrows():
                subset = group.loc[group['证券代码'].eq(row['证券代码'])]
                qty = sum(subset['交易数量'],Decimal(0))
                amount = sum(subset['交易金额'],Decimal(0))
                fills.append({'证券代码':row['证券代码'],'交易市场':'回报反算',
                    '委托方向':labels['买卖方向'],'委托数量':qty,'成交数量':qty,
                    '成交均价':amount/qty if qty else 0,'成交金额':amount})
            detail,summary = infer_index_price(pd.DataFrame(fills),basket,allow_signed=True)
            # 股票回报不含原委托量，不能以接口数量上界推断委托完成情况。
            for field in ('原委托全部成交','原计划指数份数','成交与计划份数差'):
                summary.pop(field,None)
            summary['对冲回补已净额处理'] = bool(group['对冲回补已净额处理'].any())
            for side in ('买入','卖出'):
                column = f'原始{side}金额_USD'
                summary[column] = sum(group[column],Decimal(0))
            # 原币反算，不允许对港元结果继续使用USD列名。
            if currency!='USD':
                summary={k.removesuffix('_USD')+'_'+currency if k.endswith('_USD') else k:v for k,v in summary.items()}
                detail=detail.rename(columns={k:k.removesuffix('_USD')+'_'+currency for k in detail if k.endswith('_USD')})
            target.append({**labels,'币种':currency,'清单日期':baskets[code].attrs.get('清单日期',''),**summary})
            for field,value in {'层级':level,'币种':currency,**labels}.items(): detail[field] = value
            details.append(detail)
    from .hedge import execution_warnings
    warnings = execution_warnings(original_stocks)
    for table in (totals,batches,clients):
        for row in table:
            affected = warnings.loc[warnings['指数代码'].eq(row['指数代码'])]
            if row.get('备注') is not None: affected=affected.loc[affected['备注'].eq(row['备注'])]
            if row.get('客户名称') is not None and '客户名称' in affected: affected=affected.loc[affected['客户名称'].eq(row['客户名称'])]
            row['对冲需核查'] = not affected.empty
            if row['对冲需核查']:
                row['反算状态'] += '；对冲需核查，反算结果仅供核对'
    result={'逐笔反算':pd.DataFrame(batches)}
    if '客户名称' in stocks:
        result['客户指数汇总']=pd.DataFrame(clients)
    result.update({'指数汇总':pd.DataFrame(totals),
                   '成分反算':pd.concat(details,ignore_index=True),'对冲检查':warnings})
    return result


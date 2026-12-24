"""日频篮子额度：GAMS剩余额度、指数总上限及隔夜指数成本库存。"""
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import json
from pathlib import Path
import re
import numpy as np
import pandas as pd
from .symbols import us_trade_symbol


MSCI_CAP_CNY = Decimal('1500000000')
SOLACTIVE_CAP_CNY = Decimal('3000000000')
CCX_CAP_CNY = Decimal('3000000000')

MARKET_QUOTE_CURRENCIES = {'US':'USD', 'HK':'HKD', 'JP':'JPY', 'KR':'KRW'}
QUOTA_CURRENCIES = frozenset(MARKET_QUOTE_CURRENCIES.values())


def load_quota_inventory(root, as_of, codes, *, report_dir='', component_currencies=None):
    from .close_allocation import allocation_source, read_close_allocation, split_index_close
    from .reports import load_index_reports,merged_execution_rows,day,sha256,execution_dates,raw_execution_rows,raw_inventory_groups,parse_index_remark
    from .reports import confirmed_swap, match_basis, number, read_match_confirmations
    folder=Path(report_dir or '输入/成交回报')
    if not folder.is_absolute(): folder=Path(root)/folder
    alias_path=Path(root)/'输入/客户映射.json'
    aliases=json.loads(alias_path.read_text(encoding='utf-8')) if alias_path.exists() else {}
    requested = set(codes)
    codes = requested
    rule = read_close_allocation(root)
    if rule is not None and requested & rule.codes and rule.date <= day(as_of):
        codes = requested | rule.codes
    else:
        rule = None
    component_currencies = component_currencies or {}
    explicit = {code for code,currencies in component_currencies.items()
                if len(currencies)>1 or currencies & {'JPY','KRW'}}
    trades,sources=load_index_reports(folder,as_of,codes,aliases=aliases,allowed_currencies=QUOTA_CURRENCIES,
                                     explicit_currency_codes=explicit)
    confirmations, confirmation_sources = read_match_confirmations(root)
    if confirmation_sources:
        sources = pd.concat([sources, pd.DataFrame(confirmation_sources)], ignore_index=True)
    # 看到新的指数股票成交却没有对应隔夜记录时，不能悄悄沿用旧库存。
    raw_days = {}
    for path in sorted(folder.glob('*境外现货委托明细*.xlsx')):
        if path.name.startswith('~$'): continue
        match=re.search(r'(\d{8})',path.stem)
        if not match: raise ValueError(f'{path.name}文件名缺少业务日期')
        date=day(match[1])
        if date>as_of: continue
        raw_days.setdefault(date, []).append((path, sha256(path)))
    for date, day_files in sorted(raw_days.items()):
        path = day_files[0][0]
        detail_rows,other_days = merged_execution_rows([file for file, _ in day_files],date)
        day_trades = trades.loc[trades['日期'].eq(pd.Timestamp(date))]
        correction_codes = set()
        mixed_codes = set()
        spot_amounts = {}
        for n,row in detail_rows:
            label = f'{row["源文件"]}!{n}'
            code=str(row.get('备注') or '').strip().split('_',1)[0].strip().upper()
            if code not in codes: continue
            parsed=parse_index_remark(row.get('备注'))
            if parsed is None: raise ValueError(f'{label}指数备注格式无效：{row.get("备注")}')
            _,_,hint=parsed
            try: qty=Decimal(str(row.get('成交数量')))
            except (InvalidOperation,ValueError,TypeError) as exc: raise ValueError(f'{label}成交数量无效') from exc
            if not qty.is_finite() or qty<0: raise ValueError(f'{label}成交数量无效')
            if not qty:
                try: amount=Decimal(str(row.get('成交金额')))
                except (InvalidOperation,ValueError,TypeError) as exc: raise ValueError(f'{label}成交金额无效') from exc
                if not amount.is_finite() or amount!=0: raise ValueError(f'{label}零成交数量不能带有成交金额')
                continue
            allowed = component_currencies.get(code, ())
            currency=str(row.get('币种') or '').strip().upper()
            if len(allowed)>1 or currency in {'JPY','KRW'}:
                market = GAMS_MARKETS.get(str(row.get('交易市场') or '').strip())
                if (allowed and currency not in allowed) or currency != MARKET_QUOTE_CURRENCIES.get(market):
                    raise ValueError(f'{label}/{code}现货币种与交易市场或成分清单不符')
            execution_dates(row,date,label)
            direction=str(row.get('委托方向')).strip()
            if direction not in {'买入','卖出'}:
                raise ValueError(f'{label}/{code}现货成交方向无效：{direction}')
            amount = number(row.get('成交金额'), f'{label}/成交金额')
            registered = day_trades.loc[day_trades['指数代码'].eq(code)]
            if registered.empty:
                raise ValueError(f'{date}/{code}原始明细有成交但正式回报尚未入库，请补充日间/隔夜回报')
            if len(allowed)>1:
                mixed_codes.add(code)
                continue
            key = (code, direction)
            spot_amounts[key] = spot_amounts.get(key, Decimal(0)) + amount
            if not registered['币种'].eq(currency).all():
                raise ValueError(f'{date}/{code}股票和互换成交币种不符，请核对日间/隔夜正式回报')
            if currency=='HKD' or hint or not registered['买卖方向'].eq(direction).any():
                correction_codes.add(code)
        # 同指数当天可同时有其他客户的正常卖出；仍须逐备注核对景林式回调。
        batch_sides = {}
        for _, row in detail_rows:
            parsed=parse_index_remark(row.get('备注'))
            if parsed and parsed[0] in codes and Decimal(str(row.get('成交数量') or 0)) > 0:
                code,remark,_=parsed
                batch_sides.setdefault((code,remark),set()).add(str(row.get('委托方向')).strip())
        correction_codes.update(code for (code,_),sides in batch_sides.items() if len(sides)>1)
        for (code, direction), amount in spot_amounts.items():
            if code in correction_codes:
                continue
            registered = day_trades.loc[day_trades['指数代码'].eq(code) & day_trades['买卖方向'].eq(direction)]
            if len(registered) == 1:
                swap = registered.iloc[0]
                details = confirmed_swap({
                    '成交金额':swap['交易金额'],'数量':swap['交易份数'],'成交均价':swap['指数点位'],'币种':swap['币种'],
                    '源文件':swap['源文件'],'源行':swap['源行'],'代码':code,'交易方向':direction,'交易对手':swap['原交易对手'],
                    '成交时段':swap['成交时段'],
                }, confirmations)
                if not match_basis(amount, details, code, allow_hedge_variance=True):
                    reason = f'{date} {direction}现货合计{amount:,.2f}、正式回报{swap["交易金额"]:,.2f} {swap["币种"]}'
                    issue = {'业务日期': date, '指数代码': code, '类型': '额度库存金额核对', '额度核对提示': reason,
                             '源文件': '、'.join(file.name for file, _ in day_files), '对应正式回报': swap['源文件'], '对应源行': swap['源行']}
                    sources = pd.concat([sources, pd.DataFrame([issue])], ignore_index=True)
        for code in sorted(correction_codes - mixed_codes):
            matching_rows = [(n, row) for n, row in detail_rows
                             if str(row.get('备注') or '').strip().split('_',1)[0].strip().upper() == code]
            stock, _ = raw_execution_rows(path,date,[code],currency='AUTO',source_rows=matching_rows,
                                          allowed_currencies=QUOTA_CURRENCIES)
            registered = day_trades.loc[day_trades['指数代码'].eq(code)].rename(columns={
                '指数代码':'代码','买卖方向':'交易方向','交易份数':'数量',
                '指数点位':'成交均价','交易金额':'成交金额','客户名称':'交易对手',
            })
            relevant={key:confirmed_swap(dict(row, 交易对手=row['原交易对手']), confirmations)
                      for key,row in registered.set_index(['源文件','源行'],drop=False).to_dict('index').items()}
            matched=raw_inventory_groups(stock,relevant,aliases,date)
            if set(relevant)!={n for _,_,n in matched}:
                raise ValueError(f'{date}/{code}存在未配对正式回报，请核对客户及成交备注')
        for file,digest in day_files:
            if sha256(file)!=digest: raise ValueError(f'读取期间回报已变化：{file.name}')
        sources=pd.concat([sources,pd.DataFrame([{'业务日期':date,'类型':'成交完整性检查（不作库存成本）',
            '源文件':file.name,'SHA256':digest,'读取状态':f'已核对并合并同日现货文件；跨日或重复未采用{len(other_days)}行'}
            for file,digest in day_files])],ignore_index=True)
        if mixed_codes:
            sources = pd.concat([sources, pd.DataFrame([
                {'业务日期':date, '指数代码':code, '类型':'混合币种额度库存',
                 '读取状态':'已确认同日有正式互换回报；现货不同币种不累加对账，FIFO按正式互换结算币种'}
                for code in sorted(mixed_codes)
            ])], ignore_index=True)
    if alias_path.exists():
        sources=pd.concat([sources,pd.DataFrame([{'类型':'客户映射','源文件':alias_path.name,
            'SHA256':sha256(alias_path)}])],ignore_index=True)
    trades, allocation = split_index_close(trades, rule)
    if allocation is not None:
        sources = pd.concat([sources, pd.DataFrame([allocation_source(rule, allocation)])], ignore_index=True)
    return trades.loc[trades['指数代码'].isin(requested)].reset_index(drop=True), sources


def remaining_index_costs(trades, usd_cny, *, hkd_cny=None, native_cny=None):
    """按客户分别FIFO核销原始本金，汇总绝对占用，客户间多空不抵消。"""
    from .holdings import fifo_index_principal
    fx=Decimal(str(usd_cny))
    if not fx.is_finite() or fx<=0: raise ValueError('USD/CNY必须为正有限数')
    columns=['客户名称','指数代码','指数份数','剩余成本USD','已占用成本CNY']
    if trades.empty: return pd.DataFrame(columns=columns)
    needed={'客户名称','指数代码','买卖方向','交易份数','交易金额'}
    if not needed.issubset(trades): raise ValueError('指数库存缺少成交字段')
    if trades[list(needed)].isna().any().any(): raise ValueError('指数库存成交字段为空')
    if not trades['买卖方向'].isin(['买入','卖出']).all(): raise ValueError('指数库存交易方向无效')
    for col in ('交易份数','交易金额'):
        if not all(Decimal(str(v)).is_finite() and Decimal(str(v))>0 for v in trades[col]):
            raise ValueError(f'指数库存{col}无效')
    costs,_,_=fifo_index_principal(trades,allowed_currencies=QUOTA_CURRENCIES)
    result=costs.rename(columns={'FIFO剩余成本USD':'剩余成本USD'})
    if '币种' in result and result['币种'].ne('USD').any():
        inputs = dict(native_cny or {})
        if hkd_cny is not None:
            inputs['HKD'] = hkd_cny
        rates = {'USD':fx}
        for currency in set(result['币种']) - {'USD'}:
            try:
                rate = Decimal(str(inputs.get(currency)))
            except (InvalidOperation, ValueError) as error:
                raise ValueError(f'{currency}/CNY必须为正有限数') from error
            if not rate.is_finite() or rate<=0:
                raise ValueError(f'{currency}/CNY必须为正有限数')
            rates[currency] = rate
        result['剩余成本_原币']=result['FIFO剩余成本_原币']
        result['换算汇率_CNY每原币']=result['币种'].map(rates)
        result['已占用成本CNY']=[abs(v)*r for v,r in zip(result['剩余成本_原币'],result['换算汇率_CNY每原币'])]
        return result[columns+['币种','剩余成本_原币','换算汇率_CNY每原币']]
    result['已占用成本CNY']=[abs(v)*fx for v in result['剩余成本USD']]
    return result[columns]


GAMS_MARKETS = {**dict.fromkeys(['纳斯达克','纽交所','美国证券交易所','巴兹全球市场','Pink粉单市场','粉单市场'],'US'),
              '韩国交易所':'KR','港交所':'HK','东交所':'JP','多伦多交易所':'CA',
              '澳大利亚交易所':'AU','新交所':'SG','巴黎交易所':'FR','伦交所':'GB','德意志交易所':'DE'}


def security_market_group(ticker):
    suffixes = {'KP':'KR','KQ':'KR','KS':'KR','HK':'HK','JP':'JP','JT':'JP',
                'CN':'CA','CT':'CA','AU':'AU','SP':'SG','FP':'FR','LN':'GB','GY':'DE'}
    parts = str(ticker).split()
    if len(parts)!=3 or parts[2]!='Equity': raise ValueError(f'无法识别成分证券市场：{ticker}')
    suffix = parts[1]
    if re.fullmatch(r'U[A-Z]',suffix) or suffix=='PQ': return 'US'
    if suffix not in suffixes: raise ValueError(f'{ticker}尚缺市场映射，请补充明确对应关系')
    return suffixes[suffix]


def match_gams(components, raw):
    """按证券代码和市场匹配额度；保留缺失，不把跨市场同代码混为一只股票。"""
    def symbol(value,group):
        text = str(value).strip().upper()
        if group=='US': return us_trade_symbol(text)
        if re.fullmatch(r'\d+\.0',text): text = text[:-2]
        if text.isdigit() and group in {'KR','HK','JP'}:
            return str(int(text))  # 韩国等数字代码仅规范前导零，不跨市场合并。
        return text
    left,right = components.copy(),raw.copy()
    left['GAMS市场组'] = left['彭博代码'].map(security_market_group)
    right['GAMS市场组'] = right['市场名称'].astype(str).str.strip().map(GAMS_MARKETS)
    for frame in (left,right):
        frame['GAMS匹配代码'] = [symbol(v,g) for v,g in zip(frame['证券代码'],frame['GAMS市场组'])]
    us = left['GAMS市场组'].eq('US')
    left.loc[us,'证券代码'] = left.loc[us,'GAMS匹配代码']
    keys = ['GAMS市场组','GAMS匹配代码']
    relevant = right.merge(left[keys].drop_duplicates(),on=keys,how='inner')
    if relevant.duplicated(keys).any():
        raise ValueError('GAMS相关证券在同一市场有重复记录，不能自动相加')
    relevant['理论可用'] = pd.to_numeric(relevant['理论可用'].replace('#N/A',np.nan),errors='raise')
    relevant = relevant.rename(columns={'市场名称':'GAMS市场名称'})
    result = left.merge(relevant[keys+['GAMS市场名称','理论可用']],on=keys,how='left',validate='many_to_one')
    result['GAMS核对'] = np.select(
        [result['GAMS市场名称'].isna(),result['理论可用'].isna()],
        ['未匹配','已匹配，理论可用缺失'],default='已匹配')
    return result

def calculate_quota(components, usd_cny, missing_policy="block", *, msci_indices=(),
                    solactive_indices=(), ccx_indices=(), occupied_cny=None, inventory_issues=None):
    """按指数代码独立计算完整篮子上限，返回主表及GAMS、指数总上限核对。"""
    if not np.isfinite(usd_cny) or usd_cny <= 0:
        raise ValueError("USD/CNY必须为正的有限数")
    if missing_policy not in {"block", "zero"}:
        raise ValueError("缺失额度策略只能是block或zero")
    identity = (['GAMS市场组','GAMS匹配代码'] if 'GAMS匹配代码' in components else ['证券代码'])
    if components.duplicated(['指数代码', *identity]).any():
        raise ValueError("同一指数的成分股重复")
    output, checks = [], []
    index_caps = {}
    for indices, provider, cap in (
        (msci_indices, 'MSCI', MSCI_CAP_CNY),
        (solactive_indices, 'Solactive', SOLACTIVE_CAP_CNY),
        (ccx_indices, 'CCX', CCX_CAP_CNY),
    ):
        codes = set(indices)
        if codes.intersection(index_caps):
            raise ValueError('同一指数代码只能归属一家供应商')
        index_caps.update(dict.fromkeys(codes, (provider, cap)))
    occupied_cny = {} if occupied_cny is None else occupied_cny
    missing_costs = index_caps.keys() - occupied_cny.keys()
    if missing_costs:
        raise ValueError(f'指数缺少库存成本占用：{sorted(missing_costs)}，不会默认按0')
    fx = Decimal(str(usd_cny))
    for index, group in components.groupby("指数代码", sort=False):
        provider, cap = index_caps.get(index, (None, None))
        occupied=Decimal(str(occupied_cny[index])) if cap is not None else None
        if occupied is not None and (not occupied.is_finite() or occupied<0):
            raise ValueError(f'{index}库存占用必须为非负有限数')
        remaining=max(cap-occupied,Decimal(0)) if cap is not None else None
        gams_upper=np.nan
        gams_binding=''
        gams_binding_quota=np.nan
        name = group["指数名称"].iloc[0]
        weights = group["权重"]
        levels = group["参考点位"]
        if (not np.isfinite(weights).all() or (weights <= 0).any()
                or not np.isclose(weights.sum(), 1., atol=1e-8, rtol=0)):
            raise ValueError(f"{index}权重不完整或非法；不会自动重新归一化")
        if levels.nunique() != 1 or not np.isfinite(levels).all() or (levels <= 0).any():
            raise ValueError(f"{index}参考点位无效")
        quotas = group["理论可用"]
        if np.isinf(quotas).any():
            raise ValueError(f"{index}额度包含无穷值")
        absent = group.loc[quotas.isna(), "证券代码"].tolist()
        missing_reason = ''
        if absent and 'GAMS核对' in group:
            missing_reason = '；'.join(
                f'GAMS{state} {"、".join(rows["证券代码"])}'
                for state,rows in group.loc[quotas.isna()].groupby('GAMS核对',sort=False))
        status = "正常" if not absent else ("待核对：缺失额度" if missing_policy == "block" else "缺失额度按0")
        issue = (inventory_issues or {}).get(index, '')
        if issue:
            status = '待核对：现货与正式回报金额'
        if issue or (absent and missing_policy == "block"):
            units, cny, usd, upper, binding = pd.NA, np.nan, np.nan, np.nan, ""
            binding_quota = np.nan
        else:
            # 每只股票的剩余额度：原始缺失留在明细，可新增额度缺失按0、负数截为0。
            available = [max(Decimal(str(q)), Decimal(0)) for q in quotas.fillna(0)]
            point = Decimal(str(levels.iloc[0]))
            # 实际材料使用逐股“清单股数×股价”；纯权重算例也可调用本函数。
            if "每份参考价值USD" in group:
                values = group["每份参考价值USD"]
                if not np.isfinite(values).all() or (values <= 0).any():
                    raise ValueError(f"{index}每份股票参考价值无效")
                if not np.allclose(values / levels, weights, rtol=1e-12, atol=0):
                    raise ValueError(f"{index}权重与逐股参考价值不一致")
                unit_values = [Decimal(str(v)) for v in values]
            else:
                unit_values = [Decimal(str(w)) * point for w in weights]
            # 成分股i允许的份数 = 可新增额度i / 每份指数中该股的CNY占用。
            if '每份参考价值CNY' in group:
                unit_cny = [Decimal(str(value)) for value in group['每份参考价值CNY']]
                if any(not value.is_finite() or value<=0 for value in unit_cny):
                    raise ValueError(f'{index}每份人民币占用无效')
            else:
                unit_cny = [v*fx for v in unit_values]
            basket_cny = sum(unit_cny)
            unit_caps = [q/v for q,v in zip(available,unit_cny)]
            minimum = min(unit_caps)
            gams_upper=float(minimum*basket_cny)
            gams_minimum=minimum
            index_minimum = remaining / basket_cny if remaining is not None else None
            if index_minimum is not None:
                minimum = min(minimum, index_minimum)
            units = int(minimum.to_integral_value(rounding=ROUND_FLOOR))
            usd_d = Decimal(units) * point
            usd,cny,upper = float(usd_d),float(Decimal(units)*basket_cny),float(minimum*basket_cny)
            # 所有并列最小者都展示；两只缺失股票不会只显示第一只。
            limiting = [i for i, value in enumerate(unit_caps) if value == gams_minimum]
            stocks = [str(group.iloc[i]["证券代码"]) for i in limiting]
            amounts = [available[i] for i in limiting]
            binding = "；".join(stocks)
            binding_quota = (float(amounts[0]) if len(set(amounts)) == 1 else
                             "；".join(f"{s}: {q:,.2f}" for s, q in zip(stocks, amounts)))
            gams_binding,gams_binding_quota=binding,binding_quota
            if index_minimum is not None and index_minimum <= gams_minimum:
                index_binding = f'{provider}指数总上限'
                binding = index_binding if index_minimum < gams_minimum else f'{binding}；{index_binding}'
                binding_quota = float(remaining)
        output.append([name, index, cny, usd, units, binding, binding_quota])
        checks.append({"指数代码": index, "指数名称": name, "状态": status,
                       "未取整CNY上限": upper, "限制成分股": gams_binding, "该标的额度": gams_binding_quota,
                       '最终额度限制':binding,
                       "缺失证券": "; ".join(absent), "额度缺失原因":missing_reason,
                       "库存核对提示": issue, "参考点位": float(levels.iloc[0]),
                       'GAMS篮子上限CNY':gams_upper,
                       'MSCI上限CNY':float(cap) if provider=='MSCI' else np.nan,
                       '已占用成本CNY':float(occupied) if occupied is not None else np.nan,
                       'MSCI剩余额度CNY':float(remaining) if provider=='MSCI' else np.nan,
                       '指数上限CNY':float(cap) if cap is not None else np.nan,
                       '指数剩余额度CNY':float(remaining) if remaining is not None else np.nan})
    columns = ["指数名称", "指数代码", "最大可做金额（CNY）", "最大可做金额（USD）", "最大可做份数",
               "额度限制标的", "该标的额度"]
    result = pd.DataFrame(output, columns=columns)
    result["最大可做份数"] = result["最大可做份数"].astype("Int64")
    checks=pd.DataFrame(checks)
    result=result.merge(checks[['指数代码','GAMS篮子上限CNY','MSCI上限CNY','已占用成本CNY','MSCI剩余额度CNY',
                                '指数上限CNY','指数剩余额度CNY']],
                        on='指数代码',validate='one_to_one')
    return result, checks


def quota_overview(table, checks, components):
    """逐指数展示完整篮子可新增额度；不同篮子共享GAMS，不计算跨指数合计。"""
    metadata = (components.groupby(['指数代码', '清单日期'], sort=False)['报价币种']
                .agg(lambda values: '、'.join(sorted(set(values)))).rename('成分报价币种').reset_index())
    data = table.merge(metadata, on='指数代码', validate='one_to_one').merge(
        checks[['指数代码', '缺失证券', '额度缺失原因', '未取整CNY上限', '库存核对提示']], on='指数代码', validate='one_to_one')
    rows = []
    for row in data.to_dict('records'):
        units = row['最大可做份数']
        reason = row['额度限制标的']
        if row['库存核对提示']:
            status = '待核对'
            reason = row['库存核对提示']
        elif row['缺失证券']:
            status = '待核对' if pd.isna(units) else '缺失按零'
            reason = row['额度缺失原因'] or 'GAMS缺失 ' + row['缺失证券']
        elif units > 0:
            status = '可新增'
        elif row['未取整CNY上限'] > 0:
            status = '不足一份'
        else:
            status = '额度为零'
        rows.append({'指数代码': row['指数代码'], '状态': status,
                     '可新增金额（CNY）': row['最大可做金额（CNY）'], '可新增份数': units,
                     '指数币种': row.get('指数币种', row['成分报价币种']), '成分报价币种':row['成分报价币种'],
                     '限制因素': reason, '清单日期': row['清单日期']})
    result = pd.DataFrame(rows)
    result['可新增份数'] = result['可新增份数'].astype('Int64')
    return result


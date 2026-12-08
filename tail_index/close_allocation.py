"""按本地指定的一次合并回报核销原指数库存。"""

from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
import re

import pandas as pd

from .reports import day


@dataclass(frozen=True)
class CloseAllocation:
    date: str
    client: str
    reported: str
    original: str
    digest: str

    @property
    def codes(self):
        return {self.reported, self.original}


def read_close_allocation(root):
    path = Path(root) / '输入/合并平仓.json'
    if not path.is_file():
        return None
    raw = path.read_bytes()
    record = json.loads(raw.decode('utf-8-sig'))
    date = day(record['业务日期'])
    client = record['客户名称'].strip()
    reported = record['回报指数'].strip().upper()
    original = record['另一原代码'].strip().upper()
    if not client or reported == original or not all(re.fullmatch(r'[A-Z0-9]+', c) for c in (reported, original)):
        raise ValueError('合并平仓须填写一名客户和两个不同的完整原指数代码')
    return CloseAllocation(date, client, reported, original, sha256(raw).hexdigest())


def _scope(trades, rule):
    return trades['客户名称'].eq(rule.client) & trades['指数代码'].isin(rule.codes)


def _net(trades, quantity):
    return sum((Decimal(str(value)) * (1 if side == '买入' else -1)
                for value, side in trades[[quantity, '买卖方向']].itertuples(index=False, name=None)), Decimal(0))


def split_index_close(trades, rule):
    """返回会计拆分后的指数流水及原回报、归属份数和指数名称。"""
    if rule is None or trades.empty:
        return trades, None
    date = pd.Timestamp(rule.date)
    scoped = trades.loc[_scope(trades, rule)]
    same_day = scoped.loc[scoped['日期'].eq(date)]
    closing = same_day.loc[same_day['指数代码'].eq(rule.reported)
                           & same_day['买卖方向'].eq('卖出')
                           & same_day['原交易方向'].isin(['卖出', '卖出平仓'])]
    if closing.empty:
        return trades, None
    label = f'{rule.date}/{rule.client}/{rule.reported}合并平仓'
    if len(same_day) != 1 or len(closing) != 1:
        raise ValueError(f'{label}须有唯一合并回报，请核对当日两个原代码的成交记录')
    prior = scoped.loc[scoped['日期'].lt(date)].sort_values('日期', kind='stable')
    row = closing.iloc[0]
    units = {code: _net(prior.loc[prior['指数代码'].eq(code)], '交易份数')
             for code in (rule.original, rule.reported)}
    total = sum(units.values())
    if any(q <= 0 or q != q.to_integral_value() for q in units.values()) or total != row['交易份数']:
        raise ValueError(f'{label}份数不符：原代码可核销份数{units}，正式回报{row["交易份数"]}份')
    if not prior['币种'].eq(row['币种']).all():
        raise ValueError(f'{label}原库存与回报币种不同')
    names = prior.drop_duplicates('指数代码', keep='last').set_index('指数代码')['指数名称'].to_dict()
    identifier = row['指数流水编号']
    amounts = {rule.original: row['交易金额'] * units[rule.original] / total}
    amounts[rule.reported] = row['交易金额'] - amounts[rule.original]
    pieces = [
        {**row.to_dict(), '指数代码': code, '指数名称': names[code], '交易份数': units[code],
         '交易金额': amounts[code], '指数流水编号': f'{identifier}-{code}',
         '合并平仓原代码': rule.reported, '合并平仓原流水编号': identifier}
        for code in units
    ]
    parts = pd.DataFrame(pieces, index=[closing.index[0]] * len(pieces))
    combined = pd.concat([trades.drop(index=closing.index), parts]).sort_index(kind='stable')
    return combined.reset_index(drop=True), (row, units, names)


def _split_stock_close(stocks, rule, row, names):
    identifier = row['指数流水编号']
    linked = stocks['指数流水编号'].eq(identifier)
    fills = stocks.loc[linked]
    prior = stocks.loc[_scope(stocks, rule) & stocks['日期'].lt(row['日期'])]
    if fills.empty:
        raise ValueError('合并平仓缺少已配对的股票成交')
    positions = {(code, symbol): _net(group, '交易数量')
                 for (code, symbol), group in prior.groupby(['指数代码', '证券代码'])}
    seen = defaultdict(Decimal)
    allocated = defaultdict(Decimal)
    pieces = []
    positions_in_file = []
    for position, fill in fills.iterrows():
        symbol, side = fill['证券代码'], fill['买卖方向']
        original = positions.get((rule.original, symbol), Decimal(0))
        reported = positions.get((rule.reported, symbol), Decimal(0))
        quantity = fill['交易数量']
        if min(original, reported) < 0 or original + reported <= 0 or quantity != quantity.to_integral_value():
            raise ValueError(f'合并平仓股票{symbol}缺少合适的原代码持仓或成交为非整股，请核对分配')
        # 按平仓前实际股数分配，逐只、逐方向累计取整，原成交金额用差额保全。
        key = symbol, side
        seen[key] += quantity
        target = (seen[key] * original / (original + reported)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        split_qty = target - allocated[key]
        allocated[key] = target
        split_amount = fill['交易金额'] * split_qty / quantity
        for code, shares, amount in (
            (rule.original, split_qty, split_amount),
            (rule.reported, quantity - split_qty, fill['交易金额'] - split_amount),
        ):
            if shares:
                positions_in_file.append(position)
                pieces.append({
                    **fill.to_dict(), '指数代码': code, '指数名称': names[code],
                    '交易数量': shares, '交易金额': amount,
                    '股票流水编号': f'{fill["股票流水编号"]}-{code}', '指数流水编号': f'{identifier}-{code}',
                    '合并平仓原代码': rule.reported, '合并平仓原流水编号': identifier,
                })
    parts = pd.DataFrame(pieces, index=positions_in_file)
    return pd.concat([stocks.loc[~linked], parts]).sort_index(kind='stable').reset_index(drop=True)


def allocation_source(rule, allocation):
    row, units, _ = allocation
    return {'业务日期': rule.date, '类型': '一次性合并平仓拆分', '源文件': '合并平仓.json', 'SHA256': rule.digest,
            '读取状态': f'{rule.client} {row["源文件"]} 第{row["源行"]}行 {rule.reported} → '
                        + '、'.join(f'{code} {units[code]}份' for code in units)}


def apply_close_allocation(data, rule):
    trades, allocation = split_index_close(data.index_trades, rule)
    if allocation is None:
        return data
    row, _, names = allocation
    stocks = _split_stock_close(data.stock_trades, rule, row, names)
    sources = pd.concat([data.sources, pd.DataFrame([allocation_source(rule, allocation)])], ignore_index=True)
    return replace(data, index_trades=trades, stock_trades=stocks, sources=sources)

"""按公司行动的除息日与业务实际净股数计算累计正股毛股息。"""
from collections import defaultdict
from decimal import Decimal
import re

import pandas as pd

from .reports import day, number


EVENT_COLUMNS = ['证券代码', '除息日', '每股股息', '股息币种', '支付日', '来源']
DETAIL_COLUMNS = ['证券代码', '除息日', '支付日', '除息前净股数', '每股股息', '股息币种',
                  '应计股息_原币', '汇率USD每原币', '应计股息USD', '收付方向', '支付进度', '来源', '备注']


def _text(value):
    return '' if pd.isna(value) else str(value).strip()


def _share_changes(reports, symbols, cutoff):
    """日期是回报解析器已确认的当地市场交易日，数量为实际成交单位。"""
    changes = defaultdict(lambda: defaultdict(Decimal))
    for frame in (reports.stock_trades, reports.adjustment_trades):
        if frame is None or frame.empty:
            continue
        fields = ['证券代码', '日期', '买卖方向', '交易数量']
        for code, trade_day, side, quantity in frame[fields].itertuples(index=False, name=None):
            code = str(code).strip().upper()
            if code not in symbols:
                continue
            trade_day = day(trade_day)
            if trade_day >= cutoff:
                continue
            if side not in {'买入', '卖出'}:
                raise ValueError(f'{trade_day} {code} 股息核对遇到未知成交方向：{side}')
            shares = number(quantity, f'{trade_day} {code}成交数量')
            changes[code][trade_day] += shares if side == '买入' else -shares
    return changes


def dividend_accruals(reports, as_of, events, *, fx_to_usd=None):
    """每股金额按实际交易单位填写（如每ADS）。外币按调用者提供的估值日汇率折USD。

    只返回有应收或应付的事件。支付日仅用于标注进度，股息在除息日计入累计损益一次。
    缺少汇率时仍保留原币应计，调用者汇总美元金额时应将缺失向上传递。
    """
    cutoff = day(as_of)
    if not isinstance(events, pd.DataFrame):
        events = pd.read_csv(events, dtype=str, keep_default_na=False, encoding='utf-8-sig')
    missing = set(EVENT_COLUMNS) - set(events.columns)
    if missing:
        raise ValueError(f'公司行动缺少列：{sorted(missing)}')
    if not events.columns.is_unique:
        raise ValueError('公司行动存在重复列名')
    events = events.copy()
    events['除息日'] = events['除息日'].map(day)
    events = events.loc[events['除息日'].le(cutoff)].copy()
    events['证券代码'] = events['证券代码'].map(_text).str.upper()
    if events['证券代码'].eq('').any():
        raise ValueError('公司行动缺少证券代码')
    duplicates = events.duplicated(['证券代码', '除息日'], keep=False)
    if duplicates.any():
        row = events.loc[duplicates].iloc[0]
        raise ValueError(f'{row["证券代码"]} {row["除息日"]}公司行动重复或冲突，请核对同日股息')
    changes = _share_changes(reports, set(events['证券代码']), cutoff)
    rates = fx_to_usd or {}
    rows = []
    for event in events.to_dict('records'):
        code, ex_day = event['证券代码'], event['除息日']
        label = f'{code} {ex_day}'
        per_share = number(event['每股股息'], label + '每股股息')
        currency = _text(event['股息币种']).upper()
        if not re.fullmatch('[A-Z]{3}', currency):
            raise ValueError(f'{label}股息币种无效：{currency}')
        source = _text(event['来源'])
        if not source:
            raise ValueError(f'{label}缺少公司行动来源')
        pay_day = _text(event['支付日'])
        pay_day = day(event['支付日']) if pay_day else None
        shares = sum((qty for date, qty in changes[code].items() if date < ex_day), Decimal(0))
        if not shares:
            continue
        amount = shares * per_share
        rate = Decimal(1) if currency == 'USD' else rates.get(currency)
        if rate is not None:
            rate = number(rate, f'{cutoff} {currency}兑USD汇率')
        status = '支付日待定' if pay_day is None else ('已到公告支付日' if pay_day <= cutoff else '已除息待支付')
        rows.append({'证券代码':code, '除息日':ex_day, '支付日':pay_day, '除息前净股数':shares,
                     '每股股息':per_share, '股息币种':currency, '应计股息_原币':amount,
                     '汇率USD每原币':rate, '应计股息USD':amount * rate if rate is not None else None,
                     '收付方向':'应收股息' if shares > 0 else '应付空头股息补偿', '支付进度':status,
                     '来源':source, '备注':_text(event.get('备注'))})
    return pd.DataFrame(rows, columns=DETAIL_COLUMNS).sort_values(['除息日','证券代码']).reset_index(drop=True)

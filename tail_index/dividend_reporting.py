"""把已公告的正股应计毛股息与跟踪的交易价差核对到同一估值日。"""
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen
import json

import pandas as pd

from .dividends import EVENT_COLUMNS, dividend_accruals
from .network import https_context
from .reports import day, number
from .storage import atomic_json
from .tracking import _strict_sum


DATA = Path(__file__).with_name('data')


def load_events(root, custom=''):
    """保留历史公司行动，叠加本地及显式提供的公告。哈希对应实际读取的字节。"""
    paths = [DATA / 'dividend_events.csv']
    local = Path(root) / '输入/股息事件.csv'
    if local.is_file():
        paths.append(local)
    if custom:
        paths.append(Path(root) / custom)
    events = {}
    sources = []
    for path in dict.fromkeys(p.resolve() for p in paths):
        raw = path.read_bytes()
        frame = pd.read_csv(BytesIO(raw), dtype=str, encoding='utf-8-sig', keep_default_na=False)
        missing = set(EVENT_COLUMNS) - set(frame)
        if missing:
            raise ValueError(f'{path.name}缺少股息字段：{sorted(missing)}')
        seen = set()
        for record in frame.to_dict('records'):
            code = record['证券代码'].strip().upper()
            ex_day = day(record['除息日'])
            key = (code, ex_day)
            if not code or key in seen:
                raise ValueError(f'{path.name}股息事件代码为空或同表重复：{code}/{ex_day}')
            seen.add(key)
            record.update(证券代码=code, 除息日=ex_day, 股息币种=record['股息币种'].strip().upper())
            for field in ('公告日','支付日'):
                value = record.get(field, '').strip()
                record[field] = day(value) if value else ''
            for field in ('来源','备注'):
                record[field] = record.get(field, '').strip()
            if not record['来源']:
                raise ValueError(f'{path.name} {code}/{ex_day}缺少公司行动来源')
            existing = events.get(key)
            if existing is None:
                events[key] = record
                continue
            for field in ('每股股息','股息币种','支付日'):
                old, new = existing[field], record[field]
                if field == '每股股息':
                    old, new = number(old, field), number(new, field)
                if old and new and old != new:
                    raise ValueError(f'{path.name} {code}/{ex_day}跨表{field}冲突：{old} / {new}')
            for field in ('公告日','支付日'):
                if not existing[field]:
                    existing[field] = record[field]
            for field in ('来源','备注'):
                values = (existing[field] + '；' + record[field]).split('；')
                existing[field] = '；'.join(dict.fromkeys(value for value in values if value))
        sources.append({'类型':'股息公告台账','源文件':path.name,
                        'SHA256':sha256(raw).hexdigest(),'读取状态':f'读取{len(frame)}项，跨表同事件合并'})
    return pd.DataFrame(events.values(), columns=[*EVENT_COLUMNS, '公告日', '备注']), sources


def _ecb_rate(code, date):
    date_iso = pd.Timestamp(date).date().isoformat()
    url = (f'https://data-api.ecb.europa.eu/service/data/EXR/D.{code}+USD.EUR.SP00.A'
           f'?startPeriod={date_iso}&endPeriod={date_iso}&format=csvdata')
    with urlopen(url, context=https_context(), timeout=8) as response:
        frame = pd.read_csv(BytesIO(response.read()), dtype=str)
    same_day = frame.loc[frame['TIME_PERIOD'].eq(date_iso) & frame['CURRENCY_DENOM'].eq('EUR')]
    per_euro = same_day.set_index('CURRENCY', verify_integrity=True)['OBS_VALUE']
    native = Decimal(1) if code == 'EUR' else number(per_euro[code], code)
    return number(per_euro['USD'], 'USD') / native, url


def _dated_rate(root, code, date):
    # 文件覆盖按币种和日期精确匹配，便于在离线电脑使用。
    for path in (Path(root) / '输入/股息汇率.csv', DATA / 'dividend_fx.csv'):
        if not path.is_file():
            continue
        frame = pd.read_csv(path, dtype=str, keep_default_na=False, encoding='utf-8-sig')
        if not {'币种','估值日','USD每原币','来源'}.issubset(frame):
            raise ValueError(f'{path.name}缺少币种、估值日、USD每原币或来源')
        matches = frame.loc[frame['币种'].str.strip().str.upper().eq(code) & frame['估值日'].map(day).eq(date)]
        if len(matches) > 1:
            raise ValueError(f'{path.name}中{code}在{date}有多条汇率')
        if len(matches):
            row = matches.iloc[0]
            if not row['来源'].strip():
                raise ValueError(f'{path.name}中{code}缺少汇率来源')
            return number(row['USD每原币'], code), row['来源']
    cache = Path(root) / '缓存/汇率' / f'股息_{code}USD_{date}.json'
    if cache.is_file():
        record = json.loads(cache.read_text(encoding='utf-8'))
        if record['估值日'] != date or record['币种'] != code or not record['来源']:
            raise ValueError(f'{cache.name}汇率日期、币种或来源不符')
        return number(record['USD每原币'], code), record['来源']
    try:
        rate, source = _ecb_rate(code, date)
    except (OSError, ValueError, KeyError, ArithmeticError) as error:
        return None, f'缺少{date} {code}/USD；可补入 输入/股息汇率.csv。{error}'
    atomic_json(cache, {'估值日':date, '币种':code, 'USD每原币':str(rate), '来源':source})
    return rate, source


def add_dividends(root, tables, reports, as_of, *, custom='', fx=None):
    events, sources = load_events(root, custom)
    detail = dividend_accruals(reports, as_of, events, fx_to_usd=fx)
    detail['折算依据'] = detail['股息币种'].map(lambda c: '原币USD' if c == 'USD' else '跟踪估值日汇率')
    missing = detail['汇率USD每原币'].isna()
    for code in detail.loc[missing, '股息币种'].unique():
        rate, source = _dated_rate(root, code, as_of)
        mask = detail['股息币种'].eq(code)
        detail.loc[mask, '折算依据'] = source
        if rate is not None:
            detail.loc[mask, '汇率USD每原币'] = rate
            detail.loc[mask, '应计股息USD'] = detail.loc[mask, '应计股息_原币'].map(lambda v: v * rate)

    pnl = tables['损益汇总'].set_index('项目')['累计盈亏USD']
    credit = _strict_sum(detail.loc[detail['除息前净股数'].gt(0), '应计股息USD'])
    debit = _strict_sum(detail.loc[detail['除息前净股数'].lt(0), '应计股息USD'])
    net = _strict_sum([credit, debit])
    scope = '按已登记公告毛额，待券商流水核销'
    if day(as_of) > '20261201':
        scope += '；内置公告核对至2026-12-01，此后需核对补充事件'
    if detail['汇率USD每原币'].isna().any():
        scope += '；缺估值日汇率'
    if '缺失估值汇率' in tables:
        scope += '；缺同日HKD/USD，跨币种合计留空，原币见各币种损益'
    if ('缺失指数收盘' in tables and not tables['缺失指数收盘'].empty) or (
            '缺失指数收盘' not in tables and pd.isna(pnl['业务合计'])):
        scope += '；缺官方指数点位'
    rows = [
        ('含股息业务盈利（税费前估算）', _strict_sum([pnl['业务合计'], net]), scope),
        ('调整前含股息盈利', _strict_sum([pnl['已归属业务小计'], net]), '原归属交易价差加全业务已登记股息，股息按证券核对'),
        ('独立对冲调整', pnl['独立对冲调整'], '独立调整成交现金流加剩余股票市值'),
        ('组合迁移', pnl['组合迁移'], '配平迁移的卖出金额减买入金额'),
        ('交易价差合计', pnl['业务合计'], '实际正股盈亏减客户指数盈亏，已含上面两项调整'),
        ('应收正股股息', credit, '除息前实际多头股数乘每单位毛股息'),
        ('应付空头股息补偿', debit, '除息前实际空头股数乘每单位毛股息'),
    ]
    tables['业务盈利'] = pd.DataFrame(rows, columns=['项目','金额USD','说明'])
    tables['业务盈利'].insert(0, '估值日', pd.Timestamp(as_of))
    tables['正股股息明细'] = detail
    tables['来源文件'] = pd.concat([tables['来源文件'], pd.DataFrame(sources)], ignore_index=True)

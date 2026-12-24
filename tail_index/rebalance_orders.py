"""根据已核对的目标组合持仓生成收盘调仓导入文件。"""
from datetime import datetime, timezone
from hashlib import sha256 as text_digest
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import re

import pandas as pd

from .adjustments import export_adjustment_template, integer, plan_adjustments
from .order_template import normalize_template_market
from .quota import GAMS_MARKETS
from .reports import day, rows, sha256
from .symbols import us_trade_symbol


def _now():
    return datetime.now(timezone.utc)


def _time_check(trade_day, cutoff):
    now = pd.Timestamp(_now()).tz_convert('America/New_York')
    if now.strftime('%Y%m%d') != trade_day or now.weekday() >= 5:
        return '真实纽约日期不在本次交易日内，仅保留预览'
    if cutoff.tz_convert('America/New_York').strftime('%Y%m%d') != trade_day or now >= cutoff:
        return '已到提交截止时间或截止日不符，仅保留预览'
    return ''


def _read_positions(path, portfolio, trade_day, scope):
    before = sha256(path)
    positions = rows(path, required_columns={'日期','组合编号','证券代码','交易市场','证券类别','当前数量'})
    holdings = {}
    identities = {}
    found = False
    for _, row in positions:
        raw_venue = str(row['交易市场']).strip()
        if GAMS_MARKETS.get(raw_venue) != 'US':
            continue
        account = str(row['组合编号']).strip().removesuffix('.0')
        if account == portfolio:
            if day(row['日期']) != trade_day:
                raise ValueError(f'组合{portfolio}系统持仓日期与{trade_day}不一致')
            found = True
        symbol = us_trade_symbol(str(row['证券代码']).strip().upper())
        if symbol not in scope or day(row['日期']) != trade_day:
            continue
        venue = normalize_template_market(symbol, raw_venue)
        identities.setdefault(symbol, set()).add((venue, str(row['证券类别']).strip()))
        if account == portfolio:
            if symbol in holdings:
                raise ValueError(f'{portfolio}有重复的{symbol}账户持仓，请先核对')
            holdings[symbol] = integer(row['当前数量'], symbol + '系统持仓')
    if not found:
        raise ValueError(f'系统持仓没有目标组合{portfolio}的当日美股记录')
    if before != sha256(path):
        raise ValueError('系统持仓在读取期间已变化，请重新核对')
    return holdings, identities


def _publish(root, output, trade_day, portfolio, orders, cutoff, indices):
    """同日同指数在本机只能导出一次，即使修改股数、组合、输出目录或来源版本。"""
    batch = text_digest(','.join(indices).encode()).hexdigest()[:10]
    stem = f'MOC调仓_{portfolio}_{trade_day}_{batch}'
    registry = root/'缓存'/'MOC导出记录'
    path = output/(stem+'.xlsx')
    output.mkdir(parents=True, exist_ok=True)
    registry.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temp:
        staged = Path(temp)/path.name
        export_adjustment_template(orders, staged, root/'输入/境外委托导入模板.xlsx', price_type='MOC')
        late = _time_check(trade_day, cutoff)
        if late:
            return None, late
        claimed = []
        try:
            for code in indices:
                record = registry/f'{trade_day}_US_{code}.txt'
                try:
                    lock = record.open('x', encoding='utf-8')
                except FileExistsError as error:
                    raise ValueError(f'{trade_day} {code}已有导出记录，请核对原文件及系统委托') from error
                claimed.append(record)
                with lock:
                    lock.write(str(path.resolve()))
            if os.name == 'nt':
                os.rename(staged, path)  # Windows rename 拒绝覆盖同名文件。
            else:
                os.link(staged, path)
        except Exception:
            for record in claimed:
                record.unlink(missing_ok=True)
            raise
    return path, ''


def export_rebalance_orders(root, as_of, suggestions, *, position_file, cutoff_at,
                            portfolio='600180', orders_checked=False, output_dir='', allow_estimated=False):
    """返回 (导入文件或None, 逐证券导出核对)。cutoff_at 为当日券商实际截止时间。"""
    root, trade_day, portfolio = Path(root), day(as_of), str(portfolio).strip()
    audit = suggestions.copy().reset_index(drop=True)
    audit['导出状态'] = '仅预览'
    audit['导出说明'] = ''
    audit['组合编号'] = portfolio
    if audit.empty:
        return None, audit
    if not re.fullmatch(r'[0-9]+', portfolio):
        raise ValueError('目标组合编号必须为数字')
    if orders_checked is not True:
        audit['导出说明'] = '需确认整批由本组合承接，所有券商均无本批成交或挂单，并核对当前持仓'
        return None, audit
    cutoff = pd.Timestamp(cutoff_at)
    if pd.isna(cutoff) or cutoff.tzinfo is None:
        raise ValueError('导出需要当日券商实际截止时间，并注明时区')
    block = _time_check(trade_day, cutoff)
    if block:
        audit['导出说明'] = block
        return None, audit
    if audit.duplicated(['市场','证券代码']).any():
        raise ValueError('MOC调整汇总存在重复证券，须先合并同市场同证券建议')
    accepted = audit['状态'].eq('正式')
    if allow_estimated is True:
        accepted |= audit['状态'].eq('预估')
    candidate = accepted & audit['市场'].eq('US')
    actionable = candidate & audit['建议净调整股数'].notna() & audit['建议净调整股数'].ne(0)
    audit.loc[~accepted, '导出说明'] = '本次未获准采用该状态的建议'
    audit.loc[~audit['市场'].eq('US'), '导出说明'] = '仅已核实收盘竞价资格的上市美股可导出'
    audit.loc[candidate & ~actionable, '导出说明'] = '无已确认的非零调整'
    if (~candidate | audit['建议净调整股数'].isna()).any():
        audit.loc[actionable,'导出说明'] = '同批含不可用建议，整批仅预览'
        return None, audit
    if not actionable.any():
        return None, audit
    if not position_file:
        audit.loc[actionable,'导出说明'] = '缺少当日系统组合持仓文件'
        return None, audit
    source = root/Path(position_file)
    holdings, identities = _read_positions(source, portfolio, trade_day, set(audit.loc[actionable, '证券代码']))
    eligible, current, markets = {}, {}, {}
    audit['系统持仓股数'] = pd.Series([None]*len(audit), dtype=object)
    selected = []
    indices = set()
    now = pd.Timestamp(_now())
    for i, row in audit.loc[actionable].iterrows():
        symbol = row['证券代码']
        index_list = str(row.get('涉及指数', '')).strip().upper().split(',')
        if not all(re.fullmatch(r'[A-Z0-9][A-Z0-9.-]*', c) for c in index_list) or pd.isna(row.get('涉及指数')):
            audit.at[i,'导出说明'] = '缺少可识别的变更指数代码'
            continue
        digest = str(row.get('SHA256', ''))
        source = row.get('来源')
        if pd.isna(source) or not str(source).strip() or not re.fullmatch('[0-9A-Fa-f]{64}', digest):
            audit.at[i,'导出说明'] = '缺少可核验的变更材料版本'
            continue
        available_at = pd.to_datetime(row.get('可用时间'), errors='coerce')
        if pd.isna(available_at) or available_at.tzinfo is None or available_at > now or available_at >= cutoff:
            audit.at[i,'导出说明'] = '当前或截止前无法确认已取得该版本'
            continue
        identity = identities.get(symbol, set())
        if len(identity) != 1:
            audit.at[i, '导出说明'] = '当日系统持仓缺少唯一的交易市场和资产类别记录'
            continue
        venue, asset = next(iter(identity))
        expected = row.get('清单交易市场')
        if pd.notna(expected) and expected and venue != expected:
            audit.at[i, '导出说明'] = '清单与当日系统持仓交易市场冲突'
            continue
        if venue not in {'纽交所','纳斯达克'} or asset not in {'股票','存托凭证','单市场ETF','跨市场ETF'}:
            audit.at[i, '导出说明'] = f'无法核实{venue}/{asset}的收盘竞价资格'
            continue
        actual = holdings.get(symbol, 0)
        audit.at[i, '系统持仓股数'] = actual
        current[symbol], markets[symbol] = actual, venue
        eligible[symbol] = actual + integer(row['建议净调整股数'], symbol + '调仓净股数')
        selected.append(i)
        indices.update(index_list)
    if len(selected) != int(actionable.sum()):
        audit.loc[selected,'导出说明'] = '同批存在未核实的变更或证券，整批仅预览'
        return None, audit
    _, orders = plan_adjustments(eligible, current, markets)
    output = root/Path(output_dir or '输出')
    path, reason = _publish(root, output, trade_day, portfolio, orders, cutoff, sorted(indices))
    audit.loc[selected, '导出状态'] = '已生成' if path else '仅预览'
    audit.loc[selected, '导出说明'] = '按目标组合持仓拆分平多与沽空' if path else reason
    if path:
        estimated = audit['导出状态'].eq('已生成') & audit['状态'].eq('预估')
        audit.loc[estimated, '导出说明'] = '按预估股数导出，收盘后核对正式清单'
    return path, audit

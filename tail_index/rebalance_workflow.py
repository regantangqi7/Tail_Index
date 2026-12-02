"""收盘调仓使用当时可得的指数份数和预告资料，可独立于库存导出表运行。"""
from datetime import timedelta
from pathlib import Path

import pandas as pd

from .dividend_reporting import load_events
from .rebalance import preview_rebalance
from .reports import day


def _pending_dividends(events, stocks, date, knowledge_day):
    if '公告日' not in events:
        return pd.DataFrame([{'说明':'事件文件无公告日，无法作事前股息提醒。'}])
    if not {'证券代码','除息日','股息币种','每股股息','来源'}.issubset(events):
        raise ValueError('股息预告缺少公司行动的必要字段')
    end = (pd.Timestamp(date) + pd.Timedelta(days=7)).strftime('%Y%m%d')
    ex_dates = events['除息日'].map(day)
    # 只有公告日期时，从次日开始展示，避免在实际发布时间之前看到公告。
    public_dates = events['公告日'].map(lambda s: day(s) if s.strip() else '')
    known = public_dates.ne('') & public_dates.lt(knowledge_day)
    mask = known & ex_dates.between(date,end)
    if stocks is not None:
        mask &= events['证券代码'].isin(stocks)
    selected = events.loc[mask].copy()
    selected['说明'] = ('与前期股票持仓匹配' if stocks is not None else '仅有盘中指数份数，公告未匹配实际股票') + '；请核对指数实施安排和新每份股数'
    return selected


def run(root, trade_date, cutoff_at, *, market='US', review_file='', received_at=None,
        decision_at=None, report_dir='', units_file='', refresh_web=False, dividend_file='',
        lots=None, export_import=False, position_file='', portfolio='600180',
        orders_checked=False, allow_estimated=False, output_dir=''):
    from .api import finish, reports, required, resolve
    from .holdings import build_holdings
    from .website import update_website
    root = Path(root)
    date = day(required(trade_date,'调仓收盘日 TRADE_DATE'))
    required(cutoff_at,'本交易日券商实际截止时间 CUTOFF_AT')
    if market not in {'US','HK'}:
        raise ValueError('选择 US 或 HK 市场')
    zone = 'America/New_York' if market=='US' else 'Asia/Hong_Kong'
    replay = decision_at is not None and str(decision_at).strip() != ''
    now = pd.Timestamp.now(tz='UTC')
    cutoff = pd.Timestamp(cutoff_at)
    if cutoff.tzinfo is None or cutoff.tz_convert(zone).strftime('%Y%m%d')!=date:
        raise ValueError('截止时点应带UTC偏移，并位于指定市场调仓日')
    if refresh_web:
        if replay or now.tz_convert(zone).strftime('%Y%m%d')!=date or now>=cutoff:
            raise ValueError('实时刷新只用于当日截止前；历史回放请关闭 REFRESH_WEB')
        update_website(date,root/'缓存/网站')
        now = pd.Timestamp.now(tz='UTC')
    decision = pd.Timestamp(decision_at) if replay else now
    if decision.tzinfo is None or decision>now:
        raise ValueError('决策时点须有时区且不得晚于当前时间')
    base_date = min(pd.Timestamp(date).date(),decision.tz_convert(zone).date()) - timedelta(days=1)
    ledger = None
    if not units_file:
        # 当日正式指数回报缺少盘中发布时间，只取前一日以前的业务流水。
        ledger = build_holdings(reports(root,day(base_date),report_dir))
    source = '前一日及以前正式回报，盘中新增、平仓须另行核对'
    frozen_time = base_date.isoformat()
    if units_file:
        path = resolve(root,units_file,units_file)
        from hashlib import sha256
        from io import BytesIO
        raw = path.read_bytes()
        positions = pd.read_csv(BytesIO(raw), dtype=str, keep_default_na=False, encoding='utf-8-sig')
        if positions.empty or not {'指数代码','指数份数','冻结时间'}.issubset(positions):
            raise ValueError('盘中份数CSV需要指数代码、指数份数、冻结时间（含时区），每个指数一行净份数')
        positions['指数代码'] = positions['指数代码'].str.strip().str.upper()
        if positions['指数代码'].duplicated().any() or positions['冻结时间'].nunique()!=1:
            raise ValueError('请提供同一冻结时点的份数，每个指数一行')
        stamp = pd.Timestamp(positions['冻结时间'].iat[0])
        if stamp.tzinfo is None or stamp>decision or stamp.tz_convert(zone).strftime('%Y%m%d')!=date:
            raise ValueError('份数冻结时间须在市场调仓日、决策时点之前，且带时区')
        source, frozen_time = path.name, stamp.isoformat()
    else:
        positions = ledger['客户指数持仓']
    tables = preview_rebalance(positions,trade_date=date,cutoff_at=cutoff,decision_at=decision,market=market,
                               review_file=resolve(root,review_file,review_file) if review_file else None,
                               received_at=received_at or None,website_dir=root/'缓存/网站',lots=lots)
    tables['冻结指数份数'] = positions[['指数代码','指数份数']].copy()
    if '客户名称' in positions:
        tables['冻结指数份数']['客户名称'] = positions['客户名称']
    symbols = None
    if ledger is not None:
        stocks = ledger['汇总股票持仓']
        currency = stocks['币种'] if '币种' in stocks else pd.Series('USD', index=stocks.index)
        symbols = set(stocks.loc[stocks['证券数量'].ne(0) & currency.eq('HKD' if market=='HK' else 'USD'),'证券代码'])
    tables['近期股息提醒'] = _pending_dividends(load_events(root,dividend_file)[0],symbols,date,
                                              min(decision,cutoff).tz_convert(zone).strftime('%Y%m%d'))
    summary = tables['MOC调整汇总']
    info = {'收盘日':date,'市场':market,'模式':'历史回放' if replay else '实时检查',
            '决策时点':decision.isoformat(),'券商截止':cutoff.isoformat(),'份数依据':source,
            '份数截止':frozen_time,'正式变更证券数':int(summary['状态'].eq('正式').sum()),
            '预估变更证券数':int(summary['状态'].eq('预估').sum()),'导入状态':'仅预览'}
    order_path = None
    if export_import:
        if replay:
            info['导入状态'] = '历史回放，仅预览'
        elif not orders_checked:
            info['导入状态'] = '请核对份数和仓位，并确认本批由本组合承接，所有券商均无本批成交或挂单'
        elif not position_file:
            info['导入状态'] = '缺当日目标组合系统持仓，仅预览'
        else:
            from .rebalance_orders import export_rebalance_orders
            order_path, audit = export_rebalance_orders(root,date,summary,position_file=resolve(root,position_file,position_file),
                portfolio=portfolio,orders_checked=orders_checked,allow_estimated=allow_estimated,
                cutoff_at=cutoff,output_dir=resolve(root,output_dir,'输出'))
            tables['导入核对'] = audit
            info['导入状态'] = '已生成MOC导入文件' if order_path is not None else '仅预览，原因见导入核对'
    if units_file:
        info['份数文件SHA256']=sha256(raw).hexdigest()
    result = finish(root, f'收盘调仓_{market}_{date}',{'收盘调仓':pd.DataFrame([info]),**tables},
                    '变更量按冻结指数份数乘新旧每份股数之差；已登记股息、网站目录和动态预测仅用于关注或估算。'
                    '导入时选择目标组合，成交回报备注填写“定制化指数对冲调整”；下一期库存按实际成交核对。',output_dir)
    if order_path is not None:
        result.files.append(order_path)
    return result

"""按收盘下单前可见的资料，计算成分变更对股票数量的增量。"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

import pandas as pd

from .adjustments import integer
from .indexdata import date_key
from .quota import security_market_group
from .symbols import component_symbol
from .tencent import US_MARKETS
from .website import WebsiteSnapshot


CHANGE = ['指数代码','证券代码','调仓收盘日','调整前每份股数','调整后每份股数','状态']
DETAIL = ['指数代码','证券代码','市场','清单交易市场','冻结指数份数','调整前每份股数','调整后每份股数',
          '理论净变动股数','状态','来源','可用时间','SHA256']
SUMMARY = ['市场','证券代码','清单交易市场','状态','理论净变动股数','每手股数','建议净调整股数','建议方向','建议股数','说明',
           '涉及指数','来源','可用时间','SHA256']
NOTICE = ['指数代码','状态','来源','可用时间','文件标记日','说明']
EXCHANGES = {suffix:name for suffixes,name in US_MARKETS.values() for suffix in suffixes}
EXCHANGES['HK'] = '港交所'


def _instant(value, label):
    result = pd.Timestamp(value)
    if pd.isna(result) or result.tzinfo is None:
        raise ValueError(f'{label}需填写有时区的日期时间（含UTC偏移）')
    return result


def _day(value):
    if hasattr(value,'strftime'):
        return value.strftime('%Y%m%d')
    return date_key(value)


def _shares(value, label):
    try:
        number = Decimal(str(value))
    except (ValueError,InvalidOperation):
        number = Decimal('NaN')
    if not number.is_finite() or number < 0:
        raise ValueError(f'{label}应为非负有限股数；调入或调出的一侧请明确填0')
    return number


def _directory_notices(folder, decision, codes, trade_day, zone):
    # 不能以清单营业日、文件名日期或服务器mtime证明当时可见。
    eligible,notes = [],[]
    errors = (OSError, BadZipFile, ValueError, TypeError, KeyError)
    for path in Path(folder).glob('????????.zip'):
        if not re.fullmatch(r'\d{8}',path.stem):
            continue
        try:
            with ZipFile(path) as archive:
                manifest = json.loads(archive.read('manifest.json'))
            captured = _instant(manifest['fetched_at'],'网站快照抓取时间')
            if 'supplemented_at' in manifest:
                captured = max(captured,_instant(manifest['supplemented_at'],'补充清单时间'))
            digest = manifest['directory_sha256']
        except errors as exc:
            notes.append({'状态':'缓存不可核验','来源':path.name,'说明':str(exc)})
            continue
        if captured <= decision:
            eligible.append((captured,path,digest))
    for captured,path,digest in sorted(eligible,reverse=True):
        try:
            snapshot = WebsiteSnapshot(path,path.stem)
            if snapshot.manifest['directory_sha256']!=digest:
                raise ValueError('缓存目录在读取期间已更新，需重跑核对。')
            break
        except errors as exc:
            notes.append({'状态':'缓存不可核验','来源':path.name,'说明':str(exc)})
    else:
        return notes+[{'状态':'缺少当时资料','说明':'决策时点之前没有可核验抓取时间的网站缓存。'}]
    previous_paths = None
    if captured.tz_convert(zone).strftime('%Y%m%d')==trade_day:
        for previous_time,previous,previous_digest in sorted(eligible,reverse=True):
            if previous_time.tz_convert(zone).strftime('%Y%m%d')>=trade_day:
                continue
            try:
                previous_snapshot = WebsiteSnapshot(previous,previous.stem)
                if previous_snapshot.manifest['directory_sha256']!=previous_digest:
                    continue
                previous_paths = {i['path'] for i in previous_snapshot.directory['files']}
                break
            except errors:
                continue
    alerts = []
    for item in snapshot.directory['files']:
        code = item['name'].partition('_')[0]
        if code not in codes or not isinstance(item['date'],str):
            continue
        note = {'指数代码':code,'来源':item['path'],'可用时间':captured.isoformat(),'文件标记日':item['date']}
        if '/指数成分股调整预警/' in item['dir']+'/':
            first_seen_today = previous_paths is not None and item['path'] not in previous_paths
            if item['date']<trade_day and not first_seen_today:
                continue
            note.update(状态='网站预警目录',说明='目录记录，需核实公告实施收盘日和新旧每份股数。')
            issue = snapshot.manifest.get('notice_errors',{}).get(item['path'])
            if issue:
                note['说明'] += '正文不可用：'+issue
            if item['path'] in snapshot.records:
                try:
                    content = snapshot.read(item).decode('utf-8-sig')
                    excerpt = ' '.join(content.split())[:500]
                    note.update(状态='网站预警正文',说明=excerpt)
                except errors as exc:
                    note['说明'] += f'正文不可核验：{exc}'
        elif item['dir'].endswith('/指数计算清单') and item['date']>trade_day:
            cached = item['path'] in snapshot.records
            note.update(状态='后续日期清单',说明=('本次快照含清单文件。' if cached else '快照目录已列出，未缓存正文。')
                        +'需核实对应的收盘实施日；清单营业日不能直接当作调仓日。')
        else:
            continue
        alerts.append(note)
    if not alerts:
        alerts.append({'状态':'目录无匹配','可用时间':captured.isoformat(),'来源':path.name,
                       '说明':'截至该次抓取，未发现当日新增或标记当日及以后的持仓预警、后续清单。'})
    return notes+alerts


def _changes(path, day):
    """输入只读取一次；Q4文件中的年度日期为收盘预测，不能升级为最终股数。"""
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if path.suffix.lower()=='.csv':
        frame = pd.read_csv(BytesIO(raw),dtype=str,encoding='utf-8-sig',keep_default_na=False)
        missing = set(CHANGE)-set(frame)
        if missing:
            if any('权重' in k or 'weight' in k.lower() for k in frame.columns):
                return None,'仅有权重或缺少每份股数，仅供关注。',digest
            raise ValueError(f'变更CSV缺少字段：{sorted(missing)}')
        subset = frame.loc[frame['调仓收盘日'].map(_day).eq(day),CHANGE].copy()
    elif path.suffix.lower()=='.xlsx':
        frame = pd.read_excel(BytesIO(raw),dtype=object)
        expected = 'number_of_shares_in_index_'+day+'E'
        if expected not in frame:
            candidates = [k for k in frame if re.fullmatch(r'number_of_shares_in_index_\d{8}E',str(k))]
            reason = ('预测日期与指定收盘日不符。' if candidates else '仅有权重或缺少带日期的预测每份股数，仅供关注。')
            return None,reason,digest
        required = {'index_msci_code','index_bbg_ticker','security_ticker','number_of_shares_per_index'}
        if not required.issubset(frame):
            raise ValueError(f'动态审核文件缺少字段：{sorted(required-set(frame))}')
        # 同表下半部也有指数名和预测除数，但不属于证券明细。
        subset = frame.loc[frame['index_msci_code'].notna()].rename(columns={
            'index_bbg_ticker':'指数代码','security_ticker':'证券代码',
            'number_of_shares_per_index':'调整前每份股数',expected:'调整后每份股数'}).copy()
        subset['状态'] = '预估'
        subset['调仓收盘日'] = day
    else:
        raise ValueError('变更预案支持IndexReviewChangeDynamic的XLSX或带新旧每份股数的CSV。')
    return subset,'',digest


def _net_suggestions(detail, lots):
    rows = []
    for (market,code),group in detail.groupby(['市场','证券代码'],sort=True):
        exchanges = set(group['清单交易市场'])-{''}
        if len(exchanges)>1:
            raise ValueError(f'{code}在变更预案中的清单交易市场冲突')
        venue = next(iter(exchanges),'')
        delta = sum(group['理论净变动股数'],Decimal(0))
        if not delta:
            continue
        estimated = group['状态'].eq('预估').any()
        status = '预估' if estimated else '正式'
        reason = '动态预案随收盘价格变化，仅供预估。' if estimated else '确认收盘实施的变更量；核对已有委托及成交后使用。'
        lot = 1
        if market=='HK':
            value = lots.get(code)
            lot = integer(value,code+'每手股数') if value is not None else None
            if lot is not None and lot<=0:
                raise ValueError(f'{code}每手股数必须为正数')
        if venue=='粉单市场' or lot is None:
            status = '待确认'
            reason = '请核实粉单证券的收盘执行方式。' if venue=='粉单市场' else '待补充已核验的港股每手股数。'
            qty = None
        elif market=='HK':
            qty = int(delta / lot)*int(lot)
        else:
            qty = int(delta.to_integral_value(rounding=ROUND_HALF_UP))
        side = ('待确认' if qty is None else '买入' if qty>0 else '卖出' if qty<0 else '无需调整')
        source = group.iloc[0]
        rows.append([market,code,venue,status,delta,lot,qty,side,abs(qty) if qty is not None else None,
                     reason,','.join(sorted(set(group['指数代码']))),source['来源'],source['可用时间'],source['SHA256']])
    return pd.DataFrame(rows,columns=SUMMARY)


def preview_rebalance(positions, *, trade_date, cutoff_at, decision_at, market='US',
                      review_file=None, received_at=None, website_dir=None, lots=None):
    """positions为调用方冻结的各指数有符号份数。交易日、截止时间按交易市场当地时区核对。"""
    day = _day(trade_date)
    zones = {'US':'America/New_York','HK':'Asia/Hong_Kong'}
    if market not in zones:
        raise ValueError('收盘调仓市场支持US和HK')
    decision = _instant(decision_at,'决策时点')
    cutoff = _instant(cutoff_at,'实际下单截止时间')
    local_cutoff = cutoff.tz_convert(zones[market])
    if local_cutoff.strftime('%Y%m%d')!=day or local_cutoff.weekday()>4:
        raise ValueError('下单截止时间须属于指定市场的调仓收盘交易日')
    if not {'指数代码','指数份数'}.issubset(positions):
        raise ValueError('冻结持仓需包含指数代码及指数份数')
    units = {}
    for code,n in positions[['指数代码','指数份数']].itertuples(index=False,name=None):
        if pd.isna(code) or not str(code).strip():
            raise ValueError('冻结持仓指数代码为空')
        code = str(code).strip().upper()
        units[code] = units.get(code,Decimal(0))+integer(n,code+'指数份数')
    active = {code:n for code,n in units.items() if n}
    notices = _directory_notices(website_dir,min(decision,cutoff),active,day,zones[market]) if website_dir else []
    detail = []
    def result():
        details = pd.DataFrame(detail,columns=DETAIL)
        return {'变更预告':pd.DataFrame(notices,columns=NOTICE),'MOC测算明细':details,
                'MOC调整汇总':_net_suggestions(details,lots or {})}

    if decision>=cutoff:
        notices.append({'状态':'已截止','说明':'决策时点已到经纪商下单截止，本次仅查看预告。'})
        return result()
    if not review_file:
        notices.append({'状态':'待变更文件','说明':'尚未提供含每份股数与实施日的供应商预案或正式通知。'})
        return result()
    received = _instant(received_at,'实际收到预案时间') if received_at is not None else None
    path = Path(review_file)
    if received is None or received>decision:
        notices.append({'状态':'时点待核','来源':path.name,'说明':'截至决策时点没有该版本已收件的依据。'})
        return result()
    frame,reason,digest = _changes(path,day)
    notice = {'来源':path.name,'可用时间':received.isoformat(),'文件标记日':day}
    if frame is None:
        notices.append({**notice,'状态':'仅供关注','说明':reason})
        return result()
    seen = set()
    for _,r in frame.iterrows():
        code = str(r['指数代码']).strip().upper()
        if code not in active:
            continue
        ticker = str(r['证券代码']).strip()
        group = security_market_group(ticker)
        if group!=market:
            continue
        symbol=component_symbol(ticker)
        exchange=ticker.split()[1]
        if group=='HK':
            if not re.fullmatch(r'\d{1,5}',symbol):
                raise ValueError(f'港股代码无效：{ticker}')
            symbol=symbol.zfill(5)
        key=(code,symbol)
        if key in seen:
            raise ValueError(f'调仓预案指数与成分重复：{code}/{symbol}')
        seen.add(key)
        status=str(r['状态']).strip()
        if status not in {'正式','预估'}:
            raise ValueError(f'{code}/{symbol}状态须为正式或预估')
        old=_shares(r['调整前每份股数'],code+'/'+symbol+'调整前每份股数')
        new=_shares(r['调整后每份股数'],code+'/'+symbol+'调整后每份股数')
        if 'change_in_number_of_shares_per_index' in r and pd.notna(r['change_in_number_of_shares_per_index']):
            stated=Decimal(str(r['change_in_number_of_shares_per_index']))
            if not stated.is_finite() or abs(new-old-stated)>Decimal('0.00000001'):
                raise ValueError(f'{code}/{symbol}新旧每份股数与公布变动量不一致')
        if old!=new:
            detail.append([code,symbol,market,EXCHANGES.get(exchange,''),active[code],old,new,
                           (new-old)*active[code],status,path.name,received.isoformat(),digest])
    notices.append({**notice,'状态':'已核对','说明':f'与冻结持仓和收盘日匹配的成分变更共{len(detail)}行。'})
    return result()

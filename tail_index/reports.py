"""配套原始成交回报读取；不读取原单、行情或旧库存文件。"""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from openpyxl import load_workbook
from .symbols import us_trade_symbol

INDEX_COLUMNS = ['日期','客户名称','指数名称','指数代码','买卖方向','交易份数','交易金额','指数点位','指数流水编号']
STOCK_COLUMNS = ['日期','客户名称','指数名称','指数代码','证券代码','买卖方向','交易数量','交易均价','交易金额','股票流水编号','指数流水编号']
SWAP_REQUIRED={'代码','证券简称','交易方向','数量','成交均价','成交金额','交易对手'}
RAW_REQUIRED={'业务日期','委托序号','委托类型','证券代码','交易市场','委托方向','委托数量','成交数量','成交金额','备注','币种'}
DAY_SWAP_FIELDS={'证券代码':'代码','证券名称':'证券简称','交易方向':'交易方向','成交数量':'数量',
                 '成交均价':'成交均价','成交金额':'成交金额','对手方':'交易对手'}
NATIVE_CURRENCIES={'USD','HKD'}
CURRENCY_FIELDS=('币种','成交币种','结算币种','货币','货币代码','Currency')
DIRECTIONS={'买入':'买入','卖出':'卖出','买入开仓':'买入','卖出平仓':'卖出',
            '买入平仓':'买入','卖出开仓':'卖出'}



@dataclass
class Reports:
    index_trades: pd.DataFrame
    stock_trades: pd.DataFrame
    checks: pd.DataFrame
    sources: pd.DataFrame
    raw_checks: pd.DataFrame = None
    adjustment_trades: pd.DataFrame = None


def number(value, label):
    try:
        result = Decimal(str(value).replace(',', '').strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f'{label}缺少有效数值；公式请在Excel重新计算并保存') from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f'{label}必须为有限正数')
    return result


def day(value):
    if isinstance(value, (datetime, date)):
        return value.strftime('%Y%m%d')
    text = str(value).strip().replace('-', '')
    if text.endswith('.0'): text = text[:-2]
    if not re.fullmatch(r'\d{8}', text):
        raise ValueError(f'日期应为YYYYMMDD或YYYY-MM-DD：{value}')
    return datetime.strptime(text, '%Y%m%d').strftime('%Y%m%d')


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_match_confirmations(root):
    path = Path(root) / '输入/回报配对确认.json'
    if not path.is_file():
        return {}, []
    raw = path.read_bytes()
    records = json.loads(raw.decode('utf-8-sig'))
    confirmations = {}
    for record in records:
        key = record['互换源文件'], int(record['互换源行'])
        if key in confirmations:
            raise ValueError(f'重复的回报配对确认：{key}')
        confirmations[key] = record
    return confirmations, [{'类型':'人工确认回报配对','源文件':path.name,'SHA256':hashlib.sha256(raw).hexdigest(),
                            '读取状态':f'仅对明确确认且文件、行和数量金额均一致的{len(confirmations)}笔有效'}]


def confirmed_swap(row, confirmations):
    key = row['源文件'], row['源行']
    record = confirmations.get(key)
    if record is None:
        return row
    label = f'{key[0]}!{key[1]}'
    if (str(row['代码']).strip().upper().removesuffix(' INDEX') != record['指数代码']
            or str(row['交易对手']).strip() != record['交易对手']
            or row['币种'] != record['币种'] or row['交易方向'] != record['方向']
            or number(row['数量'], label) != number(record['份数'], label)
            or abs(number(row['成交金额'], label) - number(record['互换金额'], label)) > Decimal('.000001')):
        raise ValueError(f'{label}正式回报已变化，与人工配对确认不一致')
    return dict(row, 已确认股票金额=number(record['股票金额'], label))


def rows(path, sheet=None, *, required_columns=None):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet is None and len(book.sheetnames) != 1:
            raise ValueError(f'{path.name}股票回报必须只有一个数据工作表')
        if sheet is not None and sheet not in book.sheetnames:
            raise ValueError(f'{path.name}缺少{sheet}工作表')
        selected = book[sheet] if sheet else book.active
        # 部分交易系统导出的dimension固定为A1，实际数据须按XML读取。
        selected.reset_dimensions()
        raw = list(selected.values)
        if not raw: raise ValueError(f'{path.name}为空文件')
        header = [str(v).strip() if v is not None else '' for v in raw[0]]
        if required_columns and not set(required_columns).issubset(header):
            raise ValueError(f'{path.name}缺少必要字段：{sorted(set(required_columns)-set(header))}')
        if len(set(v for v in header if v)) != len([v for v in header if v]):
            raise ValueError(f'{path.name}存在重复列名')
        return [(n, dict(zip(header, row))) for n, row in enumerate(raw[1:], 2)
                if any(v is not None for v in row)]
    finally:
        book.close()


def swap_file_kind(path):
    """按正式工作表区分日间、隔夜，不把同日两个回报当成不同版本。"""
    book=load_workbook(path,read_only=True,data_only=True)
    try:
        sessions={'互换':'隔夜成交回报','日间互换':'跨境收益互换成交回报'}
        matches=[kind for kind,sheet in sessions.items() if sheet in book.sheetnames]
        if len(matches)!=1:
            raise ValueError(f'{path.name}缺少唯一正式日间/隔夜成交工作表')
        if '隔夜' in path.stem and matches[0]!='互换':
            raise ValueError(f'{path.name}文件名与日间/隔夜工作表不符')
        return matches[0]
    finally:
        book.close()


def swap_currency(row,label,*,allowed_currencies=NATIVE_CURRENCIES,require_explicit=False):
    """无币种列时，按已确认日间港元、隔夜美元报表约定识别；显式列优先。"""
    values={str(row[k]).strip().upper() for k in CURRENCY_FIELDS if row.get(k) is not None and str(row[k]).strip()}
    aliases={'港币':'HKD','港元':'HKD','美元':'USD','美金':'USD',
             '日元':'JPY','日圆':'JPY','韩元':'KRW','韩币':'KRW'}
    values={aliases.get(v,v) for v in values}
    if len(values)>1: raise ValueError(f'{label}互换币种字段冲突')
    if require_explicit and not values: raise ValueError(f'{label}请明确填写正式互换结算币种')
    currency=next(iter(values)) if values else ('HKD' if row.get('成交时段')=='日间' else 'USD')
    if currency not in allowed_currencies: raise ValueError(f'{label}不支持互换币种{currency}')
    return currency


def swap_rows(path,kind):
    session='日间' if kind=='日间互换' else '隔夜'
    sheet='跨境收益互换成交回报' if session=='日间' else '隔夜成交回报'
    required=set(DAY_SWAP_FIELDS) if session=='日间' else SWAP_REQUIRED
    output=[]
    for n,row in rows(path,sheet,required_columns=required):
        normalized=dict(row)
        if session=='日间': normalized.update({dst:row[src] for src,dst in DAY_SWAP_FIELDS.items()})
        normalized.update(成交时段=session,源文件=path.name,源行=n)
        output.append(((session,n),normalized))
    return output


def normalized_swaps(data, *, allowed_currencies=NATIVE_CURRENCIES, explicit_currency_codes=()):
    """在选定指数行上审计币种和跨时段重复；真实同一会话分笔仍保留。"""
    seen={};currencies={}
    for _,row in data:
        label=f'{row["源文件"]}!{row["源行"]}'
        code=str(row['代码']).strip().upper().removesuffix(' INDEX')
        row['币种']=swap_currency(row,f'{label}/{code}',allowed_currencies=allowed_currencies,
                                  require_explicit=code in explicit_currency_codes)
        if code in currencies and currencies[code]!=row['币种']:
            raise ValueError(f'{label}/{code}同一指数出现不同结算币种，请分开指数代码并核对回报')
        currencies[code]=row['币种']
        original=str(row['交易方向']).strip()
        if original not in DIRECTIONS: raise ValueError(f'{label}未知互换交易方向：{original}')
        row['原交易方向']=original;row['交易方向']=DIRECTIONS[original]
        fingerprint=(code,row['交易方向'],str(row['交易对手'] or '').strip(),
                     *(number(row[k],label+'/'+k) for k in ('数量','成交均价','成交金额')))
        if fingerprint in seen and seen[fingerprint]!=row['成交时段']:
            raise ValueError(f'{label}日间与隔夜存在完全相同指数成交，疑似重复回报；请核对')
        seen[fingerprint]=row['成交时段']
    return data


def check_trade_currencies(trades):
    if not trades.empty and '币种' in trades:
        currencies=trades.groupby('指数代码')['币种'].nunique(dropna=False)
        if currencies.gt(1).any():
            raise ValueError(f'同一指数历史币种不一致，请核对回报：{currencies[currencies.gt(1)].index.tolist()}')
    return trades


def requested_currency(rows,label):
    """旧测试/旧回报可无币种字段；新回报每个篮子必须同原币。"""
    values=set(rows['币种'].astype(str)) if '币种' in rows else {'USD'}
    if len(values)!=1: raise ValueError(f'{label}同批/同指数股票成交混合币种，不能直接配对金额')
    return next(iter(values))


def normalize_stock_ticker(value,market,currency=None):
    ticker=str(value).strip().upper()
    if market=='港交所' or currency=='HKD':
        ticker=ticker.removesuffix('.0')
        if not ticker.isdigit() or len(ticker)>5: raise ValueError(f'港股证券代码无效：{value}')
        ticker=ticker.zfill(5)
    elif market=='韩国交易所' and ticker.isdigit(): ticker=ticker.zfill(6)
    elif currency=='USD' or market=='纽交所': ticker=us_trade_symbol(ticker)
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9./-]*',ticker): raise ValueError(f'证券代码格式错误：{value}')
    return ticker


def execution_rows_for_day(path, business_day):
    """跨日导出只处理文件名对应业务日；其他业务日原行显式留在核对表。"""
    records=rows(path,required_columns=RAW_REQUIRED)
    dates={day(r['业务日期']) for _,r in records if r.get('业务日期') is not None}
    if dates and business_day not in dates: raise ValueError(f'{path.name}不包含文件名对应业务日期{business_day}')
    if len(dates)<=1: return records,pd.DataFrame()
    selected,audit=[],[]
    for n,r in records:
        if r.get('业务日期') is None or day(r['业务日期'])==business_day:
            selected.append((n,r))
        else:
            audit.append({'源文件':path.name,'源行':n,'原业务日期':day(r['业务日期']),
                          '备注':r.get('备注'),'证券代码':r.get('证券代码'),'成交数量':r.get('成交数量'),
                          '成交金额':r.get('成交金额'),'读取状态':'未采用：非本文件交易日，须由对应日期文件处理'})
    return selected,pd.DataFrame(audit)


def merged_execution_rows(paths, business_day):
    """同日分批导出的成交按委托序号合并，逐行保留原始来源。"""
    timestamp_fields = {f'{prefix}成交{part}' for prefix in ('首次', '末次') for part in ('日期', '时间')}
    numeric_fields = {'委托数量', '成交数量', '成交金额'}
    fields = sorted(RAW_REQUIRED | timestamp_fields | {'组合编号', '组合名称', '资金账号', '通道机构名称'})

    def value(row, field):
        raw = str(row.get(field) if row.get(field) is not None else '').strip()
        if field in numeric_fields and raw:
            try:
                amount = Decimal(raw.replace(',', ''))
                if amount.is_finite():
                    return amount
            except InvalidOperation:
                pass
        return raw

    seen, merged, audits, duplicates = {}, [], [], []
    for path in paths:
        records, other_days = execution_rows_for_day(path, business_day)
        if not other_days.empty:
            audits.append(other_days)
        orders_in_file = set()
        for line, row in records:
            identifier = str(row.get('委托序号') or '').strip()
            if identifier and identifier not in orders_in_file and identifier in seen:
                prior_file, prior_line, prior_row = seen[identifier]
                changed = [field for field in fields if value(row, field) != value(prior_row, field)]
                if changed:
                    raise ValueError(f'{business_day}委托序号{identifier}的回报冲突：'
                                     f'{prior_file}!{prior_line} 与 {path.name}!{line} 的{"、".join(changed)}不同')
                duplicates.append({
                    '源文件':path.name,'源行':line,'委托序号':identifier,'备注':row.get('备注'),
                    '证券代码':row.get('证券代码'),'币种':row.get('币种'),'成交数量':row.get('成交数量'),
                    '成交金额':row.get('成交金额'),'读取状态':f'未采用：同日重复委托，采用{prior_file}!{prior_line}',
                })
            else:
                merged.append((line, dict(row, 源文件=path.name)))
                if identifier:
                    seen.setdefault(identifier, (path.name, line, row))
            if identifier:
                orders_in_file.add(identifier)
    if duplicates:
        audits.append(pd.DataFrame(duplicates))
    return merged, pd.concat(audits, ignore_index=True) if audits else pd.DataFrame()


def parse_index_remark(value):
    """Support CODE, CODE_batch and CODE_batch_customer; preserve customer spelling."""
    parts = str(value or '').strip().split('_',2)
    code = parts[0].strip().upper()
    if not re.fullmatch(r'[A-Z0-9]+',code):
        return None
    if len(parts)>1 and not re.fullmatch(r'[1-9][0-9]*',parts[1].strip()):
        return None
    customer = parts[2].strip() if len(parts)==3 else ''
    if len(parts)==3 and not customer:
        return None
    remark = '_'.join([code]+([parts[1].strip()] if len(parts)>1 else [])+([customer] if customer else []))
    return code, remark, customer


def stock_rows(path, business_day, *, allow_empty=False, aliases=None):
    required = {'业务日期','证券代码','委托方向','成交数量','成交金额','备注','客户名称'}
    result = []
    aliases = aliases or {}
    for n, row in rows(path,required_columns=required):
        label = f'{path.name}!{n}'
        if not required.issubset(row) or any(row.get(k) is None or not str(row[k]).strip() for k in required):
            raise ValueError(f'{label}缺少股票回报字段')
        if day(row['业务日期']) != business_day:
            raise ValueError(f'{label}业务日期与文件名不同')
        direction = str(row['委托方向']).strip()
        if direction not in {'买入','卖出'}: raise ValueError(f'{label}未知方向')
        parsed = parse_index_remark(row['备注'])
        if not parsed: raise ValueError(f'{label}备注应为指数代码、指数代码_分笔号或指数代码_分笔号_客户名称')
        code,remark,hint = parsed
        client = str(row['客户名称']).strip()
        client = aliases.get(client,client)
        if hint and aliases.get(hint,hint)!=client:
            raise ValueError(f'{label}备注客户{hint}与客户名称{client}不一致')
        currency=swap_currency(row,label) if any(row.get(k) for k in CURRENCY_FIELDS) else 'USD'
        market=str(row.get('交易市场') or '').strip()
        if currency=='HKD' and market and market!='港交所':
            raise ValueError(f'{label}港币成交与市场{market}不符')
        if market=='港交所' and currency!='HKD':
            raise ValueError(f'{label}港股旧格式回报必须填写HKD币种')
        ticker=normalize_stock_ticker(row['证券代码'],market,currency)
        qty = number(row['成交数量'], label+'成交数量')
        if qty != qty.to_integral_value(): raise ValueError(f'{label}成交数量应为整数股')
        result.append(dict(日期=datetime.strptime(business_day,'%Y%m%d'),
            客户名称=client, 指数代码=code, 备注=remark,
            买卖方向=direction, 证券代码=ticker, 交易数量=qty,
            交易金额=number(row['成交金额'],label+'成交金额'), 币种=currency,
            交易市场=market or ('港交所' if currency=='HKD' else None),源文件=path.name, 源行=n))
    if not result and not allow_empty: raise ValueError(f'{path.name}没有成交，无成交日无需放入空回报')
    columns=['日期','客户名称','指数代码','备注','买卖方向','证券代码','交易数量','交易金额','币种','源文件','源行']
    if any(r.get('交易市场') for r in result): columns.append('交易市场')
    return pd.DataFrame(result,columns=columns)


def execution_dates(row, business_day, label):
    """业务日期为交易日；实际中国成交时间转换到市场当地作独立校验。"""
    fields=['首次成交日期','首次成交时间','末次成交日期','末次成交时间']
    if not any(k in row for k in fields):
        return {'交易日':business_day,'日期依据':'业务日期（旧格式无实际成交时间，未作时区校验）'}
    from .quota import GAMS_MARKETS
    zones={'US':'America/New_York','KR':'Asia/Seoul','HK':'Asia/Hong_Kong','JP':'Asia/Tokyo',
           'CA':'America/Toronto','AU':'Australia/Sydney','SG':'Asia/Singapore',
           'FR':'Europe/Paris','GB':'Europe/London','DE':'Europe/Berlin'}
    zone=zones.get(GAMS_MARKETS.get(str(row.get('交易市场')).strip()))
    if zone is None: raise ValueError(f'{label}交易市场缺少时区映射')
    converted=[];output={}
    for prefix in ('首次','末次'):
        raw_time=str(row.get(prefix+'成交时间','')).strip().removesuffix('.0')
        if ':' in raw_time: raw_time=raw_time.replace(':','')
        if not re.fullmatch(r'\d{1,6}',raw_time): raise ValueError(f'{label}{prefix}成交时间缺失或非法')
        try:
            stamp=datetime.strptime(day(row.get(prefix+'成交日期'))+raw_time.zfill(6),'%Y%m%d%H%M%S').replace(tzinfo=ZoneInfo('Asia/Shanghai'))
        except (ValueError,TypeError) as exc: raise ValueError(f'{label}{prefix}成交日期时间无效') from exc
        local=stamp.astimezone(ZoneInfo(zone));converted.append(local)
        output[prefix+'成交时间_北京时间']=stamp.isoformat()
        output[prefix+'成交时间_市场']=local.isoformat()
    if converted[0]>converted[1]: raise ValueError(f'{label}首次成交晚于末次成交')
    if converted[0].date()!=converted[1].date():
        raise ValueError(f'{label}汇总成交跨多个交易日，请提供按市场交易日拆分的明细，不能把总金额强行归到一天')
    actual=converted[0].strftime('%Y%m%d')
    if actual!=business_day:
        raise ValueError(f'{label}北京时间换算后的市场交易日{actual}与业务日期/文件交易日{business_day}不符，请按交易日导出；不能统一减一天')
    return {**output,'交易日':actual,'市场时区':zone,'日期依据':'实际北京时间转市场当地时间（自动冬夏令时）'}


def raw_execution_rows(path, business_day, known_codes, currency='USD', *, source_rows=None,
                       allowed_currencies=NATIVE_CURRENCIES):
    """原始委托快照只取当日成交；客户仅取明确备注，不推断或读累计成交。"""
    required = {'业务日期','委托序号','委托类型','证券代码','交易市场','委托方向',
                '委托数量','成交数量','成交金额','备注','币种'}
    codes = set(known_codes)
    result,audit,seen = [],[],set()
    def nonnegative(value,label):
        try: value = Decimal(str(value).strip().replace(',',''))
        except (InvalidOperation,ValueError,TypeError) as exc:
            raise ValueError(f'{label}缺少有效数值') from exc
        if not value.is_finite() or value<0: raise ValueError(f'{label}必须为非负有限数')
        return value
    records = rows(path) if source_rows is None else source_rows
    for n,row in records:
        source_name = row.get('源文件', path.name)
        label=f'{source_name}!{n}'
        if not required.issubset(row): raise ValueError(f'{label}缺少原始委托明细字段：{sorted(required-set(row))}')
        original_remark=str(row.get('备注') or '').strip()
        parsed=parse_index_remark(original_remark)
        code,remark,hint=parsed if parsed else (None,original_remark,'')
        record={'源文件':source_name,'源行':n,'备注':row.get('备注'),'证券代码':row['证券代码'],
                '委托序号':row['委托序号'],'成交数量':row['成交数量'],'成交金额':row['成交金额'],'币种':row['币种']}
        if code not in codes:
            prefix=original_remark.split('_',1)[0].strip().upper()
            if prefix in codes or re.match(r'^(?:NU\d|MX[A-Z0-9]|SOL[A-Z0-9]|CCX\d)',prefix):
                raise ValueError(f'{label}指数备注无法识别：{remark}，请检查指数代码、分笔号或客户名称')
            audit.append({**record,'读取状态':'未采用：非指数备注或未识别备注'})
            continue
        if day(row['业务日期'])!=business_day: raise ValueError(f'{label}业务日期与文件名不同')
        identifier=str(row['委托序号'] or '').strip()
        if not identifier: raise ValueError(f'{label}缺少委托序号，无法排除重复快照')
        if identifier in seen: raise ValueError(f'{label}委托序号重复：{identifier}，请提供唯一最终委托快照')
        seen.add(identifier)
        if str(row['委托类型']).strip()!='报单委托':
            raise ValueError(f'{label}委托类型不是报单委托，不能把撤单或改单记录再次当成成交')
        qty=nonnegative(row['成交数量'],label+'成交数量')
        amount=nonnegative(row['成交金额'],label+'成交金额')
        if qty!=qty.to_integral_value(): raise ValueError(f'{label}成交数量应为整数股')
        if not qty:
            if amount: raise ValueError(f'{label}零成交数量不能带成交金额')
            audit.append({**record,'读取状态':'未采用：零成交'})
            continue
        if not amount: raise ValueError(f'{label}有成交数量但成交金额为0')
        dates=execution_dates(row,business_day,label)
        record.update(dates)
        native=str(row['币种']).strip().upper()
        market=str(row['交易市场']).strip()
        if currency in {'AUTO',None}:
            from .quota import GAMS_MARKETS, MARKET_QUOTE_CURRENCIES
            expected=MARKET_QUOTE_CURRENCIES.get(GAMS_MARKETS.get(market))
            if native not in allowed_currencies or native!=expected:
                supported='/'.join(sorted(allowed_currencies))
                raise ValueError(f'{label}交易市场{market}与成交币种{native}不符或暂不支持；当前原币支持{supported}')
        elif native!=currency:
            raise ValueError(f'{label}成交币种{row["币种"]}与REPORT_CURRENCY={currency}不符；请按币种分别导出反算')
        direction=str(row['委托方向']).strip()
        if direction not in {'买入','卖出'}: raise ValueError(f'{label}未知方向：{direction}')
        ticker=normalize_stock_ticker(row['证券代码'],market,native)
        if qty>number(row['委托数量'],label+'委托数量'): raise ValueError(f'{label}成交数量超过委托数量')
        result.append({'日期':datetime.strptime(business_day,'%Y%m%d'),'指数代码':code,'备注':remark,'备注客户':hint,
            '买卖方向':direction,'证券代码':ticker,'交易数量':qty,'交易金额':amount,
            '交易市场':market,'币种':native,'委托序号':identifier,'源文件':source_name,'源行':n,
            **{k:row[k] for k in ('组合编号','组合名称','资金账号','通道机构名称') if k in row},**dates})
        audit.append({**record,'读取状态':'已采用：当日实际成交'})
    columns=['日期','指数代码','备注','买卖方向','证券代码','交易数量','交易金额','交易市场','币种','委托序号','源文件','源行']
    frame=pd.DataFrame(result).reindex(columns=list(dict.fromkeys(columns+['备注客户']+[k for r in result for k in r])))
    if not frame.empty and frame['备注客户'].ne('').any():
        frame['客户名称']=frame['备注客户']
    return frame,pd.DataFrame(audit)


def match_basis(stock_amount, row, label, *, allow_hedge_variance=False):
    """用金额辅助配对，保留股票和互换各自的原金额。

    新订单向下取整，允许股票金额比互换金额多不足一份；已存在的四舍五入
    成交也可比互换金额少至多半份。仅整数互换数量可使用该规则，且必须唯一。
    原始明细同指数同方向（全部备注明确客户时，按客户独立匹配）仅有一行隔夜成交时，额外允许有界的对冲份数差异；
    回报金额除隔夜点位的取整差最多2份、金额差最多5bp，原始差额小于2.5份。
    港元日间成交已唯一归属时允许按两边原金额入库，差额交由交易员复核。
    """
    if stock_amount <= 0:
        return ''
    difference = stock_amount-number(row['成交金额'],label+'成交金额')
    if row.get('已确认股票金额') == stock_amount:
        return '人工确认该笔股票与互换对应，按两边原金额入库'
    if abs(difference)<=Decimal('.01'):
        return f'金额一致（差额不超过0.01 {row.get("币种","USD")}）'
    units = number(row['数量'],label+'数量')
    price = number(row['成交均价'],label+'成交均价')
    if units==units.to_integral_value() and -price/2-Decimal('.01')<=difference<price:
        return '整数份数差额匹配（保留两边原金额）'
    if allow_hedge_variance and units==units.to_integral_value():
        from decimal import ROUND_HALF_UP
        implied=(stock_amount/price).quantize(Decimal(1),rounding=ROUND_HALF_UP)
        if (abs(implied-units)<=2 and abs(difference)/price<Decimal('2.5')
                and abs(difference)<=number(row['成交金额'],label+'成交金额')*Decimal('.0005')):
            return '对冲份数差异匹配（唯一隔夜行；整数差不超过2份且金额差不超过5bp；按隔夜入库，核查对冲调整）'
    # 原始现货和日间互换的客户、指数、币种、方向仍须由调用方核对。
    if allow_hedge_variance and row.get('币种')=='HKD' and row.get('成交时段')=='日间':
        return '港股日间唯一配对，按两边原币金额入库，差额由交易员复核'
    return ''


def load_index_reports(folder, cutoff_date, codes, *, aliases=None, allowed_currencies=NATIVE_CURRENCIES,
                       explicit_currency_codes=()):
    """额度用指数库存：日间与隔夜正式原币回报；不依赖成分股成交。"""
    folder,cutoff=Path(folder),day(cutoff_date)
    aliases={} if aliases is None else aliases
    if not isinstance(aliases,dict) or not all(isinstance(k,str) and isinstance(v,str) and k.strip() and v.strip()
                                            for k,v in aliases.items()):
        raise ValueError('客户映射应为非空客户名称到库存客户名称的映射')
    if any(aliases.get(v,v)!=v for v in aliases.values()): raise ValueError('客户映射不允许多层映射')
    codes=set(codes);files={};sources=[];output=[]
    for path in sorted(folder.glob('*.xlsx')):
        if path.name.startswith('~$') or '跨境收益互换成交回报' not in path.stem: continue
        match=re.search(r'(\d{8})',path.stem)
        if not match: raise ValueError(f'{path.name}文件名缺少业务日期')
        date=day(match[1])
        if date>cutoff: continue
        digest=sha256(path)
        kind=swap_file_kind(path)
        key=(date,kind)
        duplicate=key in files
        if duplicate and files[key][1]!=digest:
            raise ValueError(f'{date}{kind}存在多份不同版本，请仅保留确认后的完整成交回报')
        sources.append({'业务日期':date,'类型':'额度指数库存（日间回报）' if kind=='日间互换' else '额度指数库存（隔夜回报）',
                        '源文件':path.name,'SHA256':digest,'读取状态':'相同副本，忽略' if duplicate else '已读取'})
        if not duplicate: files[key]=(path,digest)
    if not files: raise ValueError('截至指定日没有正式互换成交回报，无法确认已占用库存；请放入输入/成交回报')
    for date in sorted({d for d,_ in files}):
        data=[]
        for kind in ('日间互换','互换'):
            if (date,kind) not in files: continue
            path,digest=files[date,kind]
            data.extend((key,row) for key,row in swap_rows(path,kind)
                if str(row['代码']).strip().upper().removesuffix(' INDEX') in codes)
            if sha256(path)!=digest: raise ValueError(f'读取期间回报已变化：{path.name}')
        for _,row in normalized_swaps(data,allowed_currencies=allowed_currencies,
                                      explicit_currency_codes=explicit_currency_codes):
            n=row['源行']; label=f'{row["源文件"]}!{n}'
            code=str(row['代码']).strip().upper().removesuffix(' INDEX')
            client=str(row['交易对手'] or '').strip();name=str(row['证券简称'] or '').strip()
            if not client or not name: raise ValueError(f'{label}缺少交易对手或指数名称')
            qty,price,amount=(number(row[k],label+'/'+k) for k in ('数量','成交均价','成交金额'))
            if abs(qty*price-amount)>Decimal('.01')+qty*Decimal('.0000005'):
                raise ValueError(f'{label}数量×点位与金额不符，请核对源回报')
            identifier=f'IDX-{date}-R{n}' if row['成交时段']=='隔夜' else f'IDX-{date}-DAY-R{n}'
            output.append(dict(zip(INDEX_COLUMNS,[datetime.strptime(date,'%Y%m%d'),aliases.get(client,client),
                name,code,row['交易方向'],qty,amount,price,identifier]),
                源文件=row['源文件'],源行=n,原交易对手=client,原交易方向=row['原交易方向'],
                币种=row['币种'],成交时段=row['成交时段']))
    return check_trade_currencies(pd.DataFrame(output,columns=INDEX_COLUMNS+['源文件','源行','原交易对手','原交易方向','币种','成交时段'])),pd.DataFrame(sources)


def stock_amount_in_direction(stock, direction):
    """按隔夜成交方向计算现货净额，同时保留流水中的实际方向及原金额。"""
    requested_currency(stock,'现货净额')
    return sum((amount if side == direction else -amount
                for side, amount in zip(stock['买卖方向'], stock['交易金额'])), Decimal(0))


def validate_hedge_correction(fills, side, label):
    """保留真实超卖和交错成交；异常由对冲检查列示，不据此改写股数。"""
    if side not in {'买入','卖出'} or not fills['买卖方向'].isin(['买入','卖出']).all():
        raise ValueError(f'{label}对冲方向无效')


def hedge_batch_side(fills, label):
    """备注是对冲批次边界；先确认首笔方向，再核对同证券的反向回调。"""
    if fills['买卖方向'].nunique() == 1:
        return fills.iloc[0]['买卖方向']
    order = '首次成交时间_北京时间' if '首次成交时间_北京时间' in fills else '源行'
    if order not in fills:
        raise ValueError(f'{label}同批买卖缺少成交时间或源行，无法确认对冲回补方向')
    first = fills.loc[fills[order].eq(fills[order].min()),'买卖方向']
    if first.nunique() != 1:
        raise ValueError(f'{label}同批首笔买卖时间相同，无法确认对冲回补方向，请拆分备注')
    side = first.iloc[0]
    validate_hedge_correction(fills, side, label)
    return side


def raw_inventory_groups(stock, relevant, aliases, label):
    """整笔备注唯一分配到隔夜行；不按金额比例拆股，也不按行顺序猜客户。"""
    pairing_direction = stock['买卖方向'].copy()
    for (code, remark), fills in stock.groupby(['指数代码','备注'], sort=False):
        pairing_direction.loc[fills.index] = hedge_batch_side(fills,f'{label}/{code}/{remark}')

    output=[]
    for (code,side),group in stock.groupby(['指数代码',pairing_direction],sort=False):
        currency=requested_currency(group,f'{label}/{code}/{side}')
        batches=list(group.groupby('备注',sort=False))
        swaps=[(n,r) for n,r in relevant.items() if str(r['代码']).strip().upper().removesuffix(' INDEX')==code
               and r['交易方向']==side]
        if not swaps: raise ValueError(f'{label}/{code}/{side}互换匹配0行，请核对日间/隔夜回报')
        if any(r.get('币种','USD')!=currency for _,r in swaps):
            raise ValueError(f'{label}/{code}/{side}股票和互换成交币种不符，禁止按金额跨币种直接配对')
        hints=[aliases.get(h,h) for _,g in batches
               for h in [g.iloc[0].get('备注客户','')]]
        swap_clients=[aliases.get(str(r['交易对手'] or '').strip(),str(r['交易对手'] or '').strip()) for _,r in swaps]
        if all(hints) and set(hints)!=set(swap_clients):
            raise ValueError(f'{label}/{code}/{side}备注客户与隔夜客户不一致：{sorted(set(hints))} / {sorted(set(swap_clients))}')
        if all(hints) and len(set(hints))>1:
            # 已明确归属时按客户独立配对，不受其他客户同金额或分笔数影响。
            for client in dict.fromkeys(hints):
                selected=pd.concat([g for (_,g),hint in zip(batches,hints) if hint==client])
                eligible={n:r for (n,r),c in zip(swaps,swap_clients) if c==client}
                output.extend(raw_inventory_groups(selected,eligible,aliases,label))
            continue
        if len(batches)>16 and len(swaps)>1:
            raise ValueError(f'{label}/{code}分笔过多，无法唯一自动匹配，请按客户拆分文件或提供带客户的股票回报')
        full=(1<<len(batches))-1
        amounts=[stock_amount_in_direction(g,side) for _,g in batches]
        choices=[]
        for (n,r),client in zip(swaps,swap_clients):
            masks=[full] if len(swaps)==1 else range(1,full+1)
            masks=[mask for mask in masks if all(not h or h==client for i,h in enumerate(hints) if mask>>i&1)]
            choices.append([(mask,match_basis(sum((a for i,a in enumerate(amounts) if mask>>i&1),Decimal(0)),r,label,
                                             allow_hedge_variance=len(swaps)==1))
                            for mask in masks])
            choices[-1]=[(m,b) for m,b in choices[-1] if b]
        solutions=[]
        def search(i,used,chosen):
            if len(solutions)>1:return
            if i==len(swaps):
                if used==full:solutions.append(chosen)
                return
            for mask,basis in choices[i]:
                if not used&mask:search(i+1,used|mask,chosen+[(mask,basis)])
        search(0,0,[])
        if len(solutions)!=1:
            raise ValueError(f'{label}/{code}/{side}无法唯一匹配隔夜客户及分笔（方案{len(solutions)}个），请核对金额、备注或补充客户分笔对应')
        for (n,r),(mask,_) in zip(swaps,solutions[0]):
            selected=[g for i,(_,g) in enumerate(batches) if mask>>i&1]
            matched=pd.concat(selected).copy()
            client=str(r['交易对手'] or '').strip()
            if not client:raise ValueError(f'{label}隔夜交易对手为空')
            client=aliases.get(client,client)
            matched['客户名称']=client
            output.append(((client,code,'；'.join(note for i,(note,_) in enumerate(batches) if mask>>i&1),side),matched,n))
    return output


def load_reports(folder, cutoff_date, *, aliases=None, confirmations=None):
    folder, cutoff = Path(folder), day(cutoff_date)
    aliases = {} if aliases is None else aliases
    confirmations = confirmations or {}
    if not isinstance(aliases, dict) or not all(isinstance(k,str) and isinstance(v,str) and k.strip() and v.strip()
                                               for k,v in aliases.items()):
        raise ValueError('客户映射应为非空客户名称到库存客户名称的映射')
    if any(aliases.get(v,v) != v for v in aliases.values()):
        raise ValueError('客户映射不可循环或多级引用')
    files, sources = {}, []
    raw_files = {}
    for path in sorted(folder.glob('*.xlsx')):
        if path.name.startswith('~$'): continue
        kind = ('股票' if '定制指数成交回报' in path.stem else
                '原始股票' if '境外现货委托明细' in path.stem else
                'swap' if '跨境收益互换成交回报' in path.stem else None)
        if kind is None: continue
        match = re.search(r'(\d{8})',path.stem)
        if not match: raise ValueError(f'回报文件名缺少业务日期：{path.name}')
        business_day = day(match[1])
        if business_day > cutoff: continue
        if kind=='swap':kind=swap_file_kind(path)
        digest = sha256(path)
        key = (business_day,kind)
        if kind == '原始股票':
            raw_files.setdefault(business_day, []).append((path, digest))
            files.setdefault(key, (path, digest))
            sources.append({'业务日期':business_day,'类型':kind,'源文件':path.name,
                            'SHA256':digest,'读取状态':'已读取，按同日委托序号核对'})
            continue
        if key in files and files[key][1] != digest:
            raise ValueError(f'{business_day}{kind}存在多份不同版本，请仅保留确认后的原始回报')
        duplicate = key in files
        if not duplicate: files[key] = (path,digest)
        sources.append({'业务日期':business_day,'类型':kind,'源文件':path.name,'SHA256':digest,
                        '读取状态':'相同副本，忽略' if duplicate else '已读取'})
    if not files: raise ValueError('截至指定日期没有配套成交回报，请放入输入/成交回报')
    indices, securities, checks, audits = [], [], [], []
    adjustment_inputs = []
    for business_day in sorted({key[0] for key in files}):
        swap_files=[(kind,files[business_day,kind][0]) for kind in ('日间互换','互换') if (business_day,kind) in files]
        swap_data=[(key,r) for kind,path in swap_files for key,r in swap_rows(path,kind)]
        swap_label='、'.join(path.name for _,path in swap_files)
        def index_swap(row,notes=()):
            code=str(row.get('代码') or '').strip().upper().removesuffix(' INDEX')
            name=str(row.get('证券简称') or '').strip().upper()
            return bool(re.fullmatch(r'(?:NU\d+[A-Z0-9]*|SOL[A-Z0-9]+|CCX[A-Z0-9]+)',code) or
                        (code.startswith('MX') and (name==code or 'MSCI' in name or code in notes)))
        notes=set()
        raw=None
        legacy_day=None
        if (business_day,'原始股票') in files:
            candidate=files[business_day,'原始股票'][0]
            raw,other_days=merged_execution_rows([path for path, _ in raw_files[business_day]],business_day)
            adjustment_inputs.append((business_day, candidate, raw))
            notes={str(r.get('备注') or '').split('_',1)[0].strip().upper() for _,r in raw}
            relevant_codes={str(r['代码']).strip().upper().removesuffix(' INDEX') for _,r in swap_data if index_swap(r,notes)}
            relevant_codes.update(str(r.get('备注') or '').split('_',1)[0].strip().upper() for _,r in raw
                if re.match(r'^(?:NU\d|MX|SOL|CCX)',str(r.get('备注') or '').strip().upper()) or
                   re.fullmatch(r'[A-Z0-9]+_[1-9][0-9]*',str(r.get('备注') or '').strip().upper()))
            stock,audit=raw_execution_rows(candidate,business_day,relevant_codes,'AUTO',source_rows=raw)
            audits.append(audit)
            if not other_days.empty:audits.append(other_days)
            if stock.empty:
                if any(index_swap(r,notes) for _,r in swap_data):
                    raise ValueError(f'{candidate.name}没有指数实际成交，但隔夜有指数交易，请补齐配套股票回报')
                if (business_day,'股票') in files and not stock_rows(files[business_day,'股票'][0],business_day,allow_empty=True,aliases=aliases).empty:
                    raise ValueError(f'{business_day}现货明细与旧股票回报成交不一致')
                sources.append({'业务日期':business_day,'类型':'无指数成交日','源文件':candidate.name,
                                '读取状态':'无指数成交，沿用此前库存；独立调整仍单独读取'})
                continue
        elif (business_day,'股票') in files:
            legacy_day=stock_rows(files[business_day,'股票'][0],business_day,allow_empty=True,aliases=aliases)
            if legacy_day.empty and not any(index_swap(r) for _,r in swap_data):
                sources.append({'业务日期':business_day,'类型':'无指数成交日','源文件':files[business_day,'股票'][0].name,
                                '读取状态':'无指数成交，沿用此前库存'})
                continue
        elif not any(index_swap(r) for _,r in swap_data):
            sources.append({'业务日期':business_day,'类型':'无指数成交日','源文件':swap_label,
                            '读取状态':'无指数成交，沿用此前库存'})
            continue
        if not swap_files: raise ValueError(f'{business_day}缺少配套互换回报（日间/隔夜）')
        is_raw=(business_day,'原始股票') in files
        if not is_raw and (business_day,'股票') not in files:raise ValueError(f'{business_day}缺少配套股票回报（现货委托明细或旧股票回报）')
        stock_path = files[business_day,'原始股票' if is_raw else '股票'][0]
        swaps = swap_data
        if is_raw:
            # 原始明细已经过字段、日期、零成交金额和数量校验，不能因无成交而吞掉异常。
            if (business_day,'股票') in files:
                legacy=stock_rows(files[business_day,'股票'][0],business_day,aliases=aliases)
                keys=['指数代码','买卖方向','证券代码','币种']
                fields=['交易数量','交易金额']
                compare_stock=stock
                if stock['备注客户'].ne('').all():
                    compare_stock=stock.assign(客户名称=stock['备注客户'].map(lambda v: aliases.get(v,v)))
                    keys=['客户名称']+keys
                a=compare_stock.groupby(keys)[fields].sum().sort_index()
                b=legacy.groupby(keys)[fields].sum().sort_index()
                if not a.equals(b):raise ValueError(f'{business_day}现货明细与旧股票回报成交不一致，请仅保留最终版本')
                sources.append({'业务日期':business_day,'类型':'股票选择','源文件':stock_path.name,
                                '读取状态':'与旧股票回报一致，仅采用原始明细，不重复入库'})
        else:
            stock=legacy_day
            if stock.empty:
                if any(index_swap(r) for _,r in swaps):raise ValueError(f'{business_day}有指数隔夜成交但缺少股票成交')
                sources.append({'业务日期':business_day,'类型':'无指数成交日','源文件':stock_path.name,'读取状态':'无指数成交，沿用此前库存'})
                continue
            relevant_codes=set(stock['指数代码'])|{str(r['代码']).strip().upper().removesuffix(' INDEX') for _,r in swaps
                if r['成交时段']=='日间' and index_swap(r,stock['指数代码'])}
        relevant, used = {n:confirmed_swap(row,confirmations) for n,row in normalized_swaps([(n,row) for n,row in swaps
            if str(row['代码']).strip().upper().removesuffix(' INDEX') in relevant_codes])}, set()
        assigned={}
        if is_raw:
            prepared=raw_inventory_groups(stock,relevant,aliases,business_day)
            groups=[(key,g) for key,g,_ in prepared]
            assigned={key:n for key,_,n in prepared}
        else:
            groups=list(stock.groupby(['客户名称','指数代码','备注','买卖方向'],sort=False))
        # 多笔股票合并一笔互换：仅在合计金额唯一匹配、且各分笔均不能单独匹配时关联。
        for (client,code,direction),combined in ([] if is_raw else stock.groupby(['客户名称','指数代码','买卖方向'],sort=False)):
            notes=combined['备注'].unique()
            if len(notes)<2: continue
            eligible=[(n,r) for n,r in relevant.items() if str(r['代码']).strip().upper().removesuffix(' INDEX')==code
                and r['交易方向']==direction and aliases.get(str(r['交易对手']).strip(),str(r['交易对手']).strip())==client]
            currency=requested_currency(combined,f'{business_day}/{code}')
            if any(r.get('币种','USD')!=currency for _,r in eligible):
                raise ValueError(f'{business_day}/{code}股票和互换成交币种不符')
            amount=sum(combined['交易金额'],Decimal(0))
            if len(eligible)==1 and match_basis(amount,eligible[0][1],'合并互换/'):
                if any(match_basis(sum(g['交易金额'],Decimal(0)),eligible[0][1],'分笔互换/')
                       for _,g in combined.groupby('备注')): continue
                groups=[(k,g) for k,g in groups if not (k[0]==client and k[1]==code and k[3]==direction)]
                groups.append(((client,code,'；'.join(notes),direction),combined))
        for key, group in groups:
            client, code, remark, direction = key
            currency=requested_currency(group,f'{business_day}/{code}/{remark}')
            amount = stock_amount_in_direction(group,direction)
            candidates = []
            for n,row in relevant.items():
                if is_raw and assigned[key]!=n:continue
                source_client = str(row['交易对手']).strip()
                source_code = str(row['代码']).strip().upper().removesuffix(' INDEX')
                if (source_code == code and str(row['交易方向']).strip() == direction
                        and aliases.get(source_client,source_client) == client):
                    if row.get('币种','USD')!=currency:
                        raise ValueError(f'{business_day}/{code}股票和互换成交币种不符')
                    single_swap=sum(str(r['代码']).strip().upper().removesuffix(' INDEX')==code and
                                    r['交易方向']==direction for r in relevant.values())==1
                    named = is_raw and group['备注客户'].ne('').all()
                    client_single = named and sum(str(r['代码']).strip().upper().removesuffix(' INDEX')==code and
                                    r['交易方向']==direction and aliases.get(str(r['交易对手']).strip(),str(r['交易对手']).strip())==client
                                    for r in relevant.values())==1
                    basis = match_basis(amount,row,f'互换!{n}/',allow_hedge_variance=is_raw and (single_swap or client_single))
                    if basis: candidates.append((n,basis))
            if len(candidates) != 1:
                raise ValueError(f'{business_day}/{client}/{remark}互换匹配{len(candidates)}行，'
                    '请检查客户映射、方向、分笔及金额差额；超出取整或唯一隔夜行的小额对冲份数差异范围，禁止猜测多义匹配')
            n,basis = candidates[0]
            if group['买卖方向'].ne(direction).any():
                basis = '同备注反向对冲净额；' + basis
            if n in used: raise ValueError('同一互换行匹配多个股票成交组，需在回报中明确分笔')
            used.add(n)
            row = relevant[n]
            qty,price,swap_amount = (number(row[k],f'互换!{n}/{k}') for k in ('数量','成交均价','成交金额'))
            if abs(qty*price-swap_amount) > Decimal('.01')+qty*Decimal('.0000005'):
                raise ValueError(f'互换!{n}数量×点位与金额不符，请核对源回报')
            name = str(row['证券简称']).strip()
            if not name or name == 'None': raise ValueError('互换回报指数名称为空')
            identifier = 'IDX-'+business_day+'-'+hashlib.sha256('|'.join(key).encode()).hexdigest()[:16]
            indices.append(dict(zip(INDEX_COLUMNS,[group.iloc[0]['日期'],client,name,code,direction,qty,swap_amount,price,identifier]),
                                源文件=row['源文件'],源行=row['源行'],备注=remark,原交易对手=str(row['交易对手']).strip(),
                                原交易方向=row['原交易方向'],币种=currency,成交时段=row['成交时段']))
            repeated_lines = set(group.loc[group['源行'].duplicated(keep=False),'源行'])
            for _,r in group.iterrows():
                source_name = r['源文件']
                suffix = '-R' + str(r['源行'])
                if r['源行'] in repeated_lines:
                    suffix += '-' + hashlib.sha256(source_name.encode()).hexdigest()[:12]
                securities.append(dict(zip(STOCK_COLUMNS,[r['日期'],client,name,code,r['证券代码'],r['买卖方向'],
                    r['交易数量'],r['交易金额']/r['交易数量'],r['交易金额'],identifier+suffix,identifier]),
                    源文件=source_name,源行=int(r['源行']),备注=r['备注'],币种=currency,
                    **{k:r[k] for k in r.index if k in {'交易日','日期依据','市场时区','交易市场','组合编号','组合名称','资金账号','通道机构名称','备注客户'} or k.endswith(('_北京时间','_市场'))}))
            native_amounts={'股票金额':amount,'互换金额':swap_amount,'金额差额':amount-swap_amount,
                '股票买入金额':sum(group.loc[group['买卖方向'].eq('买入'),'交易金额'],Decimal(0)),
                '股票卖出金额':sum(group.loc[group['买卖方向'].eq('卖出'),'交易金额'],Decimal(0)),
                '数量乘点位与金额差额':qty*price-swap_amount}
            unit_gap=(amount/price).quantize(Decimal(1),rounding='ROUND_HALF_UP')-qty
            session=row['成交时段']
            checks.append({'日期':group.iloc[0]['日期'],'客户名称':client,'指数代码':code,'备注':remark,
                '方向':direction,'匹配依据':basis,'币种':currency,'成交时段':session,
                **{k+'_原币':v for k,v in native_amounts.items()},
                **{k+'USD':v if currency=='USD' else None for k,v in native_amounts.items()},
                '金额差额折合份数':(amount-swap_amount)/price,
                '回报金额反推份数':unit_gap+qty,'反推与正式份数差':unit_gap,
                '反推与隔夜份数差':unit_gap if session=='隔夜' else None,
                '源指数份数':qty,'源成交点位':price,
                '股票行数':len(group),'互换源行':row['源行'],'互换源文件':row['源文件'],
                '客户归属依据':(f'备注客户约束＋{session}金额唯一配对' if group['备注客户'].ne('').any() else f'{session}回报唯一金额配对') if is_raw else f'股票回报客户与{session}映射',
                '股票输入类型':'现货委托明细' if is_raw else '旧股票成交回报'})
        unmatched = set(relevant)-used
        if unmatched: raise ValueError(f'{swap_label}相关指数存在未配对互换行{sorted(unmatched)}，检查缺少股票成交或重复互换')
    from .hedge_adjustments import load_adjustments
    adjustments=load_adjustments(adjustment_inputs)
    raw_audit=pd.concat(audits,ignore_index=True) if audits else pd.DataFrame()
    if not adjustments.empty and not raw_audit.empty:
        adopted=set(zip(adjustments['源文件'],adjustments['源行']))
        selected=[(f,n) in adopted for f,n in zip(raw_audit['源文件'],raw_audit['源行'])]
        raw_audit.loc[selected,'读取状态']='已采用：独立调整，未分配客户/指数'
    for key,(path,digest) in files.items():
        if sha256(path) != digest: raise ValueError(f'读取期间回报已变化：{path.name}，请重新运行')
    for day_files in raw_files.values():
        for path,digest in day_files[1:]:
            if sha256(path) != digest: raise ValueError(f'读取期间回报已变化：{path.name}，请重新运行')
    if not indices: raise ValueError('截至指定日没有历史指数成交记录，无法从回报确认初始库存；请补充历史回报')
    return Reports(check_trade_currencies(pd.DataFrame(indices)),check_trade_currencies(pd.DataFrame(securities)),pd.DataFrame(checks),pd.DataFrame(sources),
                   raw_audit,adjustments)

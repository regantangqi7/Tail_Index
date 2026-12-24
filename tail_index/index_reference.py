"""成分股参考点位：清单核对、彭博快照与每份股数合成；不依赖指数盘中报价。"""
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from pathlib import Path
import io
import time
import hashlib
import re
import unicodedata
import pandas as pd
from tail_index.indexdata import latest_file, date_key
from tail_index.symbols import BRK_CLASS_PATTERN, us_quote_symbol
from tail_index.website import open_snapshot


# CCX清单已核对的市场后缀。OO沿用US行情标识以兼容既有缓存，
# 显式保留粉单市场属性，由真实行情核验交易所，不按股票代码白名单处理。
CCX_MARKET_SUFFIXES = {'O':' UW Equity','N':' UN Equity','OO':' US Equity','HK':' HK Equity'}


class UnmappedSecurityError(ValueError):
    def __init__(self,index_code,tickers):
        self.tickers=list(tickers)
        super().__init__(f'{index_code}清单存在尚未映射的证券代码或报价币种：{self.tickers}')

def positive_decimal(value, label):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f'{label}不是有效数值。') from error
    if not number.is_finite() or number <= 0:
        raise ValueError(f'{label}必须为正有限数值。')
    return number

def validate_quote_dates(quotes, required_tickers, as_of, max_age_days=7):
    """检查定价必需的股票；指数报价属于可选对照，汇率有独立来源和时点校验。"""
    day = datetime.strptime(as_of,'%Y%m%d').date()
    for ticker in required_tickers:
        if ticker not in quotes.index:
            raise ValueError(f'缺少成分行情：{ticker}')
        last_date = pd.to_datetime(quotes.loc[ticker,'LAST_UPDATE_DT'],errors='coerce')
        if pd.isna(last_date):
            raise ValueError(f'{ticker}缺少价格更新日期。')
        if not 0 <= (day-last_date.date()).days <= max_age_days:
            raise ValueError(f'{ticker}价格更新日期异常或过旧：{last_date.date()}')

def calculate_index_reference(basket, quotes, index_ticker, *, fx_to_usd=None):
    """参考点位=每份股数×股票最新价之和；等价于基准点位×加权价格变动。"""
    required = ['证券代码','清单股数','调整后开盘参考价']
    if not set(required).issubset(basket.columns):
        raise ValueError('计算清单缺少成分、每份股数或基准参考价。')
    if basket.empty or basket[required].isna().any().any() or basket['证券代码'].duplicated().any():
        raise ValueError('计算清单为空、存在缺失或成分重复。')
    if quotes.index.duplicated().any() or not {'PX_LAST','CRNCY'}.issubset(quotes.columns):
        raise ValueError('行情重复或缺少价格/币种。')
    rows,base_value,live_value = [],Decimal(0),Decimal(0)
    native_base,native_live=Decimal(0),Decimal(0)
    currencies=set()
    for _,row in basket.iterrows():
        ticker = row['证券代码']
        if ticker not in quotes.index:
            raise ValueError(f'缺少成分股行情：{ticker}')
        quote = quotes.loc[ticker]
        # 合成点位也核对实际行情市场；离线价格表可不含交易所字段。
        market=row.get('清单交易市场')
        if market in {'粉单市场','港交所'} and (
                quote.get('行情来源')=='腾讯财经' or 'ID_MIC_PRIM_EXCH' in quote):
            from .order_template import resolve_order_identity
            resolve_order_identity(ticker,quote,expected_market=market)
        currency = quote['CRNCY']
        expected=row.get('报价币种')
        if isinstance(expected,str) and expected and expected!=currency:
            raise ValueError(f'{ticker}清单与行情币种不一致：{expected}/{currency}')
        currencies.add(currency)
        rate = Decimal(1) if currency=='USD' else positive_decimal(
            (fx_to_usd or {}).get(currency),f'{ticker} {currency}兑USD汇率')
        shares = positive_decimal(row['清单股数'],f'{ticker}每份股数')
        native_price=positive_decimal(row['调整后开盘参考价'],f'{ticker}本币基准价')
        base_price = (positive_decimal(row['调整后开盘参考价_USD'],f'{ticker}基准价USD')
                      if '调整后开盘参考价_USD' in row and pd.notna(row['调整后开盘参考价_USD']) else native_price*rate)
        local_price = positive_decimal(quotes.loc[ticker,'PX_LAST'],f'{ticker}最新价')
        native_base+=shares*native_price
        native_live+=shares*local_price
        live_price = local_price*rate
        base_part,live_part = shares*base_price,shares*live_price
        base_value += base_part
        live_value += live_part
        rows.append({'彭博代码':ticker,'每份股数':float(shares),'报价币种':currency,
            '最新参考价_原币':float(local_price),'清单基准价_原币':float(native_price),'换算汇率_USD每原币':float(rate),'清单基准价_USD':float(base_price),
            '最新参考价_USD':float(live_price),'价格变动倍数':float(live_price/base_price),
            '基准点位贡献':float(base_part),'最新点位贡献':float(live_part),
            '价格更新日期':quotes.loc[ticker,'LAST_UPDATE_DT'] if 'LAST_UPDATE_DT' in quotes.columns else None})
    detail = pd.DataFrame(rows)
    detail['清单基准权重'] = detail['基准点位贡献']/float(base_value)
    detail['当前参考权重'] = detail['最新点位贡献']/float(live_value)
    comparison = None
    if index_ticker in quotes.index and quotes.loc[index_ticker,'CRNCY']=='USD':
        try:
            comparison = positive_decimal(quotes.loc[index_ticker,'PX_LAST'],'指数对照价')
        except ValueError:
            pass  # 对照缺失不影响股票篮子参考点位。
    result = {'参考点位_USD':live_value,'清单基准点位_USD':base_value,
        '彭博指数对照价_USD':comparison,
        '相对彭博指数价差比例':live_value/comparison-1 if comparison is not None else None}
    if currencies=={'HKD'}:
        result.update({'参考点位_HKD':native_live,'清单基准点位_HKD':native_base,'指数报价币种':'HKD'})
        if index_ticker in quotes.index and quotes.loc[index_ticker,'CRNCY']=='HKD':
            try:
                native_comparison=positive_decimal(quotes.loc[index_ticker,'PX_LAST'],'指数对照价')
                result['彭博指数对照价_HKD']=native_comparison
                result['相对彭博指数价差比例']=native_live/native_comparison-1
            except ValueError:
                pass
    return detail,result


def _unique_value(frame, column, label):
    if column not in frame or frame.empty:
        raise ValueError(f'{label}缺少字段或记录：{column}')
    values = frame[column]
    if values.isna().any() or values.astype(str).str.strip().eq('').any() or values.nunique() != 1:
        raise ValueError(f'{label}缺失或不唯一：{column}')
    return values.iloc[0]


def normalize_msci_columns(frame):
    """仅兼容已核实的字段别名和空白；同名字段冲突必须停止。"""
    canonical='Effective Closing Number of Shares'
    aliases={canonical.casefold():canonical,'effective end day nb of shares':canonical,
             'foreign exchange rate':'Foreign Exchange Rate','spot fx rate':'Foreign Exchange Rate',
             'index in usd [grs]':'Index in USD [gross]',
             'index divisor usd [grs]':'Index Divisor USD [gross]'}
    result=pd.DataFrame(index=frame.index)
    origins={}
    for i,column in enumerate(frame.columns):
        cleaned=re.sub(r'\s+',' ',unicodedata.normalize('NFKC',str(column)).lstrip('\ufeff')).strip()
        target=aliases.get(cleaned.casefold(),cleaned)
        series=frame.iloc[:,i]
        if target in result:
            for a,b in zip(result[target],series):
                try:
                    a,b=Decimal(str(a)),Decimal(str(b))
                    equal=a.is_finite() and b.is_finite() and abs(a-b)<=Decimal('1e-8')
                except Exception:
                    equal=str(a)==str(b)
                if not equal: raise ValueError(f'字段冲突：{origins[target]} 与 {column}，不能选择其中一个')
        else:
            result[target]=series
            origins[target]=str(column)
    result.attrs['字段来源']=origins
    return result


def msci_reference_basis(index_code, metadata, official):
    """按明确的收益类型选择点位和除数，并验证每份股数的单位。"""
    official=normalize_msci_columns(official)
    metadata=normalize_msci_columns(metadata)
    required = {'Index Bloomberg Ticker', 'Index Return Type', 'MSCI Index Code'}
    if not required.issubset(metadata.columns):
        raise ValueError('MSCI收益类型材料缺少指数代码或Index Return Type字段。')
    rows = metadata.loc[metadata['Index Bloomberg Ticker'].astype(str).str.strip().str.upper().eq(index_code)].copy()
    rows['Index Return Type'] = rows['Index Return Type'].astype('string').str.strip().str.lower().replace({'grs':'gross'})
    return_type = _unique_value(rows, 'Index Return Type', f'{index_code}收益类型')
    if return_type not in {'std', 'net', 'gross'}:
        raise ValueError(f'{index_code}收益类型不支持：{return_type}')
    identity = positive_decimal(_unique_value(rows, 'MSCI Index Code', '元数据指数代码'), 'MSCI指数代码')
    official_identity = positive_decimal(_unique_value(official, 'MSCI Index Code', '验证文件指数代码'), 'MSCI指数代码')
    if identity != identity.to_integral_value() or identity != official_identity:
        raise ValueError(f'{index_code}收益类型材料与验证文件的指数代码不一致。')

    level_column = f'Index in USD [{return_type}]'
    divisor_column = f'Index Divisor USD [{return_type}]'
    level = positive_decimal(_unique_value(official, level_column, '同口径点位'), '同口径点位')
    divisor = positive_decimal(_unique_value(official, divisor_column, '同口径除数'), '同口径除数')
    generic_level = positive_decimal(_unique_value(official, 'Index in USD', '选定版本点位'), '选定版本点位')
    generic_divisor = positive_decimal(_unique_value(official, 'Index Divisor USD', '选定版本除数'), '选定版本除数')
    if abs(generic_level-level) > Decimal('0.00000001') or abs(generic_divisor-divisor) > divisor*Decimal('1e-12'):
        raise ValueError(f'{index_code}验证文件的选定口径与声明的{return_type}版本不一致。')

    share_columns = ['Effective Closing Number of Shares', 'Fraction of Shares Valid']
    if not set(share_columns).issubset(official.columns):
        missing=set(share_columns)-set(official.columns)
        raise ValueError(f'{index_code}缺少必要字段{sorted(missing)}；有效股数支持'
            'Effective Closing Number of Shares / Effective End Day Nb of Shares。'
            f'实际字段：{list(official.columns)}')
    for raw_shares, per_unit in official[share_columns].itertuples(index=False, name=None):
        expected = positive_decimal(raw_shares, '有效股数')/divisor
        actual = positive_decimal(per_unit, '每份股数')
        if abs(expected-actual) > Decimal('0.00000001'):
            raise ValueError(f'{index_code}每份股数与{return_type}版本除数不一致。')
    opening_column = 'Fraction of Shares Valid'
    if 'Fraction of Shares' in official:
        opening_column = 'Fraction of Shares'
        for _,row in official.iterrows():
            opening=positive_decimal(row[opening_column],'调整后每份股数')
            valid=positive_decimal(row['Fraction of Shares Valid'],'有效每份股数')
            change=Decimal(str(row.get('Fraction of Shares Change',0)))
            if not change.is_finite() or abs(opening-valid-change)>Decimal('0.00000001'):
                raise ValueError(f'{index_code}每份股数与有效股数加调整量不一致')
    return {'供应商':'msci', '指数代码':index_code, 'MSCI指数代码':str(identity),
            '有效股数字段来源':official.attrs['字段来源']['Effective Closing Number of Shares'],
            '每份股数列':opening_column,
            '收益类型':str(return_type), '点位列':level_column, '除数列':divisor_column,
            '基准点位':float(level), '指数除数':float(divisor)}


def active_basket(basket,index_code):
    """零股数退出记录保留审计，仅有可核对退出变动时从有效篮子移除。"""
    if basket.empty or not {'证券代码','清单股数'}.issubset(basket):
        raise ValueError(f'{index_code}清单为空或缺少代码/股数')
    if basket['证券代码'].isna().any() or basket['证券代码'].duplicated().any():
        raise ValueError(f'{index_code}成分代码缺失或重复')
    exits=[]
    keep=[]
    for _,row in basket.iterrows():
        qty=Decimal(str(row['清单股数']))
        if not qty.is_finite() or qty<0: raise ValueError(f'{index_code}/{row["证券代码"]}清单股数无效')
        keep.append(qty>0)
        if qty==0:
            previous=Decimal(str(row.get('前清单股数','NaN')))
            change=Decimal(str(row.get('清单股数变动','NaN')))
            inactive=previous.is_finite() and change.is_finite() and previous==0 and change==0
            exiting=previous.is_finite() and change.is_finite() and previous>0 and change<0 and abs(previous+change)<=Decimal('1e-8')
            if not (inactive or exiting):
                raise ValueError(f'{index_code}/{row["证券代码"]}零股数退出缺少可核对的股数变动')
            exits.append({'证券代码':row['证券代码'],'前清单股数':str(previous),'清单股数变动':str(change),'清单股数':0})
    result=basket.loc[keep].copy()
    if result.empty: raise ValueError(f'{index_code}清单没有正股数有效成分')
    return result,exits


def load_index_basket(index_code, as_of, website_dir, *, snapshot=None):
    """直接采用计算清单每份股数及本币价格，不依赖配套验证文件。"""
    from .quota import MARKET_QUOTE_CURRENCIES, security_market_group
    if snapshot is None:
        snapshot=open_snapshot(website_dir,as_of)
    elif snapshot.as_of!=date_key(as_of) or snapshot.folder.parent!=Path(website_dir).resolve():
        raise ValueError('清单快照与请求的日期或目录不符')
    available,excluded=snapshot.index_catalog
    if index_code not in available:
        for record in excluded:
            if record['指数代码'] == index_code:
                raise ValueError(f'{index_code}清单已过期：{record["剔除原因"]}')
        raise ValueError(f'网站没有该指数：{index_code}')
    item=available[index_code];raw=snapshot.read(item)
    original=pd.read_csv(io.BytesIO(raw),encoding='utf-8-sig')
    required={'证券代码','证券简称','清单股数','调整后开盘参考价'}
    if not required.issubset(original): raise ValueError(f'{index_code}计算清单缺少字段：{sorted(required-set(original))}')
    if item['provider'] == 'ccx':
        original['源证券代码'] = original['证券代码']
        tickers = original['证券代码'].astype('string').str.strip().str.upper()
        parsed = tickers.str.extract(rf'^([A-Z0-9][A-Z0-9-]*(?:\.[A-Z0-9]+)?|{BRK_CLASS_PATTERN})\.(OO|O|N|HK)$', expand=True)
        # 先统一美股行情代码，使同一股别的多种写法也被清单重复校验拦截。
        mapped = parsed[0].map(us_quote_symbol,na_action='ignore') + parsed[1].map(CCX_MARKET_SUFFIXES)
        hk = parsed[1].eq('HK').fillna(False)
        valid_hk = parsed[0].str.fullmatch(r'\d{1,5}',na=False)
        mapped.loc[hk&~valid_hk]=pd.NA
        mapped.loc[hk&valid_hk]=parsed.loc[hk&valid_hk,0].str.zfill(5)+' HK Equity'
        if mapped.isna().any():
            raise UnmappedSecurityError(index_code,tickers.loc[mapped.isna()].tolist())
        original['证券代码'] = mapped
        original['清单交易市场'] = parsed[1].map({'OO':'粉单市场','HK':'港交所'}).fillna('')
    # 其他供应商明确使用的粉单交易所标识也进入共用市场属性。
    if '清单交易市场' not in original:
        original['清单交易市场']=''
    explicit_otc=original['证券代码'].astype('string').str.endswith((' PQ Equity',' UV Equity'),na=False)
    original.loc[explicit_otc,'清单交易市场']='粉单市场'
    hk=original['证券代码'].astype('string').str.endswith(' HK Equity',na=False)
    if hk.any():
        symbols=original.loc[hk,'证券代码'].astype('string').str.extract(r'^(\d{1,5}) HK Equity$',expand=False)
        if symbols.isna().any():
            raise UnmappedSecurityError(index_code,original.loc[hk,'证券代码'].tolist())
        original.loc[hk,'证券代码']=symbols.str.zfill(5)+' HK Equity'
        original.loc[hk,'清单交易市场']='港交所'
    basket,exits=active_basket(original,index_code)
    currencies=[]
    for _,row in basket.iterrows():
        if pd.isna(row['证券简称']) or not str(row['证券简称']).strip(): raise ValueError(f'{index_code}证券简称为空')
        positive_decimal(row['调整后开盘参考价'],'清单本币参考价')
        ticker = row['证券代码']
        try:
            currencies.append(MARKET_QUOTE_CURRENCIES[security_market_group(ticker)])
        except (ValueError, KeyError) as error:
            raise UnmappedSecurityError(index_code, [ticker]) from error
    basket['报价币种']=currencies
    if set(currencies)=={'USD'}: basket['调整后开盘参考价_USD']=pd.to_numeric(basket['调整后开盘参考价'],errors='raise')
    basis={'供应商':item['provider'],'指数代码':index_code,'数据依据':'仅计算清单',
           '每份股数列':'清单股数','价格口径':'计算清单本币价格；非USD在使用环节按明确汇率换算',
           '零股数退出记录':exits,'收益类型':'按完整指数代码分别处理，未从尾缀推断'}
    basket.attrs['校验口径']=basis
    sources=[{'文件':item['path'],'日期':item['date'],'目录字节数':item['size'],'下载字节数':len(raw),
              'SHA256':hashlib.sha256(raw).hexdigest(),**snapshot.source_info(item),'校验口径':basis}]
    return basket,item['date'],sources


def bloomberg_snapshot(tickers, host='localhost', port=8194, required_tickers=None, extra_fields=()):
    """批量读取指定证券报价；汇率仅在Yahoo失败时由备用模块调用。"""
    import blpapi
    options = blpapi.SessionOptions()
    options.setServerHost(host)
    options.setServerPort(port)
    options.setConnectTimeout(5000)
    session = blpapi.Session(options)
    fields = list(dict.fromkeys(['PX_LAST', 'CRNCY', 'LAST_UPDATE_DT']+list(extra_fields)))
    required = set(tickers if required_tickers is None else required_tickers)
    rows, warnings = [], []
    started = datetime.now(ZoneInfo('Asia/Taipei'))
    try:
        if not session.start() or not session.openService('//blp/refdata'):
            raise RuntimeError('无法连接彭博 Desktop API，请确认终端已登录且允许本机 API 连接。')
        request = session.getService('//blp/refdata').createRequest('ReferenceDataRequest')
        for ticker in tickers:
            request.getElement('securities').appendValue(ticker)
        for field in fields:
            request.getElement('fields').appendValue(field)
        session.sendRequest(request)
        deadline = time.monotonic() + 30
        while True:
            event = session.nextEvent(1000)
            for message in event:
                payload = message.toPy()
                if 'responseError' in payload:
                    raise RuntimeError(f'彭博请求失败：{payload["responseError"]}')
                for item in payload.get('securityData', []):
                    if 'securityError' in item:
                        if item['security'] in required:
                            raise ValueError(f'彭博证券错误：{item["security"]} {item["securityError"]}')
                        warnings.append({'ticker':item['security'],'可选对照错误':str(item['securityError'])})
                        continue
                    rows.append({'ticker': item['security'], **item.get('fieldData', {})})
                    warnings.extend({'ticker':item['security'], **error}
                                    for error in item.get('fieldExceptions', []))
                if event.eventType() == blpapi.Event.REQUEST_STATUS:
                    raise RuntimeError(f'彭博请求未完成：{payload}')
            if event.eventType() == blpapi.Event.RESPONSE:
                break
            if time.monotonic() > deadline:
                raise TimeoutError('彭博行情请求超过30秒，请检查连接和行情权限。')
        if not rows:
            raise ValueError('彭博未返回行情。')
        quotes = pd.DataFrame(rows).set_index('ticker')
        # 元数据字段可能不适用于某些指数；保留缺失并展示，不能填成当前日期。
        quotes = quotes.reindex(columns=fields)
        quotes['获取时间_台北'] = datetime.now(ZoneInfo('Asia/Taipei')).isoformat(timespec='seconds')
        return quotes, warnings, started
    finally:
        session.stop()

"""汇率使用明确币对或ECB同日欧元参考汇率，保留来源及报价日期。"""
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
import hashlib
from pathlib import Path
import tempfile

import pandas as pd


def _new_session():
    """Windows中文项目路径下使用同内容的ASCII证书副本，仍校验TLS证书。"""
    import certifi
    from curl_cffi.requests import Session
    content = Path(certifi.where()).read_bytes()
    folder = Path(tempfile.gettempdir())/'Tail_Index'/'ssl'
    folder.mkdir(parents=True,exist_ok=True)
    path = folder/(hashlib.sha256(content).hexdigest()+'.pem')
    if not path.exists() or path.read_bytes() != content:
        path.write_bytes(content)
    if not str(path).isascii():
        raise RuntimeError('Yahoo证书路径包含非ASCII字符，请将TEMP设为英文路径')
    return Session(impersonate='chrome',verify=str(path))


def _yfinance_cny(base, *, now=None):
    """Yahoo最新分钟报价；由统一入口在不可用时切换彭博。"""
    import yfinance as yf
    symbol = 'CNY=X' if base=='USD' else base+'CNY=X'
    pair = base+'/CNY'
    try:
        with _new_session() as session:
            ticker = yf.Ticker(symbol,session=session)
            history = ticker.history(period='5d',interval='1m',auto_adjust=False,actions=False,timeout=15)
            metadata = ticker.get_history_metadata()
    except Exception as error:
        raise RuntimeError(f'yfinance {pair}取数失败：{type(error).__name__}: {error}') from error
    if metadata.get('symbol') != symbol or metadata.get('currency') != 'CNY':
        raise ValueError(f'yfinance币对或报价币种不符，必须为{symbol}、1 {base}对应CNY')
    if history.empty or 'Close' not in history:
        raise ValueError(f'yfinance没有返回可用{base}/CNY分钟报价')
    closes = pd.to_numeric(history['Close'],errors='raise').dropna()
    if closes.empty:
        raise ValueError(f'yfinance {base}/CNY报价全部为空')
    times = pd.DatetimeIndex(closes.index)
    if times.tz is None:
        zone = metadata.get('exchangeTimezoneName')
        if not zone:
            raise ValueError(f'yfinance {base}/CNY报价缺少时区')
        times = times.tz_localize(zone,ambiguous='raise',nonexistent='raise')
    closes.index = times.tz_convert('UTC')
    closes = closes.sort_index()
    stamp = closes.index[-1]
    duplicates = closes.loc[closes.index==stamp]
    if duplicates.nunique() != 1:
        raise ValueError('yfinance同一时间存在冲突汇率')
    rate = float(closes.iloc[-1])
    clock = pd.Timestamp(now if now is not None else datetime.now(timezone.utc))
    clock = clock.tz_localize('UTC') if clock.tzinfo is None else clock.tz_convert('UTC')
    age = clock-stamp
    if not 0 < rate < float('inf') or not -pd.Timedelta(minutes=5) <= age <= pd.Timedelta(days=7):
        raise ValueError('yfinance汇率无效、报价时间在未来或距当前时间超过7天')
    result = {'provider':'yfinance / Yahoo Finance','symbol':symbol,'base':base,'quote':'CNY',
              'rate':rate,'interval':'1m','quote_time':stamp.isoformat(),'fetched_at':clock.isoformat(),
              'quote_date':stamp.tz_convert('Asia/Taipei').strftime('%Y-%m-%d'),'time_precision':'minute',
              'yfinance_version':yf.__version__}
    return result


def _bloomberg_cny(base, *, now=None, host='localhost',port=8194):
    """PX_LAST取最新值；LAST_UPDATE_DT仅有日期，不虚构日内报价时点。"""
    from .index_reference import bloomberg_snapshot
    symbol = base+'CNY Curncy'
    quotes,warnings,_ = bloomberg_snapshot([symbol],host,port,required_tickers=[symbol])
    if quotes.index.duplicated().any() or symbol not in quotes.index or quotes.loc[symbol,'CRNCY'] != 'CNY':
        raise ValueError(f'彭博{base}/CNY缺少唯一报价或CNY币种不符')
    rate = float(quotes.loc[symbol,'PX_LAST'])
    date = pd.Timestamp(quotes.loc[symbol,'LAST_UPDATE_DT'])
    clock = pd.Timestamp(now if now is not None else datetime.now(timezone.utc))
    clock = clock.tz_localize('UTC') if clock.tzinfo is None else clock.tz_convert('UTC')
    if pd.isna(date):
        raise ValueError(f'彭博{base}/CNY缺少报价日期')
    day = date.date().isoformat()
    age = (clock.tz_convert('Asia/Taipei').date()-date.date()).days
    if not 0 < rate < float('inf') or not 0 <= age <= 7:
        raise ValueError(f'彭博{base}/CNY价格无效、未来日期或超过7天')
    return {'provider':'Bloomberg','symbol':symbol,'base':base,'quote':'CNY','rate':rate,
            'interval':'latest','quote_time':None,'quote_date':day,'time_precision':'date',
            'fetched_at':clock.isoformat(),'field_warnings':warnings}


def _yfinance_usd_cny(*,now=None):
    return _yfinance_cny('USD',now=now)


def _bloomberg_usd_cny(*,now=None,host='localhost',port=8194):
    return _bloomberg_cny('USD',now=now,host=host,port=port)


def _yfinance_krw_cny(*,now=None):
    return _yfinance_cny('KRW',now=now)


def _bloomberg_krw_cny(*,now=None,host='localhost',port=8194):
    return _bloomberg_cny('KRW',now=now,host=host,port=port)


def _latest_cny(base,yahoo,bloomberg,cache_dir=None,*,now=None,bbg_host='localhost',bbg_port=8194):
    try:
        result = yahoo(now=now)
        result.update(preferred_provider='yfinance',fallback_used=False,fallback_reason='')
    except Exception as yahoo_error:
        try:
            result = bloomberg(now=now,host=bbg_host,port=bbg_port)
        except Exception as bbg_error:
            raise RuntimeError(f'yfinance {base}/CNY不可用：{yahoo_error}；彭博备用也不可用：{bbg_error}。未使用旧缓存。') from bbg_error
        result.update(preferred_provider='yfinance',fallback_used=True,
                      fallback_reason=f'{type(yahoo_error).__name__}: {yahoo_error}')
    return _save_quote(result,cache_dir,base)


def _save_quote(result,cache_dir,base):
    if cache_dir is not None:
        clock = pd.Timestamp(result['fetched_at'])
        folder = Path(cache_dir).resolve()
        folder.mkdir(parents=True,exist_ok=True)
        from .storage import atomic_json
        path = folder/(base+'_CNY_'+clock.tz_convert('Asia/Taipei').strftime('%Y%m%d')+'.json')
        atomic_json(path,result)
        result['snapshot'] = str(path)
    return result


def latest_usd_cny(cache_dir=None, *, now=None, bbg_host='localhost',bbg_port=8194):
    """1 USD对应CNY；腾讯优先，Yahoo备用。旧连接参数保留兼容。"""
    from .tencent import usd_cny
    try:
        result = usd_cny(now=now)
        result.update(preferred_provider='腾讯财经',fallback_used=False,fallback_reason='')
    except (OSError,ValueError) as tencent_error:
        try:
            result = _yfinance_usd_cny(now=now)
        except Exception as yahoo_error:
            raise RuntimeError(f'腾讯USD/CNY不可用：{tencent_error}。Yahoo备用不可用：{yahoo_error}。') from yahoo_error
        result.update(preferred_provider='腾讯财经',fallback_used=True,fallback_reason=str(tencent_error))
    return _save_quote(result,cache_dir,'USD')


def latest_krw_cny(cache_dir=None, *, now=None, bbg_host='localhost',bbg_port=8194):
    """1 KRW对应CNY；直接使用KRW/CNY币对，不将USD/CNY当作韩元汇率。"""
    return _latest_cny('KRW',_yfinance_krw_cny,_bloomberg_krw_cny,cache_dir,
                       now=now,bbg_host=bbg_host,bbg_port=bbg_port)


# ECB日频欧元参考汇率；交叉换算使用同一报价日。
# 官方资料：https://data.ecb.europa.eu/data/datasets/EXR
ECB_FX_URL='https://data-api.ecb.europa.eu/service/data/EXR/'
ECB_DAILY_XML='https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml'
ECB_CUBE='{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}Cube'


class ValuationFXUnavailable(OSError):
    """同日汇率来源不可用。日期参数、缓存校验和本地读写错误仍向上抛出。"""


def _get_ecb_bytes(url):
    from .tencent import get_bytes
    return get_bytes(url)


def _ecb_quote(base, quote, values, quote_date, source_url, clock):
    return {'provider':'ECB欧元参考汇率交叉换算',
            'symbol':f'EXR.D.{quote}.EUR.SP00.A / EXR.D.{base}.EUR.SP00.A',
            'base':base,'quote':quote,'rate':float(values[quote]/values[base]),
            'quote_date':quote_date,'quote_time':None,'fetched_at':clock.isoformat(),'time_precision':'date',
            'interval':'daily_reference','reference_rates_per_EUR':{c:str(v) for c,v in values.items()},
            'source_url':source_url}


def _ecb_cross_rates(as_of, pairs, *, now=None):
    import csv
    from decimal import Decimal
    from io import StringIO
    from urllib.parse import urlencode
    from .index_reference import positive_decimal
    end = datetime.strptime(str(as_of).replace('-',''),'%Y%m%d').date()
    target = end.isoformat()
    currencies = {currency for pair in pairs for currency in pair}
    query = urlencode({'startPeriod':target,'endPeriod':target,'format':'csvdata'})
    url = ECB_FX_URL+'D.'+'+'.join(sorted(currencies))+'.EUR.SP00.A?'+query
    data = csv.DictReader(StringIO(_get_ecb_bytes(url).decode('utf-8-sig')))
    values = {}
    for row in data:
        c=row.get('CURRENCY')
        if c not in currencies: continue
        if (row.get('KEY')!=f'EXR.D.{c}.EUR.SP00.A' or row.get('FREQ')!='D'
                or row.get('CURRENCY_DENOM')!='EUR' or row.get('TIME_PERIOD')!=target
                or row.get('EXR_TYPE')!='SP00' or row.get('EXR_SUFFIX')!='A' or c in values):
            raise ValueError(f'ECB汇率{target}币对、日期或唯一性核验失败')
        values[c]=positive_decimal(row.get('OBS_VALUE'),f'{target} {c}/EUR')
    if set(values)!=currencies:
        raise ValueError(f'ECB缺少{target}所需的{"、".join(sorted(currencies))}同日参考汇率')
    stamp=pd.Timestamp(now if now is not None else datetime.now(timezone.utc))
    stamp=stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
    return {f'{base}/{quote}':_ecb_quote(base,quote,values,target,url,stamp) for base,quote in pairs}


def _ecb_xml_day(url, target=None):
    from xml.etree import ElementTree
    try:
        root = ElementTree.fromstring(_get_ecb_bytes(url))
    except ElementTree.ParseError as error:
        raise ValueError('ECB参考汇率XML不可读') from error
    days = [entry for entry in root.iter(ECB_CUBE) if entry.get('time')
            and (target is None or entry.get('time')==target)]
    if len(days)!=1:
        raise ValueError(f'ECB{target or "最新"}参考汇率报价日期缺失或重复')
    return days[0]


def _ecb_xml_values(day, currencies):
    from .index_reference import positive_decimal
    values = {}
    for currency in currencies:
        rates = [entry.get('rate') for entry in day.findall(ECB_CUBE) if entry.get('currency')==currency]
        if len(rates)!=1:
            raise ValueError(f'ECB缺少唯一的{currency}/EUR参考汇率')
        values[currency] = positive_decimal(rates[0],f'{currency}/EUR')
    return values


def _ecb_hkd_rates(as_of,*,now=None):
    from .tencent import utc_now
    pairs=[('HKD','USD'),('HKD','CNY'),('USD','CNY')]
    try:
        return _ecb_cross_rates(as_of,pairs,now=now)
    except (OSError,HTTPException) as primary:
        clock=utc_now(now)
        age=clock.tz_convert('Asia/Taipei').date()-date.fromisoformat(as_of)
        filename='eurofxref-hist-90d.xml' if age<timedelta(days=90) else 'eurofxref-hist.xml'
        url=ECB_DAILY_XML.rsplit('/',1)[0]+'/'+filename
        try:
            values=_ecb_xml_values(_ecb_xml_day(url,as_of),('USD','CNY','HKD'))
        except (OSError,HTTPException,ValueError) as secondary:
            raise ValuationFXUnavailable(f'{as_of} ECB接口：{primary}；历史文件：{secondary}') from secondary
        return {f'{base}/{quote}':{**_ecb_quote(base,quote,values,as_of,url,clock),
                'fallback_reason':f'ECB接口不可用：{primary}；采用同日历史文件'} for base,quote in pairs}


def _ecb_latest_cny(base, clock):
    day = _ecb_xml_day(ECB_DAILY_XML)
    quote_date = date.fromisoformat(day.get('time'))
    age = clock.tz_convert('Asia/Taipei').date()-quote_date
    if not timedelta(0)<=age<=timedelta(days=7):
        raise ValueError(f'ECB参考汇率报价日期异常或过旧：{quote_date}')
    values = _ecb_xml_values(day,(base,'CNY'))
    return _ecb_quote(base,'CNY',values,quote_date.isoformat(),ECB_DAILY_XML,clock)


def quota_cny_rate(base, *, as_of=None, now=None):
    """报价为每单位原币兑换CNY，历史混合篮子只用测算日ECB参考汇率。"""
    from .tencent import currency_pairs, utc_now
    if base not in {'JPY','KRW'} and not (base=='USD' and as_of is not None):
        raise ValueError(f'亚洲币种额度汇率暂不支持{base}')
    pair = base+'/CNY'
    clock = utc_now(now)
    if as_of is not None:
        return _ecb_cross_rates(as_of,[(base,'CNY')],now=clock)[pair]
    errors = []
    if base == 'JPY':
        # 腾讯JPYCNY是百日元兑人民币；使用反向的一人民币兑日元再取倒数。
        try:
            reverse = currency_pairs(['CNYJPY'],now=clock)['CNYJPY']
            return {**reverse,'base':base,'quote':'CNY','rate':1/reverse['rate'],
                    'source_pair':'CNY/JPY','symbol':reverse['symbol']+' (reciprocal)'}
        except (OSError, ValueError) as error:
            errors.append(f'腾讯财经：{error}')
    try:
        return _yfinance_cny(base,now=clock)
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        errors.append(f'Yahoo：{error}')
    try:
        reference = _ecb_latest_cny(base,clock)
        return {**reference,'fallback_used':True,'fallback_reason':'；'.join(errors)}
    except (OSError, ValueError) as error:
        raise RuntimeError(f'{pair}不可用：{"；".join(errors)}；ECB：{error}') from error


def _latest_hkd_rates(*,now=None):
    from .tencent import currency_pairs
    quotes=currency_pairs(['USDHKD','HKDCNY','USDCNY'],now=now)
    reverse=quotes['USDHKD']
    hkd_usd={**reverse,'base':'HKD','quote':'USD','rate':1/reverse['rate'],
             'source_pair':'USD/HKD','symbol':reverse['symbol']+' (reciprocal)'}
    result={'HKD/USD':hkd_usd,'HKD/CNY':quotes['HKDCNY'],'USD/CNY':quotes['USDCNY']}
    if len({r['quote_date'] for r in result.values()})!=1:
        raise ValueError('腾讯美港人民币汇率报价日期不一致，请重试')
    return result


def hk_fx_rates(cache_dir=None,*,as_of=None,now=None):
    """返回每1 HKD对应USD/CNY及每1 USD对应CNY。

    实时=腾讯明确币对；历史=ECB同日交叉参考汇率，不使用固定联系汇率或前一日替代。
    如香港已收盘但当天ECB尚未发布，允许同一天可验证的腾讯实时参考报价，并明确报价时点。
    """
    from .tencent import utc_now
    clock=utc_now(now)
    if as_of is None:
        result=_latest_hkd_rates(now=clock)
        name='HKD_FX_latest_'+clock.tz_convert('Asia/Taipei').strftime('%Y%m%d')+'.json'
    else:
        date=datetime.strptime(str(as_of).replace('-',''),'%Y%m%d').date()
        today=clock.tz_convert('Asia/Taipei').date()
        if date>today:
            raise ValueError(f'汇率请求日期{date}不能晚于当前日期')
        name='HKD_FX_'+date.strftime('%Y%m%d')+'.json'
        # 同日正式参考值才允许复用，不把实时快照当作历史日汇率。
        path=Path(cache_dir)/name if cache_dir is not None else None
        if path is not None and path.is_file():
            import json
            cached=json.loads(path.read_text(encoding='utf8'))
            from .index_reference import positive_decimal
            if set(cached)=={'HKD/USD','HKD/CNY','USD/CNY'} and all(
                    r.get('quote_date')==date.isoformat() and r.get('interval')=='daily_reference'
                    and (r.get('base'),r.get('quote'))==tuple(pair.split('/'))
                    and positive_decimal(r.get('rate'),pair)>0 for pair,r in cached.items()):
                return {pair:{**r,'snapshot':str(path.resolve())} for pair,r in cached.items()}
            else:
                raise ValueError(f'{path.name}日期/币对格式异常，不能用于估值')
        else:
            try:
                result=_ecb_hkd_rates(date.isoformat(),now=clock)
            except (OSError,ValueError,KeyError) as error:
                if date!=today:
                    raise
                try:
                    result=_latest_hkd_rates(now=clock)
                    if any(r['quote_date']!=date.isoformat() for r in result.values()):
                        raise ValueError(f'无法取得{date}对应的有效汇率')
                except (OSError,HTTPException,ValueError,KeyError) as latest:
                    raise ValuationFXUnavailable(f'{date} ECB：{error}；腾讯：{latest}') from latest
                for r in result.values():
                    r['fallback_reason']=f'ECB当日参考价尚不可用：{error}；现使用同日时点腾讯报价'
                name='HKD_FX_latest_'+date.strftime('%Y%m%d')+'.json'
    if cache_dir is not None:
        from .storage import atomic_json
        path=Path(cache_dir).resolve()/name
        path.parent.mkdir(parents=True,exist_ok=True)
        atomic_json(path,result)
        result={pair:{**r,'snapshot':str(path)} for pair,r in result.items()}
    return result

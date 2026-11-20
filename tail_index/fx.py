"""USD/CNY使用腾讯财经，Yahoo备用。保留旧的KRW/CNY接口供历史调用。"""
from datetime import datetime, timezone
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

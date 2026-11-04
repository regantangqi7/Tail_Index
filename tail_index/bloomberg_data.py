"""官方blpapi历史行情：只接受请求日有效价格，不用前一日或零填充。"""
from datetime import datetime
import math
import time


def parse_historical_response(messages, tickers, as_of):
    """解析完整/分段响应，分别保留有效价格与缺失原因。"""
    day=datetime.strptime(str(as_of).replace('-',''),'%Y%m%d').date().isoformat()
    requested=set(tickers)
    found,notes={},[]
    for message in messages:
        if message.get('responseError'):
            raise RuntimeError(f'彭博历史行情请求失败：{message["responseError"]}')
        data=message.get('securityData')
        if not data:
            continue
        ticker=data['security']
        if ticker not in requested:
            raise ValueError(f'彭博返回未请求的证券：{ticker}')
        if data.get('securityError'):
            notes.append(f'{ticker}：{data["securityError"]}')
            continue
        for exception in data.get('fieldExceptions',[]):
            notes.append(f'{ticker}：{exception}')
        for row in data.get('fieldData',[]):
            if 'PX_LAST' not in row:
                continue
            date=str(row['date'])[:10]
            price=float(row['PX_LAST'])
            if date!=day or not math.isfinite(price) or price<=0:
                raise ValueError(f'{ticker}必须返回{day}的正有限收盘价，收到{date}/{price}')
            record={'PX_LAST':price,'价格日期':date}
            if ticker in found and found[ticker]!=record:
                raise ValueError(f'{ticker}同日返回互相冲突的价格')
            found[ticker]=record
    for ticker in tickers:
        if ticker not in found:
            notes.append(f'{ticker}：彭博没有返回{day}的PX_LAST')
    return found,notes


def historical_prices(tickers, as_of, host='localhost', port=8194, timeout=30):
    """批量取指定日PX_LAST；股票不做分红、异常分红或拆股的历史复权。"""
    import blpapi
    tickers=list(dict.fromkeys(tickers))
    if not tickers:
        return {},[]
    day=datetime.strptime(str(as_of).replace('-',''),'%Y%m%d').strftime('%Y%m%d')
    options=blpapi.SessionOptions()
    options.setServerHost(host);options.setServerPort(port);options.setConnectTimeout(5000)
    session=blpapi.Session(options)
    messages=[]
    try:
        if not session.start() or not session.openService('//blp/refdata'):
            raise RuntimeError('无法连接彭博历史行情服务，请确认本机终端已登录')
        request=session.getService('//blp/refdata').createRequest('HistoricalDataRequest')
        for ticker in tickers:
            request.getElement('securities').appendValue(ticker)
        request.getElement('fields').appendValue('PX_LAST')
        request.set('startDate',day);request.set('endDate',day)
        request.set('periodicitySelection','DAILY')
        for name in ['adjustmentNormal','adjustmentAbnormal','adjustmentSplit']:
            request.set(name,False)
        session.sendRequest(request)
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            event=session.nextEvent(1000)
            messages.extend(message.toPy() for message in event)
            if event.eventType()==blpapi.Event.REQUEST_STATUS:
                raise RuntimeError(f'彭博历史请求失败：{messages[-1]}')
            if event.eventType()==blpapi.Event.RESPONSE:
                return parse_historical_response(messages,tickers,as_of)
        raise TimeoutError(f'彭博历史行情请求超过{timeout}秒')
    finally:
        session.stop()

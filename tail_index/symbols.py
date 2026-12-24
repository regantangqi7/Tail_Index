"""美股交易代码与行情代码的对应关系。只处理已核实的别名，保留股别。"""
import re


# 季度白名单使用 BRK_B，CCX 使用 BRK.B，GAMS 使用 BRK/B。
BRK_CLASS_PATTERN = r'BRK[./_-]?[AB]'
_BRK_CLASS = re.compile(BRK_CLASS_PATTERN)


def us_trade_symbol(symbol):
    """GAMS、委托、持仓及成交回报使用斜杠。"""
    match = _BRK_CLASS.fullmatch(symbol) if isinstance(symbol,str) else None
    return 'BRK/' + symbol[-1] if match else symbol


def us_quote_symbol(symbol):
    """腾讯请求与清单行情链接保留点号。"""
    match = _BRK_CLASS.fullmatch(symbol) if isinstance(symbol,str) else None
    return 'BRK.' + symbol[-1] if match else symbol


def component_symbol(ticker):
    """从带交易所的清单行情链接取业务代码，不影响同名非美股。"""
    parts = str(ticker).split()
    if len(parts) == 3 and parts[2] == 'Equity' and re.fullmatch(r'U[A-Z]|PQ', parts[1]):
        return us_trade_symbol(parts[0])
    return parts[0]

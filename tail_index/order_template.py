"""模板市场核对；只接受已明确支持的主交易所，不按后缀猜测。"""
import re
import pandas as pd
from openpyxl import load_workbook
from .symbols import BRK_CLASS_PATTERN, us_trade_symbol


def normalize_template_market(symbol,market):
    """统一粉单历史回报名称，以及曾被归入纳斯达克的 LKNCY 记录。"""
    if isinstance(market,str) and (market.strip()=='Pink粉单市场' or
        (symbol=='LKNCY' and market.strip()=='纳斯达克')):
        return '粉单市场'
    return market


def read_template_markets(template_path):
    """交易市场以原模板B2的实际下拉选项为准。"""
    book = load_workbook(template_path)
    try:
        rules = [d for d in book['委托信息'].data_validations.dataValidation
                 if d.type=='list' and 'B2' in d.sqref]
        if len(rules)!=1:
            raise ValueError('模板B2交易市场下拉规则缺失或不唯一。')
        formula = rules[0].formula1
        if not formula or not (formula.startswith('"') and formula.endswith('"')):
            raise ValueError('交易市场下拉规则已变化，请核对模板后再适配。')
        values = [s.strip() for s in formula[1:-1].split(',')]
        if not all(values) or len(values)!=len(set(values)):
            raise ValueError('模板交易市场选项为空或重复。')
        return set(values)
    finally:
        book.close()


def resolve_order_identity(ticker, quote, allowed_markets=None, *, expected_market=None):
    """先核实MIC与简称；纳斯达克UW/UQ板块代码兼容，跨交易所仍须一致。"""
    def validate_market(market):
        if isinstance(expected_market,str) and expected_market and market!=expected_market:
            raise ValueError(f'{ticker}清单市场{expected_market}与行情市场{market}冲突，请核对')
        if allowed_markets is not None and market not in allowed_markets:
            raise ValueError(f'{ticker}对应市场“{market}”不在原模板允许列表内。')

    if quote.get('行情来源')=='腾讯财经':
        from .tencent import equity_market
        symbol,market = equity_market(ticker,quote.get('腾讯代码'))
        validate_market(market)
        if market!='港交所':
            symbol=us_trade_symbol(symbol)
        result={'证券代码':symbol,'交易市场':market,'行情来源':'腾讯财经','腾讯代码':quote['腾讯代码']}
        if market=='港交所':
            if quote.get('CRNCY')!='HKD':
                raise ValueError(f'{ticker}港股委托行情币种不是HKD')
            lot=quote.get('手数单位')
            if pd.isna(lot) or not float(lot).is_integer() or float(lot)<=0:
                raise ValueError(f'{ticker}缺少有效港股每手股数')
            result['手数单位']=int(lot)
        return result
    match = re.fullmatch(rf'([A-Z0-9][A-Z0-9.-]*|{BRK_CLASS_PATTERN}) (U[A-Z]|PQ|KP|HK) Equity',str(ticker))
    if not match:
        raise ValueError(f'尚未支持或需核对导入代码格式：{ticker}')
    mic = quote.get('ID_MIC_PRIM_EXCH')
    primary = quote.get('EQY_PRIM_EXCH_SHRT')
    if pd.isna(mic) or pd.isna(primary) or not mic or not primary:
        raise ValueError(f'{ticker}缺少彭博主交易所信息，不能按代码后缀代填。')
    mic,primary = str(mic).strip().upper(),str(primary).strip().upper()
    rules = {
        'XNGS':({'UW'},'纳斯达克'),
        'XNMS':({'UQ'},'纳斯达克'),
        'XNAS':({'UW','UQ'},'纳斯达克'),
        'XNYS':({'UN'},'纽交所'),
        # 原模板辅助页明确将P归为“纽交所”；这里保留其NYSE Arca口径。
        'ARCX':({'UP'},'纽交所'),
        # 原模板支持交易所代码110和中文名称“粉单市场”。
        'PINX':({'PQ','UV'},'粉单市场'),
        'OTCM':({'PQ','UV'},'粉单市场'),
        'OOTC':({'UV'},'粉单市场'),
        'XKRX':({'KP'},'韩国交易所'),
        'XHKG':({'HK'},'港交所'),
    }
    if mic not in rules:
        raise ValueError(f'{ticker}主交易所{mic}/{primary}尚未获得模板市场映射，停止导出。')
    codes,market = rules[mic]
    if primary not in codes:
        raise ValueError(f'{ticker}主交易所MIC与简称冲突：{mic}/{primary}')
    if match[1]=='LKNCY' and market!='粉单市场':
        raise ValueError(f'清单代码{ticker}与彭博主交易所{primary}/{mic}冲突，请先核对。')
    nasdaq_segment=(mic in {'XNGS','XNMS','XNAS'} and match[2] in {'UW','UQ'} and primary in {'UW','UQ'})
    otc_segment=(market=='粉单市场' and match[2] in {'PQ','UV'} and primary in {'PQ','UV'})
    if match[2]!='US' and match[2]!=primary and not nasdaq_segment and not otc_segment:
        raise ValueError(f'清单代码{ticker}与彭博主交易所{primary}/{mic}冲突，请先核对。')
    validate_market(market)
    symbol=match[1] if match[2] in {'KP','HK'} else us_trade_symbol(match[1])
    result={'证券代码':symbol,'交易市场':market,'彭博主交易所':primary,'主交易所MIC':mic}
    if market=='港交所':
        if not re.fullmatch(r'\d{5}',match[1]) or quote.get('CRNCY')!='HKD':
            raise ValueError(f'{ticker}港股证券代码或行情币种不符')
        lot=quote.get('LOT_SIZE')
        if pd.isna(lot) or not float(lot).is_integer() or float(lot)<=0:
            raise ValueError(f'{ticker}缺少有效港股每手股数')
        result['手数单位']=int(lot)
    return result


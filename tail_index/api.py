"""独立业务入口。Notebook负责参数和展示。"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import io
import json
from pathlib import Path
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd

from .reports import load_reports,stock_rows,sha256,day
from .holdings import build_holdings
from .storage import write_workbook,atomic_json
from .rebalance_workflow import run as closing_rebalance
from .symbols import component_symbol, us_quote_symbol, us_trade_symbol


@dataclass
class Result:
    tables: dict
    files: list
    message: str


def required(value,label):
    if value is None or (isinstance(value,str) and not value.strip()):
        raise ValueError(f'请先在开头的参数区填写：{label}')
    return value


def resolve(root,value,default):
    path = Path(value or default)
    return path if path.is_absolute() else Path(root)/path


def reports(root,as_of,report_dir=''):
    from .close_allocation import apply_close_allocation, read_close_allocation
    from .reports import read_match_confirmations

    aliases_path = Path(root)/'输入/客户映射.json'
    aliases = json.loads(aliases_path.read_text(encoding='utf-8')) if aliases_path.exists() else {}
    confirmations, sources = read_match_confirmations(root)
    result = load_reports(resolve(root,report_dir,'输入/成交回报'),as_of,aliases=aliases,
                          confirmations=confirmations)
    if sources:
        result.sources = pd.concat([result.sources,pd.DataFrame(sources)],ignore_index=True)
    if aliases_path.exists():
        result.sources = pd.concat([result.sources,pd.DataFrame([{'业务日期':'','类型':'客户映射',
            '源文件':aliases_path.name,'SHA256':sha256(aliases_path),'读取状态':json.dumps(aliases,ensure_ascii=False)}])],ignore_index=True)
    return apply_close_allocation(result, read_close_allocation(root))


def finish(root,stem,tables,message,output_dir=''):
    path = resolve(root,output_dir,'输出')/(stem+'.xlsx')
    tables = dict(tables)
    tables['口径说明'] = pd.DataFrame([{'项目':'说明','内容':message},
        {'项目':'生成时间','内容':datetime.now(ZoneInfo('Asia/Taipei')).isoformat()},
        {'项目':'金额币种','内容':'按列名或币种字段标示，不含手续费；库存按USD/HKD原币保留，统一折算列明确标注USD或CNY'}])
    return Result(tables,[write_workbook(path,tables)],message)


def inventory(root,as_of,*,report_dir='',output_dir='',adjustment_as_of=None,position_file='',
              export_adjustment_import=False,adjustment_portfolio='600180',adjustment_price_type='MOC'):
    automatic=as_of is None
    cutoff=datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%d') if automatic else day(required(as_of,'库存截止日 AS_OF'))
    data = reports(root,cutoff,report_dir)
    traded_dates=[pd.Timestamp(data.index_trades['日期'].max())]
    if data.adjustment_trades is not None and not data.adjustment_trades.empty:
        traded_dates.append(pd.Timestamp(data.adjustment_trades['日期'].max()))
    latest=max(traded_dates).strftime('%Y%m%d')
    as_of=latest if automatic else cutoff
    tables=build_holdings(data)
    from .hedge import inventory_checks
    from .adjustments import (inventory_suggestions, export_adjustment_template, hk_lot_adjustment_orders,
                              GAMS_market_is_hk, inventory_check_status)
    from .holdings import inventory_overview
    adjustment_date=day(adjustment_as_of if adjustment_as_of is not None else cutoff)
    orders=None;adjustment_files=[]
    try:
        if adjustment_date < latest:
            tables['对冲持仓检查'] = tables['对冲持仓检查'].iloc[:0].copy()
            raise ValueError(f'核对日{adjustment_date}早于最新成交日{latest}，请使用对应日的库存截止日')
        components=inventory_checks(root,adjustment_date,tables)
        orders,status=inventory_suggestions(root,adjustment_date,tables,components,
            position_file=position_file,portfolio=adjustment_portfolio)
        if export_adjustment_import and orders is not None:
            if not orders.empty:
                hk_orders=orders.loc[orders['交易市场'].map(GAMS_market_is_hk)]
                if not hk_orders.empty:
                    from .tencent import equity_snapshot
                    symbols=hk_orders['证券代码'].unique().tolist()
                    # 库存仍不取行情；仅在明确开启导出时查实际每手股数。
                    quote,_,_=equity_snapshot([symbol+' HK Equity' for symbol in symbols])
                    lots={symbol:quote.loc[symbol+' HK Equity','手数单位'] for symbol in symbols}
                    orders,lot_audit=hk_lot_adjustment_orders(orders,lots)
                    tables['港股整手调整核对']=lot_audit
            if orders.empty:
                status=('港股剩余偏差不足整手，未生成空导入表；零碎股见核对表' if '港股整手调整核对' in tables
                        else '本日账户已对齐理论，未生成空导入表')
            else:
                stamp=datetime.now(ZoneInfo('Asia/Taipei')).strftime('%H%M%S%f')
                output=resolve(root,output_dir,'输出')/f'建议调整_{adjustment_portfolio}_{adjustment_date}_{stamp}.xlsx'
                export_adjustment_template(orders,output,Path(root)/'输入/境外委托导入模板.xlsx',adjustment_price_type)
                adjustment_files.append(output)
                status='已生成原九列模板；导入前在系统选择目标账户和组合，禁止重复提交同一批建议'
                if '港股整手调整核对' in tables:
                    status+='；港股仅导出不超过精确建议的整手数量，零碎股见核对表'
        elif orders is not None: status='已按本日账户持仓列示建议；生成导入开关关闭，未生成导入文件'
    except (ValueError,OSError) as error:
        status='未生成导入：'+str(error)
    check_status = inventory_check_status(tables,position_file,adjustment_portfolio)
    if '建议调整汇总' not in tables: tables['建议调整汇总']=pd.DataFrame(columns=['证券代码','建议方向','建议调整股数'])
    tables['调整导入说明']=pd.DataFrame([{'建议调整日':adjustment_date,'目标组合':adjustment_portfolio,
        **check_status, '价格类型':adjustment_price_type,'导入状态':status,
        '适用条件':'先完成同券商内部调组合并重新导出本日持仓；跨券商归集当日使用专用合并清单，不重复使用账户理论对齐建议',
        '说明':'原九列模板没有组合字段，必须在交易系统选对资金账户和组合；建议不代表成交。客户流水与系统持仓差异另行核对'}])
    tables['日期说明']=pd.DataFrame([{'库存截止日':as_of,'最新成交日':latest,'建议调整日':adjustment_date,'命名日期含义':'库存截止日',
        '日期选择':'自动取最新成交日' if automatic else '手动指定截止日',
        '成交日期口径':'市场当地交易日；实际北京时间转换校验，美股自动适用纽约冬夏令时'}])
    primary = {'库存总览':inventory_overview(tables,as_of), '调整导入说明':tables['调整导入说明']}
    for name in ('账户库存差异','账户建议调整','建议调整汇总','汇总股票持仓'):
        if name in tables:
            primary[name] = tables[name]
    result=finish(root,'库存_'+as_of,{**primary,**tables},
        f'库存截止日={as_of}；最新成交日={latest}。'
        '库存累计至指定日，完全按双回报；指数份数、点位、金额直接取互换回报。'
        '股票支持原始现货委托明细或旧股票回报；现货明细按币种、指数、方向、客户和金额唯一配对日间/隔夜回报，客户取正式交易对手。'
        '多笔备注可以合并对应一行隔夜成交，不能唯一分配时停止；两边原金额及差额均保留。'
        '剩余名义本金按客户、指数FIFO核销正式原币金额，批次和核销明细另表列示；净成交流出不是本金。'
        '历史回补及金额偏差保留在核对表；当前提示仅按最新理论和真实总持仓；仅从指定核对日本地清单缓存计算理论股数和调整建议，不取行情、不自动下单。'
        '每次生成按证券净额的建议汇总。可导入文件要求提供本日系统持仓并主动开启导出，避免用旧流水重复下单。',output_dir)
    result.files.extend(adjustment_files)
    return result


def baskets(root,as_of,codes=None,refresh=False,*,skip_unmapped=False):
    from .website import ensure_snapshot
    from .index_reference import load_index_basket,UnmappedSecurityError
    folder = Path(root)/'缓存/网站'
    snapshot = ensure_snapshot(folder,as_of,refresh=refresh)
    available,excluded = snapshot.index_catalog
    requested = list(available) if codes is None else list(codes)
    if not requested: raise ValueError('没有需要读取的指数')
    output,records = {},list(excluded) if codes is None else []
    for code in requested:
        try:
            basket,date,sources = load_index_basket(code,as_of,folder,snapshot=snapshot)
        except UnmappedSecurityError as error:
            if not skip_unmapped or codes is not None: raise
            item=available[code]
            records.append({'指数代码':code,'供应商':item['provider'],'清单日期':item['date'],
                '测算日期':as_of,'文件':item['path'],'未映射证券代码':'；'.join(error.tickers),
                '未映射原因':str(error),'读取状态':'未测算：整个指数未映射，未生成可用额度'})
            continue
        basket.attrs['清单日期'] = date
        # 计算清单没有指数全称，展示使用完整代码，不另读收益类型配套文件。
        name = code
        basket.attrs['指数名称'] = name
        output[code] = basket
        records.extend({'指数代码':code,**r} for r in sources)
    if not output: raise ValueError('没有可读取的指数：请核对未映射证券代码及有效清单')
    return output,pd.DataFrame(records)


def currency_by_code(frame,code_column):
    """同一指数/证券只允许一种原币；旧回报默认USD。"""
    if frame is None or frame.empty: return {}
    data=frame[[code_column]].copy()
    data['币种']=frame['币种'].fillna('USD') if '币种' in frame else 'USD'
    data['币种']=data['币种'].astype(str).str.strip().str.upper()
    if not data['币种'].isin(['USD','HKD']).all():
        raise ValueError('业务库存含不支持的原币')
    if data.groupby(code_column)['币种'].nunique().gt(1).any():
        raise ValueError(f'同一{code_column}出现多个币种，需拆分核对')
    return data.drop_duplicates(code_column).set_index(code_column)['币种'].to_dict()


def require_supported_basket(code,basket):
    currencies=set(basket['报价币种'])
    if len(currencies)!=1 or not currencies.issubset({'USD','HKD'}):
        raise ValueError(f'{code}包含非美元/港元报价或混合币种成分，当前仅支持单一USD/HKD指数。')
    return next(iter(currencies))


def hk_rates(root,as_of=None):
    from .fx import hk_fx_rates
    return hk_fx_rates(Path(root)/'缓存/汇率',as_of=as_of)


def tracking(root,as_of,*,report_dir='',refresh_web=False,refresh_quotes=False,
             index_close_file='',stock_close_file='',dividend_file='',quote_source='tencent',bbg_host='localhost',bbg_port=8194,output_dir=''):
    from .tracking import value_and_track
    from .fx import ValuationFXUnavailable
    from .market import closing_prices
    as_of = day(required(as_of,'跟踪估值日 AS_OF'))
    data = reports(root,as_of,report_dir)
    holdings = build_holdings(data)
    client_positions = holdings['客户指数持仓']
    codes = list(client_positions.loc[client_positions['指数份数'].ne(0),'指数代码'].drop_duplicates())
    loaded,sources = baskets(root,as_of,codes,refresh_web) if codes else ({},pd.DataFrame(columns=['指数代码','文件']))
    components,stock_links,expected_stock_markets = [],{},{}
    index_currencies=currency_by_code(data.index_trades,'指数代码')
    stock_currencies=currency_by_code(pd.concat([data.stock_trades,data.adjustment_trades],ignore_index=True)
        if data.adjustment_trades is not None and not data.adjustment_trades.empty else data.stock_trades,'证券代码')
    for code,basket in loaded.items():
        native=require_supported_basket(code,basket)
        if index_currencies.get(code,native)!=native:
            raise ValueError(f'{code}正式回报币种与清单报价币种不符')
        for _,row in basket.iterrows():
            ticker = row['证券代码']
            symbol = component_symbol(ticker)
            if symbol in stock_links and stock_links[symbol]!=ticker: raise ValueError('同名证券存在不同清单链接')
            stock_links[symbol] = ticker
            if stock_currencies.setdefault(symbol,native)!=native:
                raise ValueError(f'{symbol}股票成交币种与清单报价币种不符')
            if row.get('清单交易市场') in {'粉单市场','港交所'}:
                expected_stock_markets[symbol]=row['清单交易市场']
            components.append({'指数代码':code,'证券代码':symbol,'证券名称':row['证券简称'],
                '每份指数股数':row['清单股数'],'清单日期':basket.attrs['清单日期'],'币种':native})
    client_stocks = holdings['客户指数股票持仓']
    for symbol in client_stocks.loc[client_stocks['证券数量'].ne(0),'证券代码'].unique():
        stock_links.setdefault(symbol,symbol+' HK Equity' if stock_currencies.get(symbol)=='HKD' else us_quote_symbol(symbol)+' US Equity')
    all_stocks=holdings['汇总股票持仓']
    for symbol in all_stocks.loc[all_stocks['证券数量'].ne(0),'证券代码'].unique():
        stock_links.setdefault(symbol,symbol+' HK Equity' if stock_currencies.get(symbol)=='HKD' else us_quote_symbol(symbol)+' US Equity')
    manual = resolve(root,index_close_file,index_close_file) if index_close_file else ''
    manual_stocks = resolve(root,stock_close_file,stock_close_file) if stock_close_file else ''
    suppliers={code:basket.attrs.get('校验口径',{}).get('供应商') for code,basket in loaded.items()}
    use_hk='HKD' in set(index_currencies.values())|set(stock_currencies.values())
    quote_options={'stock_currencies':stock_currencies,'index_currencies':index_currencies} if use_hk else {}
    iq,sq = closing_prices(root,as_of,codes,stock_links,refresh=refresh_quotes,manual_indices=manual,
                          manual_stocks=manual_stocks,quote_source=quote_source,host=bbg_host,port=bbg_port,
                          allow_missing_indices=True,supplier_indices=suppliers,
                          expected_stock_markets=expected_stock_markets,**quote_options)
    components = pd.DataFrame(components,columns=['指数代码','证券代码','证券名称','每份指数股数','清单日期','币种'])
    fx, rates, warning = {}, {}, ''
    if use_hk:
        try:
            fx=hk_rates(root,as_of)
            rates['HKD']=fx['HKD/USD']['rate']
        except ValuationFXUnavailable as error:
            warning=(f'缺少{as_of}同日HKD/USD，港元原币损益见「各币种损益」，美元折算和跨币种合计留空。'
                     f'请联网重跑或复制同日 缓存/汇率/HKD_FX_{as_of}.json 后重跑。')
            fx_issue={'估值日':as_of,'币对':'HKD/USD','说明':warning,'缺失原因':str(error)}
    tables = value_and_track(data,components,iq,sq,as_of,fx_to_usd=rates,allow_missing_fx=bool(warning))
    if fx: tables['估值汇率']=pd.DataFrame(list(fx.values()))
    if warning: tables['缺失估值汇率']=pd.DataFrame([fx_issue])
    missing_indices=sorted(set(codes)-set(iq['指数代码']))
    unavailable=iq.attrs.get('未取到点位原因',{})
    tables['缺失指数收盘']=pd.DataFrame([{'指数代码':code,'估值日':as_of,
        '缺失原因':unavailable.get(code,'缺少同日供应商收盘点位'),
        '说明':'指数估值及相关业务盈亏留空，可通过INDEX_CLOSE_FILE补齐。'} for code in missing_indices],
        columns=['指数代码','估值日','缺失原因','说明'])
    from .dividend_reporting import add_dividends
    add_dividends(root,tables,data,as_of,custom=dividend_file,fx=rates)
    if data.raw_checks is not None and not data.raw_checks.empty:
        tables['原始明细核对']=data.raw_checks.copy()
    close_column='收盘价格_原币' if use_hk else '收盘价格USD'
    tables['收盘行情'] = pd.concat([iq.rename(columns={'指数代码':'代码','参考点位':close_column}).assign(类型='指数'),
                                  sq.rename(columns={'证券代码':'代码','当前价格':close_column}).assign(类型='股票')],ignore_index=True)
    if use_hk:
        close=tables['收盘行情']
        close['币种']=close['币种'].fillna('USD')
        close['收盘价格USD']=pd.to_numeric(close[close_column],errors='coerce')*close['币种'].map({'USD':1,**rates})
    tables['成分依据'] = components
    tables['网站资料来源'] = sources
    pair_file = Path(root)/'输入/纠错配对.csv'
    if pair_file.is_file():
        from .hedge_adjustments import correction_pairs
        pair_digest = sha256(pair_file)
        tables['纠错成交核对'] = correction_pairs(data,pair_file,as_of)
        if pair_digest != sha256(pair_file):
            raise ValueError('读取期间纠错配对文件已变化，请重新运行')
        tables['来源文件'] = pd.concat([tables['来源文件'],pd.DataFrame([{
            '类型':'纠错成交配对','源文件':pair_file.name,'SHA256':pair_digest}])],ignore_index=True)
    front = {name:tables[name] for name in ('业务盈利','损益汇总','正股股息明细','缺失指数收盘','未分配调整损益','纠错成交核对',
                                            '汇总指数跟踪','逐股损益贡献') if name in tables and not tables[name].empty}
    return finish(root,'跟踪_'+as_of,{**front,**tables},warning+'独立重读双回报，使用指定日收盘价。对冲误差=股票市值−指数市值；'
        '绝对误差先在客户、指数、证券明细取绝对值再加总，bps以指数市值绝对值为分母；'
        '零指数市值的bps留空。成本按原回报金额移动加权平均，按日期及原回报行序处理；'
        '业务盈亏=正股对冲盈亏−客户指数盈亏，分别展示已实现、未实现及累计盈亏；'
        '已平仓历史继续保留。独立对冲调整及组合迁移按实际成交单列未分配损益，并在业务损益总览合计；'
        '客户/指数表仍仅含已归属成交，不把调整损益重复加到每个指数。迁移两边股数必须配平，净价差按实际金额计算。'
        '首页把已登记的正股毛股息计入税费前业务盈利；损益汇总和客户归属明细沿用交易价差。'
        '没有券商流水的股息按公告估算，未扣预扣税、手续费及融资借券费用。',output_dir)


def require_usd_basket(code,basket):
    if set(basket['报价币种'])!={'USD'}:
        raise ValueError(f'{code}包含非美元报价成分。当前行情、委托和跟踪只覆盖美元报价指数。')


def live_context(root,as_of,index_code,refresh_web,host,port,order_fields=False,*,quote_source='tencent'):
    code = str(required(index_code,'指数代码 INDEX_CODE')).strip().upper().removesuffix(' INDEX')
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9._-]*',code): raise ValueError('指数代码格式不正确')
    loaded,sources = baskets(root,as_of,[code],refresh_web)
    basket = loaded[code]
    native=require_supported_basket(code,basket)
    tickers = list(basket['证券代码'])
    if quote_source=='tencent':
        from .tencent import equity_snapshot
        quotes,warnings,started = equity_snapshot(tickers)
    elif quote_source=='bloomberg':
        from .index_reference import bloomberg_snapshot,validate_quote_dates
        has_otc = '清单交易市场' in basket and basket['清单交易市场'].eq('粉单市场').any()
        extra = ('NAME','EQY_PRIM_EXCH_SHRT','ID_MIC_PRIM_EXCH') if order_fields or has_otc else ('NAME',)
        if native=='HKD' and order_fields: extra=(*extra,'LOT_SIZE')
        quotes,warnings,started = bloomberg_snapshot(tickers+[code+' Index'],host,port,required_tickers=tickers,extra_fields=extra)
        validate_quote_dates(quotes,tickers,datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%d'))
    else:
        raise ValueError('行情来源须为tencent或bloomberg')
    if not quotes.reindex(tickers)['CRNCY'].eq(native).all():
        raise ValueError(f'{code}成分行情币种与{native}清单不一致')
    return code,basket,quotes,sources,warnings,started


def reference(root,as_of,index_code,*,refresh_web=False,quote_source='tencent',bbg_host='localhost',bbg_port=8194,output_dir=''):
    from .index_reference import calculate_index_reference
    as_of = day(required(as_of,'清单日期 AS_OF'))
    code,basket,quotes,sources,warnings,started = live_context(root,as_of,index_code,refresh_web,bbg_host,bbg_port,quote_source=quote_source)
    fx=hk_rates(root) if require_supported_basket(code,basket)=='HKD' else {}
    detail,summary = calculate_index_reference(basket,quotes,code+' Index',
        fx_to_usd={'HKD':Decimal(str(fx['HKD/CNY']['rate']))/Decimal(str(fx['USD/CNY']['rate']))} if fx else None)
    summary.update(指数代码=code,清单日期=basket.attrs['清单日期'],取价开始时间=str(started))
    tables={'参考点位':pd.DataFrame([summary]),'成分贡献':detail,
        '行情':quotes.reset_index(),'网站资料来源':sources,'行情提示':pd.DataFrame({'提示':warnings})}
    if fx: tables['汇率']=pd.DataFrame(list(fx.values()))
    return finish(root,'参考点位_'+code+'_'+as_of,tables,
        '使用最新成分股价格合成参考点位；AS_OF为清单选择日，不是历史估值日。历史收盘估值请使用持仓跟踪。',output_dir)


def orders(root,as_of,index_code,input_type,value,*,currency='USD',side='买入',price_type='MOC',short_sell='否',
           index_name='',refresh_web=False,quote_source='tencent',bbg_host='localhost',bbg_port=8194,output_dir=''):
    from .orders import calculate_orders,export_template
    from .order_template import read_template_markets
    as_of = day(required(as_of,'清单日期 AS_OF'))
    required(value,'委托金额或份数 VALUE')
    if side not in ('买入','卖出') or price_type not in ('市价','MOC') or short_sell not in ('是','否'):
        raise ValueError('请核对方向、价格类型或沽空标识')
    if side=='买入' and short_sell=='是': raise ValueError('买入不能标记沽空')
    if currency not in {'AUTO','USD','CNY','HKD'}: raise ValueError('金额币种限AUTO、USD、HKD或CNY')
    code,basket,quotes,sources,warnings,started = live_context(root,as_of,index_code,refresh_web,bbg_host,bbg_port,True,quote_source=quote_source)
    from .fx import latest_usd_cny
    native=require_supported_basket(code,basket)
    currency=native if currency=='AUTO' else currency
    multi_fx=hk_rates(root) if native=='HKD' or (input_type=='金额' and currency=='HKD') else {}
    fx = (multi_fx['USD/CNY'] if multi_fx else latest_usd_cny(Path(root)/'缓存/汇率')
          if input_type=='金额' and currency=='CNY' else None)
    template = Path(root)/'输入/境外委托导入模板.xlsx'
    detail,summary = calculate_orders(basket,quotes,code+' Index',input_type,value,currency,
        read_template_markets(template),usd_cny=fx['rate'] if fx else None,
        hkd_cny=multi_fx['HKD/CNY']['rate'] if multi_fx else None)
    summary['指数原币']=native
    folder = resolve(root,output_dir,'输出')
    stamp = datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%d_%H%M%S%f')
    stem = f'交易清单_{code}_{stamp}'
    output = folder/(stem+'.xlsx')
    record_path = folder/(stem+'_原单.json')
    export_template(detail,output,template,side,price_type,short_sell)
    exact = {r['证券代码']:str(r['清单股数']) for _,r in basket.iterrows()}
    saved = detail.to_dict('records')
    for row in saved: row['每份股数'] = exact[row['彭博代码']]
    record = {'schema':'tail-index-order-v2','指数代码':code,'指数名称':index_name or basket.attrs['指数名称'],
        '清单日期':basket.attrs['清单日期'],'方向':side,'价格类型':price_type,'输入类型':input_type,'输入值':str(value),
        '金额币种':currency,'生成时间':datetime.now(ZoneInfo('Asia/Taipei')).isoformat(),'取价开始时间':str(started),
        '委托文件':output.name,'委托SHA256':sha256(output),'汇率':multi_fx or fx,'指数原币':native,'计算摘要':summary,'成分明细':saved,
        '网站资料来源':sources.to_dict('records'),'行情':quotes.reset_index().to_dict('records'),'行情提示':warnings}
    try: atomic_json(record_path,record)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    tables = {'委托摘要':pd.DataFrame([{**summary,'指数代码':code,'方向':side,
        '汇率来源':multi_fx['HKD/CNY']['provider'] if multi_fx else fx['provider'] if fx else '无需换汇'}]),'委托核对':detail,'行情':quotes.reset_index()}
    if fx: tables['汇率'] = pd.DataFrame(list(multi_fx.values()) if multi_fx else [fx])
    return Result(tables,[output,record_path],'已按整数指数份数生成交易清单和原单记录；港股按实际每手股数四舍五入为整手，原单用于可选成交反算。')


def quota(root,as_of,*,gams_file='',report_dir='',missing_policy='zero',refresh_web=False,bbg_host='localhost',bbg_port=8194,output_dir=''):
    from .quota import QUOTA_CURRENCIES,calculate_quota,match_gams,load_quota_inventory,remaining_index_costs,quota_overview
    from .fx import latest_usd_cny,quota_cny_rate
    from .holdings import currency_map
    from .index_reference import positive_decimal
    as_of = day(as_of if as_of is not None and str(as_of).strip() else datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%d'))
    source = resolve(root,gams_file,'输入/GAMS/GAMS风控额度_'+as_of+'.xlsx')
    if not source.exists(): raise FileNotFoundError(f'缺少GAMS额度文件：{source}')
    source_date=re.search(r'(\d{8})',source.stem)
    if source_date and day(source_date[1])!=as_of:
        raise ValueError(f'GAMS文件日期{source_date[1]}与额度测算日期{as_of}不一致：{source.name}')
    raw = pd.read_excel(source,dtype=object)
    columns = {'证券代码','市场名称','理论可用'}
    if not columns.issubset(raw): raise ValueError('GAMS缺少证券代码、市场名称或理论可用')
    raw['证券代码'] = raw['证券代码'].astype(str).str.strip().str.upper()
    loaded,sources = baskets(root,as_of,None,refresh_web,skip_unmapped=True)
    unsupported=[]
    for code,basket in list(loaded.items()):
        currencies=set(basket['报价币种'])
        if not currencies or not currencies.issubset(QUOTA_CURRENCIES):
            unsupported.append({'指数代码':code,'清单日期':basket.attrs['清单日期'],
                                '报价币种':'、'.join(sorted(currencies)),'原因':'存在不支持的报价币种'})
            del loaded[code]
    if not loaded: raise ValueError('该日没有具备支持币种的有效指数清单')
    component_currencies = {code:set(basket['报价币种']) for code,basket in loaded.items()}
    index_trades,inventory_sources=load_quota_inventory(root,as_of,list(loaded),report_dir=report_dir,
                                                        component_currencies=component_currencies)
    inventory_currency = currency_map(index_trades,'指数代码',allowed_currencies=QUOTA_CURRENCIES)
    for code,currencies in component_currencies.items():
        if len(currencies)==1 and inventory_currency.get(code, next(iter(currencies))) not in currencies:
            raise ValueError(f'{code}库存回报币种与清单报价币种不一致，请核对后测算额度')

    needed = set().union(*component_currencies.values(),inventory_currency.values())
    today = datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y%m%d')
    fx_day = None if as_of==today else as_of
    multi_fx = hk_rates(root,fx_day) if 'HKD' in needed else {}
    historical_mixed_usd = fx_day and any(len(currencies)>1 and 'USD' in currencies
                                          for currencies in component_currencies.values())
    if multi_fx:
        fx = multi_fx['USD/CNY']
    elif historical_mixed_usd:
        fx = quota_cny_rate('USD',as_of=fx_day)
    else:
        fx = latest_usd_cny(Path(root)/'缓存/汇率')
    quotes = multi_fx or {'USD/CNY':fx}
    rates = {'USD':positive_decimal(fx['rate'],'USD/CNY')}
    if multi_fx:
        rates['HKD'] = positive_decimal(multi_fx['HKD/CNY']['rate'],'HKD/CNY')
    rate_errors = {}
    for currency in sorted(needed & {'JPY','KRW'}):
        pair = currency+'/CNY'
        try:
            quote = quota_cny_rate(currency,as_of=fx_day)
            if (quote.get('base'),quote.get('quote'))!=(currency,'CNY'):
                raise ValueError(f'来源币对与{pair}不符')
            rates[currency] = positive_decimal(quote.get('rate'),pair)
            quotes[pair] = quote
        except (OSError, ValueError, RuntimeError) as error:
            rate_errors[currency] = str(error)
    fx_issues = []
    for code,basket in list(loaded.items()):
        currencies = component_currencies[code]
        settlement = inventory_currency.get(code, next(iter(currencies)) if len(currencies)==1 else '未确认')
        missing = sorted((currencies | {settlement}) & rate_errors.keys())
        if missing:
            fx_issues.append({'指数代码':code,'状态':'待核对：缺少汇率','指数币种':settlement,
                              '成分报价币种':'、'.join(sorted(currencies)),'清单日期':basket.attrs['清单日期'],
                              '限制因素':'；'.join(f'{c}/CNY：{rate_errors[c]}' for c in missing)})
            del loaded[code]
    if not loaded:
        raise ValueError('没有具备所需汇率的指数：'+'；'.join(rate_errors.values()))
    index_trades = index_trades.loc[index_trades['指数代码'].isin(loaded)] if not index_trades.empty else index_trades
    msci=[code for code,b in loaded.items() if b.attrs['校验口径']['供应商']=='msci']
    solactive = [code for code,b in loaded.items() if b.attrs['校验口径']['供应商']=='solactive']
    ccx = [code for code,b in loaded.items() if b.attrs['校验口径']['供应商']=='ccx']
    parts = []
    for code,basket in loaded.items():
        b = basket.copy()
        b['彭博代码'] = b['证券代码']
        b['证券代码'] = b['证券代码'].str.split().str[0]
        b['指数代码'],b['指数名称'],b['清单日期'] = code,basket.attrs['指数名称'],basket.attrs['清单日期']
        parts.append(b)
    components = pd.concat(parts,ignore_index=True)
    components = match_gams(components,raw)
    components['人民币换算汇率'] = components['报价币种'].map(rates).astype(float)
    components['换算汇率_USD每原币'] = components['人民币换算汇率']/float(fx['rate'])
    components['调整后开盘参考价_USD']=components['调整后开盘参考价'].astype(float)*components['换算汇率_USD每原币']
    components['每份参考价值USD']=components['清单股数']*components['调整后开盘参考价_USD']
    components['参考点位']=components.groupby('指数代码')['每份参考价值USD'].transform('sum')
    components['权重']=components['每份参考价值USD']/components['参考点位']
    # 十进制原币参考价、股数和汇率直接计算，保证正好可做整数份时不会因浮点误差少一份。
    components['每份参考价值CNY'] = [
        Decimal(str(qty)) * Decimal(str(price)) * rates[currency]
        for qty, price, currency in components[['清单股数','调整后开盘参考价','报价币种']].itertuples(index=False,name=None)
    ]
    components['每份参考价值_原币']=components['清单股数']*components['调整后开盘参考价']
    inventory_costs=remaining_index_costs(index_trades,fx['rate'],native_cny=rates)
    occupied=inventory_costs.groupby('指数代码')['已占用成本CNY'].sum().to_dict()
    inventory_issues = {}
    if '额度核对提示' in inventory_sources:
        issues = inventory_sources.dropna(subset=['额度核对提示'])
        inventory_issues = issues.groupby('指数代码')['额度核对提示'].agg('；'.join).to_dict()
    table,checks = calculate_quota(components,float(rates['USD']),missing_policy,
        msci_indices=msci,solactive_indices=solactive,ccx_indices=ccx,
        occupied_cny={code:occupied.get(code,Decimal(0)) for code in [*msci,*solactive,*ccx]},
        inventory_issues=inventory_issues)
    native = {code:next(iter(component_currencies[code])) for code in loaded if len(component_currencies[code])==1}
    points = components.loc[components['指数代码'].isin(native)].groupby('指数代码')['每份参考价值_原币'].sum()
    table['指数币种'] = table['指数代码'].map({**native, **inventory_currency}).fillna('未确认')
    table['参考点位_原币'] = table['指数代码'].map(points)
    table['最大可做金额_原币'] = pd.to_numeric(table['最大可做份数'],errors='coerce')*table['参考点位_原币']
    exclusion_columns = ['指数代码','供应商','清单日期','测算日期','过期天数','剔除原因','文件']
    exclusions = pd.DataFrame(columns=exclusion_columns)
    if '剔除原因' in sources:
        exclusions = sources.loc[sources['剔除原因'].notna(),exclusion_columns].copy()
    unmapped_columns=['指数代码','供应商','清单日期','测算日期','文件','未映射证券代码','未映射原因','读取状态']
    unmapped=pd.DataFrame(columns=unmapped_columns)
    if '未映射原因' in sources:
        unmapped=sources.loc[sources['未映射原因'].notna(),unmapped_columns].copy()
    sources = pd.concat([sources,inventory_sources,pd.DataFrame([{'文件':source.name,'SHA256':sha256(source)}])],ignore_index=True)
    overview = quota_overview(table,checks,components)
    fx_problems = pd.DataFrame(fx_issues,columns=['指数代码','状态','指数币种','成分报价币种','清单日期','限制因素'])
    if fx_issues:
        overview = pd.concat([overview, fx_problems.reindex(columns=overview.columns)],ignore_index=True)
    return finish(root,'额度_'+as_of,{'额度总览':overview,'额度汇总':table,'限制标的核对':checks,'成分额度明细':components,
        '库存成本占用':inventory_costs,'指数成交流水':index_trades,'过期指数剔除':exclusions,'未映射指数':unmapped,
        '非美元指数':pd.DataFrame(unsupported,columns=['指数代码','清单日期','报价币种','原因']),
        '汇率异常':fx_problems,'汇率':pd.DataFrame(quotes.values()),'来源文件':sources},'支持USD、HKD、JPY和KRW成分，按成分证券代码及市场匹配GAMS；'
        '人民币占用按股票原币参考价×对应CNY汇率计算；'
        '最新清单距测算日超过7个自然日的指数自动剔除，明细列于过期指数剔除表。'
        '未知CCX证券代码仅隔离受影响的整个指数，列于未映射指数表，不输出其可用额度；其他资料校验错误仍停止。'
        '仅使用计算清单的每份股数和原币参考价格。每个指数独立测算完整篮子可新增份数，向下取整；'
        '各指数额度共享GAMS，按完整篮子逐指数独立测算。混合篮子逐股换算，不展示单一原币参考点位。'
        '混合篮子各币种和HKD、JPY、KRW的历史汇率采用指定日参考值。实际报价日期与来源见汇率页。缺少日元或韩元汇率的指数列为待核对。'
        '每个MSCI指数独立上限15亿元人民币，每个Solactive或CCX指数独立上限30亿元人民币。'
        'CCX成分明细保留清单原始证券代码。'
        '可新增额度取GAMS篮子上限与max(指数上限−未平仓成本占用,0)的较小值，再向下取整份数。'
        '指数库存直接累计截至测算日全部正式日间及隔夜回报，按客户和指数先进先出核销原币成交本金，'
        '将剩余本金的绝对值折算人民币后汇总。'
        '平仓释放成本而非减去卖出收入；GAMS本身为成分股剩余额度，不再扣一次股票库存。'
        '缺失处理='+missing_policy+'；负额度按0。',output_dir)


def daily_inverse(root,report_file,*,report_currency='AUTO',report_fx_to_usd=None,refresh_web=False,output_dir=''):
    from .fills import infer_report_groups
    from .index_reference import positive_decimal
    source = resolve(root,required(report_file,'股票回报 REPORT_FILE'),report_file)
    match = re.search(r'(\d{8})',source.stem)
    if not match: raise ValueError('股票回报文件名缺少业务日期')
    date = day(match[1]);digest = sha256(source)
    from .reports import rows,raw_execution_rows,execution_rows_for_day
    raw=rows(source)
    is_raw=bool(raw and '委托序号' in raw[0][1])
    audit=None
    report_currency=str(report_currency).strip().upper()
    if report_currency not in ('AUTO','USD','HKD','CNY','KRW'):
        raise ValueError('回报币种支持AUTO、USD、HKD、CNY、KRW')
    alias_path=Path(root)/'输入/客户映射.json'
    aliases=json.loads(alias_path.read_text(encoding='utf-8')) if alias_path.exists() else {}
    if is_raw:
        from .website import ensure_snapshot
        from .indexdata import discover_indices
        snapshot=ensure_snapshot(Path(root)/'缓存/网站',date,refresh=refresh_web)
        expired = []
        known=discover_indices(snapshot.directory,date,required_providers=(),exclude_stale=True,excluded=expired)
        known_codes = set(known) | {record['指数代码'] for record in expired}
        selected,other_days=execution_rows_for_day(source,date)
        stocks,audit=raw_execution_rows(source,date,known_codes,report_currency,source_rows=selected)
        if not other_days.empty: audit=pd.concat([audit,other_days],ignore_index=True)
        if stocks.empty: raise ValueError('原始委托明细中没有可反算的指数实际成交，请核对备注和成交数量')
        if '客户名称' in stocks:
            stocks['客户名称']=stocks['客户名称'].map(lambda v: aliases.get(v,v))
    else:
        stocks = stock_rows(source,date,aliases=aliases)
        if report_currency!='AUTO':
            from .reports import CURRENCY_FIELDS
            explicitly_labeled=bool(raw and any(k in raw[0][1] for k in CURRENCY_FIELDS))
            if explicitly_labeled and not stocks['币种'].eq(report_currency).all():
                raise ValueError('指定回报币种与旧格式源回报明确币种不符')
            stocks['币种']=report_currency
        elif '币种' not in stocks: stocks['币种']='USD'
    loaded,sources = baskets(root,date,stocks['指数代码'].unique(),refresh_web)
    for code,basket in loaded.items():
        if basket.attrs['清单日期']!=date:
            raise ValueError(f'{code}缺少成交日{date}清单，不能用{basket.attrs["清单日期"]}清单代替')
    tables = infer_report_groups(stocks,loaded)
    if audit is not None:
        tables['原始明细核对']=audit
        tables['已采用成交']=stocks
    currencies=sorted(set(stocks['币种'].fillna('USD')) if '币种' in stocks else {'USD'})
    rate_rows=[{'回报金额币种':ccy,'换算汇率_USD每原币':Decimal(1) if ccy=='USD' else None,
                '说明':'原币反算，未折算' if ccy!='USD' else '无需换汇'} for ccy in currencies]
    if report_fx_to_usd is not None:
        non_usd=[ccy for ccy in currencies if ccy!='USD']
        if len(non_usd)!=1: raise ValueError('指定单个汇率时须仅有一种非美元回报币种')
        ccy=non_usd[0];rate=positive_decimal(report_fx_to_usd,'1原币对应USD汇率')
        for table in tables.values():
            if '币种' not in table: continue
            mask=table['币种'].eq(ccy)
            for column in list(table.columns):
                if column.endswith('_'+ccy):
                    dest=column.removesuffix('_'+ccy)+'_USD'
                    if dest not in table: table[dest]=None
                    table.loc[mask,dest]=table.loc[mask,column].map(lambda v: None if pd.isna(v) else v*rate if isinstance(v,Decimal) else v*float(rate))
        rate_rows=[{**r,'换算汇率_USD每原币':rate,'说明':'参数区指定汇率'} if r['回报金额币种']==ccy else r for r in rate_rows]
    if sha256(source)!=digest: raise ValueError('读取期间股票回报已变化，请重新运行')
    tables['来源文件'] = pd.concat([pd.DataFrame([{'文件':source.name,'SHA256':digest}]),sources],ignore_index=True)
    if alias_path.exists():
        tables['来源文件']=pd.concat([tables['来源文件'],pd.DataFrame([{'文件':alias_path.name,'SHA256':sha256(alias_path)}])],ignore_index=True)
    tables['回报换算'] = pd.DataFrame(rate_rows)
    return finish(root,'成交反算_'+date,tables,
        '只读取当日股票回报或境外现货委托明细与当日成分清单，无需原单或互换回报。'
        '原始委托仅使用当日成交数量及成交金额，忽略累计字段；非指数业务和零成交逐行保留核对记录。'
        '新备注为指数代码_分笔号_客户名称；同指数同分笔号可分客户独立反算。旧备注客户留空，不推断归属。'
        '旧格式含客户的股票回报继续按客户、指数、备注、方向分笔；'
        '客户指数汇总按客户、指数和方向计算；指数汇总按指数及方向合并全部客户的股票金额和股数，重算逐股加权均价后合成点位。'
        '同批先成交后回补按净股数及净金额合成每股均价，原始买卖金额另列。不同备注的买卖分别汇总。'
        '成交份数按净金额/点位四舍五入（0.5进1）；缺少成分成交价时点位和份数留空。'
        '按原币分别反算，不混算港元和美元；不推断原委托完成情况，不写正式库存。',output_dir)


def inverse(root,report_file,order_record,remark,client,*,report_currency='AUTO',report_fx_to_usd=None,output_dir=''):
    from .fills import infer_index_price,prepare_inverse_trades
    from .hedge import execution_warnings
    from .index_reference import positive_decimal
    required(report_file,'股票回报 REPORT_FILE'); required(order_record,'原单记录 ORDER_RECORD')
    required(remark,'成交备注 REMARK'); required(client,'库存客户 CLIENT')
    source = resolve(root,report_file,report_file)
    path = resolve(root,order_record,order_record)
    record = json.loads(path.read_text(encoding='utf-8'))
    if record.get('schema')!='tail-index-order-v2': raise ValueError('请选择新交易清单生成的_原单.json')
    report_currency=str(report_currency).strip().upper()
    if report_currency=='AUTO': report_currency=record.get('指数原币','USD')
    if report_currency not in ('USD','CNY','KRW','HKD'): raise ValueError('回报金额币种仅支持USD、HKD、CNY、KRW')
    rate = Decimal(1)
    fx_basis = 'USD回报无需换算'
    if report_currency!='USD':
        if report_fx_to_usd is not None:
            rate = positive_decimal(report_fx_to_usd,'回报原币兑USD汇率')
            fx_basis = '参数区明确指定的原币兑USD汇率'
        else:
            saved_fx = record.get('汇率') or {}
            usd = saved_fx.get('USD/CNY',saved_fx)
            krw = saved_fx.get('KRW/CNY') or {}
            hkd = saved_fx.get('HKD/CNY') or {}
            usd_rate = positive_decimal(usd.get('rate'),'原单USD/CNY汇率；也可明确指定回报换算汇率')
            rate = ((positive_decimal(krw.get('rate'),'原单KRW/CNY汇率') if report_currency=='KRW'
                     else positive_decimal(hkd.get('rate'),'原单HKD/CNY汇率') if report_currency=='HKD' else Decimal(1))
                    /usd_rate)
            fx_basis = '原单保存的汇率；如成交另约汇率，请在参数区明确指定'
    order_name = str(record['委托文件'])
    if Path(order_name).name!=order_name: raise ValueError('原单委托文件路径不正确')
    if sha256(path.parent/order_name)!=record['委托SHA256']: raise ValueError('原委托文件内容已变化')
    match = re.search(r'(\d{8})',source.stem)
    if not match: raise ValueError('股票回报文件名缺少日期')
    date = day(match[1])
    if day(record['清单日期'])>date: raise ValueError('原单使用了成交日之后的清单')
    from .reports import parse_index_remark,rows,raw_execution_rows,execution_rows_for_day,CURRENCY_FIELDS
    parsed=parse_index_remark(remark)
    if parsed is None: raise ValueError('成交备注格式无效')
    alias_path=Path(root)/'输入/客户映射.json'
    aliases=json.loads(alias_path.read_text(encoding='utf-8')) if alias_path.exists() else {}
    raw=rows(source)
    is_raw=bool(raw and '委托序号' in raw[0][1])
    client=aliases.get(client,client)
    if is_raw:
        records,_=execution_rows_for_day(source,date)
        records=[(n,row) for n,row in records if (parse_index_remark(row.get('备注')) or (None,))[0]==record['指数代码']]
        stocks,_=raw_execution_rows(source,date,{record['指数代码']},
            currency='AUTO' if report_currency in {'USD','HKD'} else report_currency,source_rows=records)
        selected=stocks.loc[stocks['备注'].eq(parsed[1])].copy()
        if not selected['币种'].eq(report_currency).all():
            raise ValueError('原单回报币种与实际成交不符')
        # 缺备注客户时原单调用者已明确指定客户，仅用于反算，不作为正式库存归属。
        hints=selected['备注客户'].fillna('').map(lambda v:aliases.get(v,v))
        selected=selected.loc[hints.eq('')|hints.eq(client)].copy()
        selected['客户名称']=client
    else:
        stocks = stock_rows(source,date,aliases=aliases)
        selected = stocks.loc[stocks['备注'].eq(parsed[1])&stocks['客户名称'].eq(client)]
        if raw and any(k in raw[0][1] for k in CURRENCY_FIELDS) and not selected['币种'].eq(report_currency).all():
            raise ValueError('原单回报币种与源文件明确币种不符')
    if selected.empty: raise ValueError('未找到该备注和客户的股票成交')
    raw_selected = selected.copy()
    selected = prepare_inverse_trades(selected)
    if set(selected['指数代码'])!={record['指数代码']} or set(selected['买卖方向'])!={record['方向']}:
        raise ValueError('成交指数或方向与原单不同')
    basket = pd.DataFrame(record['成分明细'])
    if report_currency=='USD':
        basket['证券代码']=basket['证券代码'].map(us_trade_symbol)
    unknown = set(selected['证券代码'])-set(basket['证券代码'])
    if unknown: raise ValueError(f'成交证券不在原单：{unknown}')
    rows = []
    for _,r in basket.iterrows():
        group = selected.loc[selected['证券代码'].eq(r['证券代码'])]
        qty = sum(group['交易数量'],Decimal(0)); amount = sum(group['交易金额'],Decimal(0))
        rows.append({'证券代码':r['证券代码'],'交易市场':r['交易市场'],'委托方向':record['方向'],
                     '委托数量':r['委托数量'],'成交数量':qty,'成交均价':amount/qty if qty else 0,
                     '成交金额':amount})
    detail,summary = infer_index_price(pd.DataFrame(rows),basket,record['计算摘要']['指数份数'],allow_signed=True)
    if report_currency!='USD':
        # 先在回报原币中精确确定份数，再换算展示，避免换汇精度改变半份取整结果。
        for key in ('成交点位_USD','实际成交金额_USD','指数名义成交金额_USD','名义与股票成交金额差_USD'):
            summary[key.removesuffix('_USD')+'_'+report_currency] = summary[key]
            if summary[key] is not None: summary[key] *= rate
        detail['成交均价_原币'] = detail['成交均价_USD']
        detail['成交金额_原币'] = detail['成交金额_USD']
        for key in ('成交均价_USD','成交金额_USD','点位贡献','偏差金额_USD'):
            detail[key] *= float(rate)
    summary.update(指数代码=record['指数代码'],备注=remark,客户名称=client,币种=report_currency)
    return finish(root,f'成交反算_{record["指数代码"]}_{date}_{uuid4().hex[:6]}',
        {'反算结果':pd.DataFrame([summary]),'成分反算':detail,'已采用成交':raw_selected,
         '对冲检查':execution_warnings(raw_selected),
         '回报换算':pd.DataFrame([{'回报金额币种':report_currency,'换算汇率_USD每原币':rate,'换算依据':fx_basis}]),
         '来源文件':pd.DataFrame([
            {'文件':source.name,'SHA256':sha256(source)},{'文件':path.name,'SHA256':sha256(path)}])},
        '成交点位=原单每份股数×各股票实际成交均价之和；成交份数=股票总成交金额/成交点位，'
        '按0.5进1四舍五入为整数。缺少任何成分成交价时点位和份数均留空；'
        '整数名义金额差额与逐股对冲偏差分别列示，原计划份数仅作比较。'
        '正式库存份数和点位仍直接取互换回报。',output_dir)

"""按证券净额生成对冲建议；仅导出文件，不提交交易。"""
from copy import copy
from decimal import Decimal,InvalidOperation
from pathlib import Path
import re
import pandas as pd
from openpyxl import load_workbook
from .order_template import read_template_markets,normalize_template_market
from .symbols import us_trade_symbol

HEADERS=['证券代码','交易市场','委托方向','价格类型','委托价格','委托数量','金额','金额币种','沽空标识']
ORDER_COLUMNS=['证券代码','交易市场','委托方向','委托数量','沽空标识']


def integer(value,label):
    try: number=Decimal(str(value))
    except (InvalidOperation,TypeError,ValueError) as error:
        raise ValueError(f'{label}缺少有效数值') from error
    if not number.is_finite() or number!=number.to_integral_value():
        raise ValueError(f'{label}必须为有限整数股')
    return number


def plan_adjustments(target,current,markets,*,require_market=True):
    """证券层面目标减实际；卖出跨零时将平多与沽空分开，避免沽空标识错误。"""
    summary,orders=[],[]
    for ticker in sorted(set(target)|set(current)):
        actual=integer(current.get(ticker,0),ticker+'实际股数')
        goal=integer(target.get(ticker,0),ticker+'目标股数');delta=goal-actual
        market=normalize_template_market(ticker,markets.get(ticker))
        if delta and not market and require_market: raise ValueError(f'{ticker}缺少已核验的交易市场，不按证券后缀猜测')
        summary.append({'证券代码':ticker,'交易市场':market,'实际股数':actual,'理论取整股数':goal,
                        '建议方向':'买入' if delta>0 else '卖出' if delta<0 else '无需调整',
                        '建议调整股数':abs(delta),'建议净调整股数':delta,'调整后股数':actual+delta,
                        '调整后差额':actual+delta-goal})
        legs=[]
        if delta>0: legs=[('买入',delta,'否')]
        elif delta<0:
            close=min(max(actual,Decimal(0)),-delta)
            if close: legs.append(('卖出',close,'否'))
            if -delta>close: legs.append(('卖出',-delta-close,'是'))
        orders.extend({'证券代码':ticker,'交易市场':market,'委托方向':side,'委托数量':int(qty),'沽空标识':short}
                      for side,qty,short in legs)
    return pd.DataFrame(summary),pd.DataFrame(orders,columns=ORDER_COLUMNS)


def hk_lot_adjustment_orders(orders,lots):
    """只处理实际下单层：港股整手向零取整，不改变精确理论及真实库存。"""
    result=[];audit=[]
    for _,row in orders.iterrows():
        r=row.to_dict()
        if GAMS_market_is_hk(r['交易市场']):
            symbol=r['证券代码']
            qty=int(integer(r['委托数量'],symbol+'调整数量'))
            lot=int(integer(lots.get(symbol),symbol+'每手股数'))
            if lot<=0: raise ValueError(f'{symbol}缺少有效每手股数')
            export_qty=qty//lot*lot
            audit.append({'证券代码':symbol,'委托方向':r['委托方向'],'沽空标识':r['沽空标识'],
                '原建议股数':qty,'每手股数':lot,'实际导出股数':export_qty,'未导出零碎股数':qty-export_qty,
                '说明':'整手向零取整，零碎股不重复或超量委托'})
            if not export_qty: continue
            r['委托数量']=export_qty;r['手数单位']=lot;r['交易市场']='港交所'
        result.append(r)
    return pd.DataFrame(result,columns=list(dict.fromkeys([*orders.columns,'手数单位']))),pd.DataFrame(audit)


def GAMS_market_is_hk(market):
    from .quota import GAMS_MARKETS
    return GAMS_MARKETS.get(market)=='HK'


def export_adjustment_template(orders,output_path,template_path,price_type='MOC'):
    """与交易清单相同的原九列模板；允许同文件不同证券买卖，保留辅助页和下拉。"""
    if price_type not in {'MOC','市价'}: raise ValueError('建议调整价格类型支持MOC或市价')
    if orders.empty: raise ValueError('没有非零建议调整，不生成空导入表')
    orders=orders.copy()
    orders['交易市场']=[normalize_template_market(s,m) for s,m in zip(orders['证券代码'],orders['交易市场'])]
    allowed=read_template_markets(template_path)
    for _,r in orders.iterrows():
        if r['交易市场'] not in allowed: raise ValueError(f'{r["证券代码"]}交易市场不在原模板允许列表')
        if not re.fullmatch(r'[A-Z0-9][A-Z0-9./-]*',str(r['证券代码'])): raise ValueError('证券代码无效')
        if r['委托方向'] not in {'买入','卖出'} or r['沽空标识'] not in {'是','否'}: raise ValueError('方向或沽空标识无效')
        if r['委托方向']=='买入' and r['沽空标识']=='是': raise ValueError('买入不能标记沽空')
        if integer(r['委托数量'],'委托数量')<=0: raise ValueError('委托数量必须为正整数')
        if GAMS_market_is_hk(r['交易市场']):
            lot=integer(r.get('手数单位'),'港股每手股数')
            if lot<=0 or integer(r['委托数量'],'委托数量')%lot:
                raise ValueError(f'{r["证券代码"]}港股调整导出数量必须为整手')
    output_path=Path(output_path);output_path.parent.mkdir(parents=True,exist_ok=True)
    book=load_workbook(template_path)
    try:
        sheet=book['委托信息']
        if [c.value for c in sheet[1]]!=HEADERS: raise ValueError('模板列名或顺序变化，请先核对')
        styles=[copy(c._style) for c in sheet[2]]
        sheet.delete_rows(2,max(sheet.max_row-1,0))
        for n,(_,r) in enumerate(orders.iterrows(),2):
            values=[r['证券代码'],r['交易市场'],r['委托方向'],price_type,None,int(r['委托数量']),None,None,r['沽空标识']]
            for c,(value,style) in enumerate(zip(values,styles),1):
                cell=sheet.cell(n,c,value);cell._style=copy(style)
        with output_path.open('xb') as handle: book.save(handle)
    finally: book.close()
    return output_path


def theoretical_positions(positions,components):
    from decimal import ROUND_HALF_UP
    active=positions.loc[positions['指数份数'].ne(0)]
    present=set(components['指数代码']) if '指数代码' in components else set()
    missing=set(active['指数代码'])-present
    if missing: raise ValueError(f'缺少本日理论清单：{sorted(missing)}；仅保留库存核查，不生成完整调整建议')
    target={};raw={}
    for _,r in active.iterrows():
        for _,c in components.loc[components['指数代码'].eq(r['指数代码'])].iterrows():
            ticker=c['证券代码'];qty=Decimal(str(r['指数份数']))*Decimal(str(c['每份指数股数']))
            raw[ticker]=raw.get(ticker,Decimal(0))+qty
            target[ticker]=target.get(ticker,Decimal(0))+qty.quantize(Decimal(1),rounding=ROUND_HALF_UP)
    return target,raw


def retain_allocation_checks(tables):
    """未分配调整不改写客户账；归属差异不能作为另一张交易建议。"""
    old=tables.get('对冲持仓检查')
    if old is not None and '客户名称' in old:
        tables['客户归属核查']=old.rename(columns={'建议方向':'归属差异方向','建议调整股数':'归属差异股数'}).copy()
        tables['客户归属核查']['提示']='独立调整尚未分配客户/指数；仅核查归属记录，不据此下单'
        tables['对冲持仓检查']=pd.DataFrame(columns=['证券代码','实际股数','理论取整股数','建议方向','建议调整股数'])


def current_checks(tables,summary,raw=None,basis='业务汇总（含已成交独立调整）'):
    checks=summary.loc[summary['建议调整股数'].gt(0)].copy()
    if raw is not None: checks['理论股数']=checks['证券代码'].map(raw).fillna(0)
    checks['核对口径']=basis
    checks['提示']='当前净持仓与理论取整目标有差异，请核查后处理'
    tables['对冲持仓检查']=checks


def inventory_suggestions(root,as_of,tables,components,*,position_file='',portfolio='600180'):
    """流水建议每次生成；本日系统持仓另作账户建议，防止调仓后仍用旧流水重复下单。"""
    from .reports import rows,day,sha256
    from .quota import GAMS_MARKETS
    target,raw_target=theoretical_positions(tables['客户指数持仓'],components)
    markets={};groups={}
    if '市场组' in components:
        for _,c in components.iterrows(): groups.setdefault(c['证券代码'],set()).add(c['市场组'])
    otc_symbols = set(components.loc[components['清单交易市场'].eq('粉单市场'),'证券代码']) if '清单交易市场' in components else set()
    hk_symbols=set(components.loc[components['市场组'].eq('HK'),'证券代码']) if '市场组' in components else set()
    stocks=tables['股票成交']
    if '交易市场' in stocks:
        for _,r in stocks.sort_values(['日期','源行'],kind='stable').iterrows():
            if pd.notna(r.get('交易市场')):
                market=r['交易市场'];group=GAMS_MARKETS.get(market)
                if group is None: raise ValueError(f'{r["证券代码"]}缺少已核验市场组：{market}')
                groups.setdefault(r['证券代码'],set()).add(group)
                markets[r['证券代码']]=market
    if any(len(v)>1 for v in groups.values()): raise ValueError('同名证券存在跨市场组记录，请按市场拆分，不能按代码合并')
    # 已知粉单的旧回报可能仍记录为纳斯达克。仅兼容这个历史别名，
    # 其他交易所冲突必须核对，不能静默覆盖。不会改写原成交。
    def adjustment_market(ticker, market):
        if ticker in hk_symbols:
            if market is not None and GAMS_MARKETS.get(market)!='HK':
                raise ValueError(f'{ticker}港股清单与成交/持仓市场{market}冲突')
            return '港交所'
        if ticker not in otc_symbols:
            return market
        if market is not None and market not in {'粉单市场','Pink粉单市场','纳斯达克'}:
            raise ValueError(f'{ticker}清单粉单市场与成交/持仓市场{market}冲突，请核对')
        return '粉单市场'
    for ticker in otc_symbols|hk_symbols:
        markets[ticker]=adjustment_market(ticker, markets.get(ticker))
    current=tables['汇总股票持仓'].set_index('证券代码')['证券数量'].to_dict()
    summary,_=plan_adjustments(target,current,markets,require_market=False)
    tables['建议调整汇总']=summary
    unallocated=tables.get('独立调整成交')
    if unallocated is not None and not unallocated.empty:
        retain_allocation_checks(tables)
        current_checks(tables,summary,raw_target)
    if not position_file: return None,'业务汇总已计入真实独立调整；可导入的账户建议仍需本日系统持仓核对，未生成导入文件'
    path=Path(position_file)
    if not path.is_absolute(): path=Path(root)/path
    from zipfile import BadZipFile
    from openpyxl.utils.exceptions import InvalidFileException
    digest=sha256(path)
    try: records=rows(path)
    except (BadZipFile,InvalidFileException,OSError) as error:
        raise ValueError(f'无法读取系统持仓文件：{path.name}，请重新导出') from error
    needed={'日期','组合编号','证券代码','交易市场','证券类别','当前数量'}
    if not records or not needed.issubset(records[0][1]):
        raise ValueError(f'系统持仓缺少必要列：{sorted(needed-set(records[0][1]) if records else needed)}')
    account={};scope=set(target)|set(current)
    selected=[(n,r) for n,r in records if str(r.get('组合编号')).strip().removesuffix('.0')==str(portfolio)]
    if not selected: raise ValueError(f'系统持仓没有组合{portfolio}，不能按零持仓生成买单')
    for n,r in selected:
        if day(r['日期'])!=as_of: raise ValueError(f'组合持仓日期与建议调整日{as_of}不同，请重新导出本日持仓')
        market=str(r['交易市场']).strip()
        ticker=str(r['证券代码']).strip().upper()
        if GAMS_MARKETS.get(market)=='US': ticker=us_trade_symbol(ticker)
        if re.fullmatch(r'\d+\.0',ticker): ticker=ticker[:-2]
        if market=='韩国交易所' and ticker.isdigit(): ticker=ticker.zfill(6)
        if GAMS_MARKETS.get(market)=='HK' and ticker.isdigit(): ticker=ticker.zfill(5)
        if ticker not in scope: continue
        market_group=GAMS_MARKETS.get(market)
        if market_group is None or (ticker in groups and market_group not in groups[ticker]):
            raise ValueError(f'{ticker}系统持仓与指数/历史成交的市场组不同，不能混入跨市场持仓')
        if r.get('证券类别') not in {'股票','存托凭证','单市场ETF','跨市场ETF'}:
            raise ValueError(f'{ticker}账户持仓证券类别{r.get("证券类别")}未支持，不能默认为零持仓')
        if ticker in account: raise ValueError(f'{ticker}账户持仓存在重复或跨市场记录，请拆分核对')
        account[ticker]=integer(r['当前数量'],ticker+'账户持仓')
        markets[ticker]=adjustment_market(ticker,market)
    if sha256(path)!=digest:
        raise ValueError('读取期间系统持仓已变化，请重新运行')
    if unallocated is not None and not unallocated.empty:
        differences=[{'证券代码':t,'业务已入账股数':integer(current.get(t,0),t+'业务持仓'),
                      '系统文件股数':account.get(t,Decimal(0)),
                      '系统减业务股数':account.get(t,Decimal(0))-integer(current.get(t,0),t+'业务持仓')}
                     for t in sorted(scope) if account.get(t,Decimal(0))!=integer(current.get(t,0),t+'业务持仓')]
        if differences:
            tables['账户库存差异']=pd.DataFrame(differences)
            return None,'未生成导入：系统持仓与已入账成交不一致，请确认文件是否覆盖已完成调整及组合归集；不按差异重复下单'
    account_summary,orders=plan_adjustments({k:target.get(k,0) for k in scope},account,markets)
    tables['账户建议调整']=account_summary
    current_checks(tables,account_summary,raw_target,basis='本日系统账户实际持仓')
    tables['调整持仓来源']=pd.DataFrame([{'源文件':path.name,'SHA256':digest,'组合编号':portfolio,'持仓日':as_of}])
    return orders,'账户建议以本日系统持仓为准；需先完成内部调组合并更新持仓，再生成可导入文件'


def inventory_check_status(tables, position_file, portfolio):
    """可用数量以对应口径核对完成为前提；缺失、冲突时保留空值。"""
    ledger = tables.get('建议调整汇总')
    account = tables.get('账户建议调整')
    differences = tables.get('账户库存差异')
    result = {'核对依据':'成交回报（业务汇总）', '核对状态':'业务持仓核对未完成',
              '待核对证券数':None, '账户差异证券数':None}
    if ledger is None:
        return result
    source = ledger
    if position_file:
        result['核对依据'] = f'系统组合 {portfolio}'
        if differences is not None and not differences.empty:
            result['核对状态'] = '先核对账户库存差异'
            result['账户差异证券数'] = len(differences)
            return result
        if account is None:
            result['核对状态'] = '系统持仓核对未完成'
            return result
        source = account
        book_qty = ledger.set_index('证券代码')['实际股数']
        account_qty = account.set_index('证券代码')['实际股数'].reindex(book_qty.index)
        result['账户差异证券数'] = int(account_qty.ne(book_qty).sum())
    count = int(source['建议调整股数'].gt(0).sum())
    result['待核对证券数'] = count
    result['核对状态'] = '有持仓偏差' if count else '已对齐理论'
    return result

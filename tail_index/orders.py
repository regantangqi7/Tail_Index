"""整数股委托计算与原导入模板导出。"""
from copy import copy
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
import pandas as pd
from openpyxl import load_workbook
from tail_index.index_reference import calculate_index_reference, positive_decimal
from tail_index.order_template import read_template_markets, resolve_order_identity

def calculate_orders(basket, quotes, index_ticker, input_type, value, currency, allowed_markets=None, *, usd_cny=None,krw_cny=None,hkd_cny=None):
    """成分股合成参考点位定份数；清单定股数；指数报价仅作对照。"""
    value = positive_decimal(value, '输入值')
    if basket.empty or basket['证券代码'].duplicated().any() or quotes.index.duplicated().any():
        raise ValueError('成分为空或代码重复。')

    fx_to_usd = {}
    exact_rates = {'USD':Fraction(1)}
    needed=set(quotes.reindex(basket['证券代码'])['CRNCY'])
    if input_type=='金额': needed.add(currency)
    for native,cny in [('KRW',krw_cny),('HKD',hkd_cny)]:
        if native in needed:
            cross = Fraction(positive_decimal(cny,f'{native}/CNY汇率'))/Fraction(positive_decimal(usd_cny,'USD/CNY汇率'))
            exact_rates[native]=cross
            fx_to_usd[native]=Decimal(cross.numerator)/Decimal(cross.denominator)

    def price(ticker):
        if ticker not in quotes.index:
            raise ValueError(f'缺少成分行情：{ticker}')
        quoted = quotes.loc[ticker,'CRNCY']
        if quoted not in {'USD',*fx_to_usd}:
            raise ValueError(f'{ticker} 币种{quoted}缺少明确汇率，需另行处理汇率。')
        return positive_decimal(quotes.loc[ticker, 'PX_LAST'], ticker)*fx_to_usd.get(quoted,Decimal(1))

    _,reference = calculate_index_reference(basket,quotes,index_ticker,fx_to_usd=fx_to_usd)
    index_price = reference['参考点位_USD']
    if input_type == '份数':
        if value!=value.to_integral_value():
            raise ValueError('指数份数必须为正整数，请在参数区填写整数份数')
        units = int(value)
        unrounded_units = value
        target_usd = units * index_price
    elif input_type == '金额' and currency in ['USD', 'CNY','KRW','HKD']:
        if currency == 'CNY' and usd_cny is None:
            raise ValueError('人民币金额订单缺少明确传入的USD/CNY汇率')
        # 精确比值定份，避免跨币种循环小数将整数份数向下误取。
        exact_point = sum(Fraction(Decimal(str(r['清单股数'])))*Fraction(Decimal(str(quotes.loc[r['证券代码'],'PX_LAST'])))
            *exact_rates[quotes.loc[r['证券代码'],'CRNCY']] for _,r in basket.iterrows())
        exact_target = (Fraction(value)/Fraction(positive_decimal(usd_cny,'USD/CNY汇率'))
                        if currency=='CNY' else Fraction(value)*exact_rates[currency])
        target_usd = Decimal(exact_target.numerator)/Decimal(exact_target.denominator)
        ratio = exact_target/exact_point
        unrounded_units = Decimal(ratio.numerator)/Decimal(ratio.denominator)
        units = ratio.numerator//ratio.denominator
        if units<1:
            raise ValueError('输入金额不足1份指数，向下取整为零份，无法生成委托')
    else:
        raise ValueError('输入类型只能为金额或份数；金额币种只能为USD、CNY、HKD或KRW。')

    rows = []
    for _, row in basket.iterrows():
        ticker = row['证券代码']
        expected_market = row.get('清单交易市场','')
        identity = resolve_order_identity(ticker,quotes.loc[ticker],allowed_markets,expected_market=expected_market)
        shares = positive_decimal(row['清单股数'], f'{ticker} 每份股数')
        stock_price = price(ticker)
        theoretical = units * shares
        lot=Decimal(identity.get('手数单位',1))
        quantity = int((theoretical/lot).quantize(Decimal('1'), rounding=ROUND_HALF_UP)*lot)
        if identity['交易市场']=='港交所' and quantity==0:
            raise ValueError(f'{ticker}本次理论{theoretical}股不足以形成整手；提高指数份数或单独确认零碎股')
        rows.append({'彭博代码':ticker, **identity,'清单交易市场':expected_market,
            '报价币种':quotes.loc[ticker,'CRNCY'],'最新参考价_原币':float(quotes.loc[ticker,'PX_LAST']),
            '每份股数':float(shares), '理论股数':float(theoretical), '委托数量':quantity,
            '参考金额_原币':float(quantity*Decimal(str(quotes.loc[ticker,'PX_LAST']))),
            '最新参考价_USD':float(stock_price), '参考金额_USD':float(quantity * stock_price),
            '取整金额差_USD':float((Decimal(quantity)-theoretical)*stock_price),
            '每份当前价值_USD':float(shares * stock_price)})
    detail = pd.DataFrame(rows)
    basket_value = sum(positive_decimal(r['清单股数'], '股数') * price(r['证券代码'])
                       for _, r in basket.iterrows())
    detail['当前参考权重'] = detail['每份当前价值_USD'] / float(basket_value)
    summary = {'定份参考点位_USD':index_price,
               '彭博指数对照价_USD':reference['彭博指数对照价_USD'], '指数份数':units, '目标金额_USD':target_usd,
               '取整前理论份数':unrounded_units,'指数份数取整方式':'向下取整' if input_type=='金额' else '直接输入整数份数',
               '整数份数对应金额_USD':units*index_price,'份数取整差额_USD':units*index_price-target_usd,
               '每份篮子当前价值_USD':basket_value,
               '参考与彭博指数价差比例':reference['相对彭博指数价差比例'],
               '预计委托金额_USD':sum(Decimal(int(r['委托数量']))*price(r['彭博代码']) for _,r in detail.iterrows())}
    summary['预计金额偏差_USD'] = summary['预计委托金额_USD'] - target_usd
    for native in ('KRW','HKD'):
        if set(detail['报价币种'])=={native}:
            native_point = sum(Decimal(str(r['清单股数']))*Decimal(str(quotes.loc[r['证券代码'],'PX_LAST']))
                               for _,r in basket.iterrows())
            native_target = value if input_type=='金额' and currency==native else (
                units*native_point if input_type=='份数' else target_usd/fx_to_usd[native])
            summary.update({f'定份参考点位_{native}':native_point,f'目标金额_{native}':native_target,
                            f'整数份数对应金额_{native}':units*native_point,
                            f'预计委托金额_{native}':sum(Decimal(int(r['委托数量']))*Decimal(str(quotes.loc[r['彭博代码'],'PX_LAST'])) for _,r in detail.iterrows())})
    return detail, summary


def export_template(detail, output_path, template_path, side, price_type, short_sell):
    """保留原工作表、列名、下拉选项和样式，只替换委托信息中的示例行。"""
    if side not in ['买入','卖出'] or price_type not in ['市价','MOC'] or short_sell not in ['是','否']:
        raise ValueError('本版支持买入/卖出、市价/MOC、是/否沽空标识。')
    if side == '买入' and short_sell == '是':
        raise ValueError('买入不能标记沽空。')
    if not template_path.exists():
        raise FileNotFoundError('请检查输入目录中的境外委托导入模板.xlsx。')
    if output_path.exists():
        raise FileExistsError(f'输出文件已存在，未覆盖：{output_path.name}')
    orders = detail.loc[detail['委托数量'].gt(0)]
    if orders.empty:
        raise ValueError('全部股票取整后均为0股，无法生成委托。')
    allowed = read_template_markets(template_path)
    for _,row in orders.iterrows():
        identity = resolve_order_identity(row['彭博代码'],
            {'ID_MIC_PRIM_EXCH':row.get('主交易所MIC'),'EQY_PRIM_EXCH_SHRT':row.get('彭博主交易所'),
             '行情来源':row.get('行情来源'),'腾讯代码':row.get('腾讯代码'),
             'CRNCY':row.get('报价币种'),'手数单位':row.get('手数单位'),'LOT_SIZE':row.get('手数单位')},allowed,
             expected_market=row.get('清单交易市场'))
        if identity['交易市场']=='港交所' and int(row['委托数量'])%identity['手数单位']:
            raise ValueError(f'{row["证券代码"]}委托数量不是整手')
        if row['证券代码']!=identity['证券代码'] or row['交易市场']!=identity['交易市场']:
            raise ValueError(f"{row['证券代码']}的导出标的/市场与行情核对结果不一致。")
    workbook = load_workbook(template_path)
    sheet = workbook['委托信息']
    headers = ['证券代码','交易市场','委托方向','价格类型','委托价格',
               '委托数量','金额','金额币种','沽空标识']
    if [c.value for c in sheet[1]] != headers:
        raise ValueError('原模板列名或顺序发生变化，请先核对。')
    styles = [copy(c._style) for c in sheet[2]]
    sheet.delete_rows(2, max(sheet.max_row-1, 0))
    for row_number, (_,row) in enumerate(orders.iterrows(), 2):
        values = [row['证券代码'],row['交易市场'],side,price_type,None,
                  int(row['委托数量']),None,None,short_sell]
        for column, (value,style) in enumerate(zip(values,styles), 1):
            cell = sheet.cell(row_number,column,value)
            cell._style = copy(style)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # 独占创建，避免同名文件被另一次运行覆盖。
    with output_path.open('xb') as file:
        workbook.save(file)
    workbook.close()


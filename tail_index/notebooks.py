"""一致的Notebook定义与结果显示；维护时运行 python -m tail_index.notebooks。"""
from pathlib import Path

BOOTSTRAP = '''from pathlib import Path
import sys
import importlib

_cwd = Path.cwd().resolve()
ROOT = next((p for p in (_cwd, *_cwd.parents, _cwd / "Tail_Index")
             if (p / "tail_index" / "api.py").is_file()), None)
if ROOT is None:
    raise FileNotFoundError("请从Tail_Index文件夹打开Notebook")
sys.path.insert(0, str(ROOT)) if str(ROOT) not in sys.path[:1] else None
# 重新载入本项目代码，避免旧Jupyter内核保留升级前接口。
for _name in list(sys.modules):
    if _name == "tail_index" or _name.startswith("tail_index."):
        del sys.modules[_name]
importlib.invalidate_caches()
from tail_index import api
from tail_index.notebooks import show
'''

SPECS = [
    ('01_库存管理', '打开「库存总览」查看各客户的指数净份数及原币 FIFO 剩余本金。核对日期、持仓依据和待核对证券数见「调整导入说明」。',
'''AS_OF = None                   # 自动取最新成交日；历史截止日可填YYYYMMDD
REPORT_DIR = "输入/成交回报"      # 现货委托明细与隔夜回报；保留完整历史
OUTPUT_DIR = "输出"              # 同日期重跑替换同一份库存表
ADJUSTMENT_AS_OF = None          # None随本次截止日；AS_OF=None时使用台北当天清单
POSITION_FILE = ""              # 生成可导入文件前提供本日境外组合证券；独立调仓后重新导出
EXPORT_ADJUSTMENT_IMPORT = False # 先完成内部调组合、更新持仓后才设True；日常先查看建议
ADJUSTMENT_PORTFOLIO = "600180"
ADJUSTMENT_PRICE_TYPE = "MOC"    # MOC / 市价
''',
     'api.inventory(ROOT, AS_OF, report_dir=REPORT_DIR, output_dir=OUTPUT_DIR, adjustment_as_of=ADJUSTMENT_AS_OF, position_file=POSITION_FILE, export_adjustment_import=EXPORT_ADJUSTMENT_IMPORT, adjustment_portfolio=ADJUSTMENT_PORTFOLIO, adjustment_price_type=ADJUSTMENT_PRICE_TYPE)'),
    ('02_持仓跟踪', '在首个参数格填写已收盘的估值日。首页展示含应计股息的业务盈利，并列出独立对冲调整、组合迁移及交易价差。逐笔股息见「正股股息明细」。',
'''AS_OF = ""                     # 必填，例如 "20261201"，按该日收盘估值
REPORT_DIR = "输入/成交回报"
INDEX_CLOSE_FILE = ""           # 可选CSV：指数代码、收盘点位、币种、价格日期、来源（美元旧表兼容）
STOCK_CLOSE_FILE = ""           # 可选CSV：证券代码、收盘价_原币、币种、价格日期、来源（美元旧表兼容）
DIVIDEND_FILE = ""              # 可选股息公告CSV，与内置公告及 输入/股息事件.csv 合并
REFRESH_WEB = False             # False优先使用该日网站资料缓存；缺少则自动下载
REFRESH_QUOTES = False          # False优先使用该日收盘行情缓存；缺少美股/港股价格则向腾讯补取
OUTPUT_DIR = "输出"
''',
     'api.tracking(ROOT, AS_OF, report_dir=REPORT_DIR, index_close_file=INDEX_CLOSE_FILE, stock_close_file=STOCK_CLOSE_FILE, dividend_file=DIVIDEND_FILE, refresh_web=REFRESH_WEB, refresh_quotes=REFRESH_QUOTES, output_dir=OUTPUT_DIR)'),
    ('03_交易清单', '临时交易可直接使用；金额订单向下取整指数份数，港股按腾讯实际每手股数取整，再生成原生委托模板；CCX的.OO标的自动识别为粉单市场并核验行情。导入后备注填写指数代码_分笔号_客户名称，同批回补沿用原备注。',
'''AS_OF = "20261026"             # 清单选择日；请改为本次业务所需日期
INDEX_CODE = ""                # 必填，例如 NU119053
INPUT_TYPE = "金额"            # 金额 / 份数（整数）
VALUE = None                   # 必填：正的金额或整数份数；金额换算份数向下取整
CURRENCY = "AUTO"              # AUTO=指数原币 / USD / HKD / CNY
SIDE = "买入"                  # 买入 / 卖出
PRICE_TYPE = "MOC"             # MOC / 市价
SHORT_SELL = "否"              # 是 / 否；买入不可设为是
INDEX_NAME = ""                # 可选显示名称，留空读取官方名称
REFRESH_WEB = False
OUTPUT_DIR = "输出"
''',
     'api.orders(ROOT, AS_OF, INDEX_CODE, INPUT_TYPE, VALUE, currency=CURRENCY, side=SIDE, price_type=PRICE_TYPE, short_sell=SHORT_SELL, index_name=INDEX_NAME, refresh_web=REFRESH_WEB, output_dir=OUTPUT_DIR)'),
    ('04_额度测算', '打开「额度总览」查看每个指数可新增的人民币金额、整份数量及限制因素。混合市场篮子按每只成分股的币种换算，报价日期与来源见「汇率」。',
'''AS_OF = None                   # 自动使用台北当天；历史日可填YYYYMMDD
GAMS_FILE = ""                 # 留空读取 输入/GAMS/GAMS风控额度_日期.xlsx
REPORT_DIR = "输入/成交回报"      # 累计全部历史日间/隔夜回报；不要求股票回报
MISSING_POLICY = "zero"        # zero：缺失额度按0；block：该指数结果留空
REFRESH_WEB = False
OUTPUT_DIR = "输出"
''',
     'api.quota(ROOT, AS_OF, gams_file=GAMS_FILE, report_dir=REPORT_DIR, missing_policy=MISSING_POLICY, refresh_web=REFRESH_WEB, output_dir=OUTPUT_DIR)'),
    ('05_参考点位', '按最新成分股行情合成当前参考点位；历史收盘估值使用持仓跟踪。',
'''AS_OF = "20261026"             # 清单选择日；不代表历史行情日
INDEX_CODE = ""                # 必填，例如 NU119053
REFRESH_WEB = False
OUTPUT_DIR = "输出"
''',
     'api.reference(ROOT, AS_OF, INDEX_CODE, refresh_web=REFRESH_WEB, output_dir=OUTPUT_DIR)'),
    ('06_成交反算', '支持境外现货委托明细：备注为指数代码_分笔号_客户名称，按客户分笔、客户指数汇总及全指数汇总反算，兼容旧备注和旧股票回报。',
'''REPORT_FILE = "输入/成交回报/境外现货委托明细20261102.xlsx"  # 唯一必填：日期从文件名读取
REPORT_CURRENCY = "AUTO"        # AUTO自动识别原币；旧回报可显式指定USD/HKD/KRW/CNY
REPORT_FX_TO_USD = None          # 默认原币反算无需换汇；可选指定1非美元原币对应USD
REFRESH_WEB = False             # 清单缺少时自动下载；True明确刷新
OUTPUT_DIR = "输出"
''',
     'api.daily_inverse(ROOT, REPORT_FILE, report_currency=REPORT_CURRENCY, report_fx_to_usd=REPORT_FX_TO_USD, refresh_web=REFRESH_WEB, output_dir=OUTPUT_DIR)'),
    ('07_收盘调仓', '在 MOC 截止前查看指数变更。动态审核表给出预计数量；正式通知给出可核对的变更股数。收盘日和截止时间请按供应商实施安排及当天券商要求填写。',
'''TRADE_DATE = ""                 # 经确认的调仓收盘日 YYYYMMDD，按市场当地日期
MARKET = "US"                   # US / HK
CUTOFF_AT = ""                  # 实际券商截止时间，含时区，如 2026-11-30T15:45:00-05:00；半日市请提前
REVIEW_FILE = ""                # 供应商动态审核XLSX或正式变更CSV；留空查看网站预警和近期股息
RECEIVED_AT = None              # 确认收到该版本的时间，含UTC偏移
DECISION_AT = None              # None实时；带时区的历史时点用于回放
REFRESH_WEB = False             # 当天截止前可设True更新网站目录；历史回放使用留存快照
REPORT_DIR = "输入/成交回报"
UNITS_FILE = ""                 # 盘中净份数CSV：指数代码、指数份数、冻结时间；留空使用前日库存
DIVIDEND_FILE = ""              # 可选补充股息公告CSV，查看本日及未来7日已知除息
HK_LOTS = {}                    # 港股已核实每手股数，示例 {"00700": 100}
EXPORT_IMPORT = False           # 在截止前生成已审核上市美股的MOC导入文件
ALLOW_ESTIMATED = False         # True表示也采用该版动态预案的预计股数，须在正式清单发布后核对尾差
POSITION_FILE = ""              # 当日目标组合的境外组合证券，导入时必填
PORTFOLIO = "600180"
ORDERS_CHECKED = False          # 已核对份数和仓位，确认本批由本组合承接，所有券商均无本批成交或挂单
OUTPUT_DIR = "输出"
''',
     'api.closing_rebalance(ROOT, TRADE_DATE, CUTOFF_AT, market=MARKET, review_file=REVIEW_FILE, received_at=RECEIVED_AT, decision_at=DECISION_AT, refresh_web=REFRESH_WEB, report_dir=REPORT_DIR, units_file=UNITS_FILE, dividend_file=DIVIDEND_FILE, lots=HK_LOTS, export_import=EXPORT_IMPORT, allow_estimated=ALLOW_ESTIMATED, position_file=POSITION_FILE, portfolio=PORTFOLIO, orders_checked=ORDERS_CHECKED, output_dir=OUTPUT_DIR)'),
]


def generate(root):
    import nbformat
    root = Path(root)
    for stem,description,params,call in SPECS:
        book = nbformat.v4.new_notebook()
        book.metadata['kernelspec'] = {'display_name':'Tail_Index (.venv)','language':'python','name':'tail-index'}
        book.metadata['language_info'] = {'name':'python'}
        book.cells = [
            nbformat.v4.new_markdown_cell(f'# {stem[3:]}\n\n{description}\n\n只修改下面的参数，再选择“运行全部”。各入口可独立使用。'),
            nbformat.v4.new_markdown_cell('## 1. 输入参数\n\n日期示例为2026-10-26。请按当前业务修改；所有路径支持项目内相对路径或完整路径。'),
            nbformat.v4.new_code_cell(params,metadata={'tags':['parameters']}),
            nbformat.v4.new_markdown_cell('## 2. 载入工具\n\n保持此格原样，运行全部时自动完成。'),
            nbformat.v4.new_code_cell(BOOTSTRAP,metadata={'jupyter':{'source_hidden':True}}),
            nbformat.v4.new_markdown_cell('## 3. 执行并查看结果\n\n结果保存在输出文件夹。必填项缺失或数据不完整时会明确提示。'),
            nbformat.v4.new_code_cell('result = '+call+'\nshow(result, ROOT)')]
        nbformat.validate(book)
        nbformat.write(book,root/(stem+'.ipynb'))


def _preview(title, frame, columns=None, limit=12):
    from IPython.display import Markdown, display
    if frame is None or frame.empty:
        return
    if columns:
        frame = frame[[col for col in columns if col in frame]]
    caption = f'（前 {limit} / {len(frame)} 行，完整明细见 Excel）' if len(frame)>limit else ''
    display(Markdown(f'**{title}**{caption}'))
    display(frame.head(limit).style.hide(axis='index').format(precision=2,thousands=',',na_rep='—',escape='html'))


def _show_files(result,root):
    from IPython.display import FileLink,display
    for path in result.files:
        try: label = str(Path(path).relative_to(root))
        except ValueError: label = str(path)
        display(FileLink(Path(label).as_posix(),result_html_prefix='文件：',result_html_suffix='<br>'))


def _show_daily_report(tables):
    from IPython.display import Markdown, display
    if '损益汇总' in tables:
        if '缺失估值汇率' in tables:
            display(Markdown('**估值未完成**　'+tables['缺失估值汇率'].iloc[0]['说明']))
            _preview('按原币核对业务损益',tables['各币种损益'].loc[tables['各币种损益']['项目'].eq('业务合计')],
                     ['币种','已实现盈亏_原币','未实现盈亏_原币','累计盈亏_原币'])
        _preview('含已登记股息的业务盈利（USD）',tables.get('业务盈利'),['项目','金额USD','说明'])
        summary = tables['损益汇总']
        if '口径' in summary:
            summary = summary[summary['口径'].isin(['业务合计','合计分项'])]
        _preview('交易价差损益分解（USD）',summary,
                 ['估值日','项目','已实现盈亏USD','未实现盈亏USD','累计盈亏USD','完整性'])
        missing = tables.get('缺失指数收盘')
        _preview('待补官方收盘点位，受影响的累计损益留空',missing,['指数代码','估值日','缺失原因'])
        overlay = tables.get('未分配调整损益')
        if overlay is not None and not overlay.empty:
            hedge = overlay.loc[overlay['调整类型'].eq('对冲调整')].sort_values('累计盈亏USD')
            _preview('独立调整持仓贡献（USD，已包含在实际正股合计）',hedge,
                     ['证券代码','净股数','调整净现金流USD','调整收盘市值USD','累计盈亏USD'],5)
        _preview('已配对纠错价差成本（原币，正值为成本）',tables.get('纠错成交核对'),
                 ['调整交易日','证券代码','币种','配对股数','原成交均价','调整成交均价','纠错价差成本_原币'])
        indices = tables.get('汇总指数跟踪')
        if indices is not None and '业务累计盈亏USD' in indices:
            _preview('逐指数损益贡献（已归属部分，USD）',indices.sort_values('业务累计盈亏USD'),
                     ['指数代码','币种','指数份数','业务累计盈亏USD'],5)
        _preview('请核查是否对冲有误',tables.get('对冲持仓检查'),
                 ['客户名称','指数代码','证券代码','实际股数','理论取整股数','建议方向','建议调整股数'],8)
        return
    if '额度总览' in tables:
        overview = tables['额度总览']
        _preview('当日可新增额度',overview)
        if '状态' in overview and len(overview)>12:
            remaining = overview.iloc[12:]
            _preview('其他需关注的额度',remaining[remaining['状态'].ne('可新增')],limit=8)
        counts = [f'{name} {len(tables[name])} 项' for name in ('过期指数剔除','未映射指数','非美元指数','汇率异常')
                  if name in tables and not tables[name].empty]
        if counts:
            display(Markdown('**测算范围**　'+'，'.join(counts).replace('非美元指数','不支持币种')+'。原因见 Excel 明细。'))
        if '状态' in overview:
            states=overview['状态'].value_counts()
            display(Markdown('**额度状态**　'+'，'.join(f'{name} {n} 项' for name,n in states.items())))
        return

    inventory = tables.get('库存总览')
    if inventory is not None and inventory.empty:
        display(Markdown('本次截止日没有未平客户指数份数。'))
    _preview('未平指数库存',inventory)
    status = tables['调整导入说明']
    _preview('本次库存核对',status,
             [c for c in ('建议调整日','目标组合','核对依据','核对状态','待核对证券数','账户差异证券数','导入状态') if c in status])
    diff = tables.get('账户库存差异')
    _preview('系统持仓与账面差异',diff)
    basis = tables.get('理论清单依据')
    if basis is not None and '读取状态' in basis:
        _preview('待补理论股数清单',basis[basis['读取状态'].fillna('').str.startswith('未采用')],
                 ['指数代码','读取状态'])
    account = '账户建议调整' in tables
    action = tables.get('账户建议调整' if account else '建议调整汇总')
    if action is None or action.empty:
        display(Markdown('完整核对结果尚未取得，暂不能判断是否需要调仓。'))
    elif '建议调整股数' in action:
        nonzero = action[action['建议调整股数'].gt(0)]
        if not nonzero.empty:
            _preview('请核查是否对冲有误 · '+('账户核对' if account else '业务账面核对'),nonzero,
                     ['证券代码','实际股数','理论取整股数','建议方向','建议调整股数'])
        elif diff is None or diff.empty:
            scope = '系统账户' if account else '业务账面'
            display(Markdown(f'{scope}已核对范围内股数已对齐，无需重复调仓。'))
    checks = tables.get('对冲持仓检查')
    if checks is not None and not checks.empty and ('客户名称' in checks or action is None or action.empty):
        _preview('请核查是否对冲有误 · 持仓明细',checks,
                 ['客户名称','指数代码','证券代码','实际股数','理论取整股数','建议方向','建议调整股数','提示'])


def show(result,root):
    import pandas as pd
    from IPython.display import display,Markdown
    if '收盘调仓' in result.tables:
        for name in ('收盘调仓','MOC调整汇总','近期股息提醒','变更预告','导入核对'):
            _preview(name,result.tables.get(name))
        _show_files(result,root)
        return
    if any(name in result.tables for name in ('损益汇总','额度总览','调整导入说明')):
        display(Markdown('**处理完成**'))
        _show_daily_report(result.tables)
        _show_files(result,root)
        return
    display(Markdown('**处理完成。** '+result.message))
    reconciliation = result.tables.get('双回报核对')
    if reconciliation is not None and '匹配依据' in reconciliation:
        variance = reconciliation.loc[reconciliation['匹配依据'].str.contains('对冲份数差异',na=False)]
        _preview('请核查指数份数与对冲差异',variance)
    if '委托摘要' in result.tables:
        summary = result.tables['委托摘要'].iloc[0]
        display(Markdown(f'**本次锁定指数份数：{summary["指数份数"]:,.0f} 份**\n\n'
            f'对应指数名义金额：{summary["整数份数对应金额_USD"]:,.2f} USD；'
            f'原输入折算金额：{summary["目标金额_USD"]:,.2f} USD。'
            '股票取整后的预计委托金额及差额见下方核对表。'))
        for native in ('HKD','KRW'):
            if f'定份参考点位_{native}' in summary:
                display(Markdown(f'**原币参考点位：{summary[f"定份参考点位_{native}"]:,.4f} {native}**\n\n'
                    f'整数份数对应金额：{summary[f"整数份数对应金额_{native}"]:,.2f} {native}；'
                    f'预计股票委托金额：{summary[f"预计委托金额_{native}"]:,.2f} {native}。'))
    if '反算结果' in result.tables:
        summary = result.tables['反算结果'].iloc[0]
        if pd.isna(summary['成交点位_USD']):
            display(Markdown('**无法反算成交点位和份数。** 缺少有效成交价的成分：'
                + '、'.join(summary['未成交成分']) + '。'))
        else:
            display(Markdown(f'**成交点位：{summary["成交点位_USD"]:,.8f}；'
                f'成交份数：{summary["成交份数"]:,.0f} 份**\n\n'
                f'股票实际成交金额：{summary["实际成交金额_USD"]:,.2f} USD；'
                f'指数名义成交金额：{summary["指数名义成交金额_USD"]:,.2f} USD；'
                f'名义金额减股票金额：{summary["名义与股票成交金额差_USD"]:,.2f} USD。'
                f' {summary["反算状态"]}。逐股对冲偏差见成分反算表。'))
            if '成交点位_KRW' in summary:
                display(Markdown(f'**原币成交点位：{summary["成交点位_KRW"]:,.8f} KRW**；'
                    f'股票实际成交金额：{summary["实际成交金额_KRW"]:,.2f} KRW。换算依据见回报换算表。'))
    _show_files(result,root)
    preview_count = 3 if '客户指数汇总' in result.tables else 2
    preview = list(result.tables.items())
    for name,table in preview[:preview_count]:
        display(Markdown(f'**{name}**（共 {len(table)} 行，预览前 10 行；完整内容见输出文件）'))
        display(table.head(10).style.format(precision=6,na_rep='—',escape='html'))


if __name__=='__main__': generate(Path(__file__).resolve().parents[1])

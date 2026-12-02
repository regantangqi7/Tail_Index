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
    ('01_库存管理', '客户及指数成交取日间/隔夜回报，实际股票取现货明细；新备注客户参与配对核验。USD/HKD原币FIFO列示剩余名义本金；仅提示当前未解决的净头寸偏差，有本日缓存时显示理论股数及建议调整股数。',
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
    ('02_持仓跟踪', '按指定日收盘价跟踪；新备注客户与日间/隔夜回报配对核验，原客户指数账保留，独立对冲调整及组合迁移真实成交单列未分配损益，并在损益汇总、各币种损益和指数贡献分解；汇总股票持仓含独立调整，客户归属暂不改写。',
'''AS_OF = "20261026"             # 收盘估值日；只接受该日价格
REPORT_DIR = "输入/成交回报"
INDEX_CLOSE_FILE = ""           # 可选CSV：指数代码、收盘点位、币种、价格日期、来源（美元旧表兼容）
STOCK_CLOSE_FILE = ""           # 可选CSV：证券代码、收盘价_原币、币种、价格日期、来源（美元旧表兼容）
REFRESH_WEB = False             # False优先使用该日网站资料缓存；缺少则自动下载
REFRESH_QUOTES = False          # False优先使用该日收盘行情缓存；缺少美股/港股价格则向腾讯补取
OUTPUT_DIR = "输出"
''',
     'api.tracking(ROOT, AS_OF, report_dir=REPORT_DIR, index_close_file=INDEX_CLOSE_FILE, stock_close_file=STOCK_CLOSE_FILE, refresh_web=REFRESH_WEB, refresh_quotes=REFRESH_QUOTES, output_dir=OUTPUT_DIR)'),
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
    ('04_额度测算', '逐股匹配GAMS。每个MSCI指数独立上限15亿元，Solactive或CCX独立上限30亿元，读取日间/隔夜回报按FIFO扣减未平仓原始本金，USD/HKD按对应日期汇率折人民币。',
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
]


def generate(root):
    import nbformat
    root = Path(root)
    for stem,description,params,call in SPECS:
        book = nbformat.v4.new_notebook()
        book.metadata['kernelspec'] = {'display_name':'Tail_Index (.venv)','language':'python','name':'tail-index'}
        book.metadata['language_info'] = {'name':'python'}
        book.cells = [
            nbformat.v4.new_markdown_cell(f'# {stem[3:]}\n\n{description}\n\n只修改下面的参数，再选择“运行全部”。六个入口可以独立使用，编号仅用于排列。'),
            nbformat.v4.new_markdown_cell('## 1. 输入参数\n\n日期示例为2026-10-26。请按当前业务修改；所有路径支持项目内相对路径或完整路径。'),
            nbformat.v4.new_code_cell(params,metadata={'tags':['parameters']}),
            nbformat.v4.new_markdown_cell('## 2. 载入工具\n\n保持此格原样，运行全部时自动完成。'),
            nbformat.v4.new_code_cell(BOOTSTRAP,metadata={'jupyter':{'source_hidden':True}}),
            nbformat.v4.new_markdown_cell('## 3. 执行并查看结果\n\n结果保存在输出文件夹。必填项缺失或数据不完整时会明确提示。'),
            nbformat.v4.new_code_cell('result = '+call+'\nshow(result, ROOT)')]
        nbformat.validate(book)
        nbformat.write(book,root/(stem+'.ipynb'))


def show(result,root):
    import pandas as pd
    from IPython.display import display,Markdown,FileLink
    display(Markdown('**处理完成。** '+result.message))
    shown=set()
    tracking='损益汇总' in result.tables
    inventory_or_tracking='调整导入说明' in result.tables or tracking or '客户指数跟踪' in result.tables
    if tracking:
        display(Markdown('## 损益分解（USD）——正股、客户指数反向及独立调整'))
        display(result.tables['损益汇总'].style.format(precision=2,na_rep='—',escape='html'))
        shown.add('损益汇总')
        if '各币种损益' in result.tables:
            display(Markdown('**各币种原币损益与折算**（不同原币不得直接加总）'))
            display(result.tables['各币种损益'].style.format(precision=2,na_rep='—',escape='html'))
            shown.add('各币种损益')
        by_index=result.tables.get('汇总指数跟踪')
        if by_index is not None and not by_index.empty and '业务累计盈亏USD' in by_index:
            cols=[c for c in ('指数代码','指数名称','指数份数','币种','业务累计盈亏USD',
                '业务已实现盈亏USD','业务未实现盈亏USD','正股累计盈亏USD','指数累计盈亏USD','持仓状态') if c in by_index]
            ranked=by_index[cols].sort_values('业务累计盈亏USD',na_position='last')
            display(Markdown('**逐指数损益贡献（亏损优先）**：客户指数盈亏为客户方向，业务贡献=正股盈亏−客户指数盈亏；独立调整另列。'))
            display(ranked.style.format(precision=2,na_rep='—',escape='html'))
            shown.add('汇总指数跟踪')
        by_stock=result.tables.get('逐股损益贡献')
        if by_stock is not None and not by_stock.empty:
            cols=[c for c in ('证券代码','币种','股票合计累计盈亏USD','已归属股票累计盈亏USD',
                              '独立对冲调整累计盈亏USD','组合迁移累计盈亏USD',
                              '股票合计已实现盈亏USD','股票合计未实现盈亏USD') if c in by_stock]
            display(Markdown('**逐股损益贡献（亏损优先，前15项）**：已归属正股与独立调整合并，完整结果见Excel。'))
            display(by_stock[cols].head(15).style.format(precision=2,na_rep='—',escape='html'))
            shown.add('逐股损益贡献')
    missing_indices=result.tables.get('缺失指数收盘')
    if missing_indices is not None and not missing_indices.empty:
        display(Markdown('**部分指数缺少官方收盘点位。** 指数估值及相关盈亏留空。正股估值、已实现盈亏及持仓数量照常显示。'))
        display(missing_indices.style.format(na_rep='—',escape='html'))
    unmapped=result.tables.get('未映射指数')
    if unmapped is not None and not unmapped.empty:
        display(Markdown('**以下指数未完成额度测算。** 成分代码尚未映射，整个指数未生成可用额度；请核对后补充明确映射。其他指数的结果可查看额度汇总。'))
        display(unmapped.style.format(na_rep='—',escape='html'))
    reconciliation=result.tables.get('双回报核对')
    if not inventory_or_tracking and reconciliation is not None and '匹配依据' in reconciliation:
        variance=reconciliation.loc[reconciliation['匹配依据'].str.contains('对冲份数差异',na=False)]
        if not variance.empty:
            display(Markdown('**请核查指数份数与对冲差异。** 指数按隔夜回报入库，股票保留全部真实成交。'
                '下表反推份数仅为股票净金额÷隔夜点位后取整的核对值，不替代成交反算。'
                '具体买卖股数见当前建议调整；未执行的建议不会入账，实际调整后请补入现货明细，避免重复交易。'))
            display(variance.style.format(precision=6,na_rep='—',escape='html'))
    if '调整导入说明' in result.tables:
        display(Markdown('**建议调整与导入状态**'))
        display(result.tables['调整导入说明'].style.format(na_rep='—',escape='html'))
        conflict=result.tables.get('账户库存差异')
        if conflict is not None and not conflict.empty:
            display(Markdown('**账户与成交流水尚未对上。** 请更新覆盖已完成调仓的系统持仓，或核查剩余组合归集。以下差异仅供核对，不是买卖建议。'))
            display(conflict.style.format(precision=6,na_rep='—',escape='html'))
        for name in ('账户建议调整','建议调整汇总'):
            if name in result.tables:
                scope=('按本日系统实际持仓，是日常导入依据' if name=='账户建议调整' else
                       '按业务总持仓核对，已计入实际成交的独立对冲调整和配平迁移，不含未执行建议')
                display(Markdown(f'**{name}**：{scope}。按证券净额合并，客户间相反建议抵销；请勿重复提交。'))
                table=result.tables[name]
                available=not table.empty
                table=table.loc[table['建议调整股数'].gt(0)] if '建议调整股数' in table else table
                if table.empty:
                    display(Markdown('没有完整核对结果，暂不能判断是否需要调仓，请先处理上方缺失资料提示。' if not available else
                                     '业务成交流水已对齐理论，无需重复调仓；账户差异仍需核查。' if conflict is not None and not conflict.empty else
                                     '当前持仓已对齐理论取整目标，无需重复调仓。'))
                else: display(table.style.format(precision=6,na_rep='—',escape='html'))
    basis = result.tables.get('理论清单依据')
    if basis is not None and '读取状态' in basis:
        missing = basis.loc[basis['读取状态'].fillna('').str.startswith('未采用')]
        if not missing.empty:
            display(Markdown('**部分理论股数检查未完成。** 真实库存已保留，请补齐有效本日缓存后重跑。'))
            display(missing.style.format(na_rep='—',escape='html'))
    for name in ('对冲持仓检查','对冲检查'):
        table = result.tables.get(name)
        if table is not None and not table.empty:
            if name=='对冲检查':
                if inventory_or_tracking:
                    continue  # 历史成交核查仍完整保存在Excel，不能当成今天的风险提示。
                display(Markdown('**历史成交核查**：以下为发生时的原始买卖记录，不代表当前仍有对应缺口；当前调仓数量只看上方业务汇总或账户建议。'))
                display(table.style.format(precision=6,na_rep='—',escape='html'))
                continue
            display(Markdown(f'### 请核查是否对冲有误：{name}（{len(table)}项）\n\n'
                             '真实成交与净空头已保留。理论股数按剩余指数份数×所用清单每份股数计算，'
                             '可交易目标按四舍五入取整股；建议仅供核查，不会自动下单。'
                             '“待取得清单”表示缺少本日缓存，不能据此填入交易数量。'))
            display(table.style.format(precision=6,na_rep='—',escape='html'))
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
    for path in result.files:
        try: label = str(Path(path).relative_to(root))
        except ValueError: label = str(path)
        display(FileLink(label.replace('\\','/'),result_html_prefix='文件：',result_html_suffix='<br>'))
    if inventory_or_tracking:
        display(Markdown('历史交错成交与双回报差额完整保留在输出文件的核对表，不再作为当前调仓警告重复展示。'))
    preview_count = 3 if "客户指数汇总" in result.tables else 2
    preview=[(n,t) for n,t in result.tables.items() if n not in shown and (not tracking or n not in {'业务损益总览','对冲检查','双回报核对'})]
    for name,table in preview[:preview_count]:
        display(Markdown(f'**{name}**（共 {len(table)} 行，预览前 10 行；完整内容见输出文件）'))
        display(table.head(10).style.format(precision=6,na_rep='—',escape='html'))


if __name__=='__main__': generate(Path(__file__).resolve().parents[1])

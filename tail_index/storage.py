"""统一的浅层输出、原子替换与Excel显示。"""
from datetime import datetime, date
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
import math

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter


def json_value(value):
    if isinstance(value,dict): return {str(k):json_value(v) for k,v in value.items()}
    if isinstance(value,(tuple,list)): return [json_value(v) for v in value]
    if value is None or value is pd.NA or value is pd.NaT: return None
    if hasattr(value,'item'): return json_value(value.item())
    if isinstance(value,float) and not math.isfinite(value): return None
    if isinstance(value,(date,datetime,Decimal,Path)): return str(value)
    return value


def atomic_json(path,value):
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,temp = tempfile.mkstemp(dir=path.parent,suffix='.tmp')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as file:
            json.dump(json_value(value),file,ensure_ascii=False,indent=2,allow_nan=False)
        os.replace(temp,path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return path


def write_workbook(path,tables):
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    book = Workbook()
    book.remove(book.active)
    for name,frame in tables.items():
        sheet = book.create_sheet(name)
        sheet.append(list(frame.columns))
        for col in sheet[1]:
            col.fill = PatternFill('solid',fgColor='17365D')
            col.font = Font(color='FFFFFF',bold=True)
            col.alignment = Alignment(wrap_text=True,vertical='center')
        sheet.row_dimensions[1].height = 32
        for record in frame.itertuples(index=False,name=None):
            values = []
            for value in record:
                if value is None or (not isinstance(value,(list,dict)) and pd.isna(value)): value = None
                elif isinstance(value,Decimal): value = float(value)
                elif isinstance(value,pd.Timestamp): value = value.to_pydatetime().replace(tzinfo=None)
                elif isinstance(value,(dict,list,tuple)): value = json.dumps(value,ensure_ascii=False,default=str)
                elif hasattr(value,'item'): value = value.item()
                values.append(value)
            sheet.append(values)
            for cell in sheet[sheet.max_row]:
                # 回报中的文本仅为数据，不允许被Excel解释为公式。
                if isinstance(cell.value,str): cell.data_type = 's'
                elif isinstance(cell.value,(datetime,date)): cell.number_format = 'yyyy-mm-dd'
                elif isinstance(cell.value,(int,float)): cell.number_format = '#,##0.############'
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for i,col in enumerate(frame.columns,1):
            width = max([len(str(col))*1.6]+[min(48,len(str(v))*1.3) for v in frame.iloc[:80,i-1] if v is not None])
            sheet.column_dimensions[get_column_letter(i)].width = min(52,max(14,width+2))
    fd,temp = tempfile.mkstemp(dir=path.parent,suffix='.xlsx')
    os.close(fd)
    try:
        book.save(temp)
        book.close()
        try: os.replace(temp,path)
        except PermissionError as exc: raise PermissionError(f'请先关闭Excel中的{path.name}，再重新运行') from exc
    finally:
        Path(temp).unlink(missing_ok=True)
    return path

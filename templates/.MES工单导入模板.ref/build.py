try:
    import openpyxl
except ImportError:
    import subprocess
    import sys
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "openpyxl>=3.1.0"])
    import openpyxl

from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
from openpyxl.worksheet.datavalidation import DataValidation


def xl_color(css_hex: str) -> str:
    value = css_hex.removeprefix("#").upper()
    if len(value) != 6:
        raise ValueError(f"Expected #RRGGBB, got: {css_hex}")
    return "FF" + value


XL_PRIMARY = xl_color("#4472C4")
XL_LIGHT = xl_color("#D9E2F3")
XL_INPUT = xl_color("#FAFAFA")
XL_BORDER = xl_color("#BFBFBF")
XL_WHITE = xl_color("#FFFFFF")
XL_TEXT = xl_color("#1A1A1A")
XL_TITLE = xl_color("#2F5597")

thin_side = Side(style="thin", color=XL_BORDER)
thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
header_fill = PatternFill("solid", fgColor=XL_PRIMARY)
header_font = Font(name="微软雅黑", size=10, bold=True, color=XL_WHITE)
input_fill = PatternFill("solid", fgColor=XL_INPUT)
body_font = Font(name="微软雅黑", size=10, color=XL_TEXT)
center = Alignment(horizontal="center", vertical="center", wrap_text=True)
left = Alignment(horizontal="left", vertical="center", wrap_text=True)

wb = openpyxl.Workbook()
wb.properties.title = "MES工单导入模板"


def write_header(ws, headers, widths):
    for col_idx, (name, width) in enumerate(zip(headers, widths), start=1):
        cell = ws.cell(row=1, column=col_idx, value=name)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = center
        cell.border = thin_border
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = width
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "A2"


def style_input_area(ws, max_col, start_row=2, end_row=6):
    for row in range(start_row, end_row + 1):
        for col in range(1, max_col + 1):
            cell = ws.cell(row=row, column=col)
            cell.fill = input_fill
            cell.font = body_font
            cell.alignment = left
            cell.border = thin_border


def add_list_validation(ws, col_letter, options, start_row=2, end_row=100):
    dv = DataValidation(type="list", formula1='"' + ",".join(options) + '"', allow_blank=True)
    dv.error = "请从下拉列表中选择"
    dv.errorTitle = "输入无效"
    dv.prompt = "请选择：" + " / ".join(options)
    dv.promptTitle = "字段提示"
    ws.add_data_validation(dv)
    dv.add(f"{col_letter}{start_row}:{col_letter}{end_row}")


# Sheet 1: 工单导入
ws1 = wb.active
ws1.title = "工单导入"
headers1 = [
    "序号", "K3Cloud生产订单号", "MES工单编号", "产品编码", "产品名称", "规格型号",
    "计划数量", "单位", "计划开工日期", "计划完工日期", "生产车间", "工艺路线",
    "优先级", "状态", "客户", "备注",
]
widths1 = [6, 22, 18, 16, 18, 18, 12, 8, 16, 16, 14, 16, 10, 12, 16, 34]
write_header(ws1, headers1, widths1)
style_input_area(ws1, len(headers1))
for r in range(2, 7):
    ws1.cell(row=r, column=7).number_format = "#,##0"
    ws1.cell(row=r, column=9).number_format = "yyyy-mm-dd"
    ws1.cell(row=r, column=10).number_format = "yyyy-mm-dd"
add_list_validation(ws1, "M", ["高", "中", "低"])
add_list_validation(ws1, "N", ["待生产", "生产中", "已完工", "暂停"])
ws1.auto_filter.ref = "A1:P100"

# Sheet 2: 工序导入
ws2 = wb.create_sheet("工序导入")
headers2 = [
    "序号", "MES工单编号", "工序号", "工序编码", "工序名称",
    "标准工时（分钟）", "计件单价（元）", "作业要求", "备注",
]
widths2 = [6, 18, 10, 14, 18, 18, 16, 34, 30]
write_header(ws2, headers2, widths2)
style_input_area(ws2, len(headers2))
for r in range(2, 7):
    ws2.cell(row=r, column=6).number_format = "#,##0"
    ws2.cell(row=r, column=7).number_format = "¥#,##0.00"
ws2.auto_filter.ref = "A1:I100"

# Sheet 3: 字段说明
ws3 = wb.create_sheet("字段说明")
ws3.merge_cells("A1:E1")
title_cell = ws3["A1"]
title_cell.value = "MES 工单导入模板字段说明"
title_cell.font = Font(name="微软雅黑", size=14, bold=True, color=XL_WHITE)
title_cell.fill = PatternFill("solid", fgColor=XL_TITLE)
title_cell.alignment = center
ws3.row_dimensions[1].height = 34

headers3 = ["字段名", "所在Sheet", "类型", "是否必填", "说明与 K3Cloud 映射"]
for col_idx, name in enumerate(headers3, start=1):
    cell = ws3.cell(row=2, column=col_idx, value=name)
    cell.fill = header_fill
    cell.font = header_font
    cell.alignment = center
    cell.border = thin_border
for col, width in zip("ABCDE", [22, 14, 14, 10, 62]):
    ws3.column_dimensions[col].width = width
ws3.row_dimensions[2].height = 26

field_rows = [
    ("K3Cloud生产订单号", "工单导入", "文本", "是", "对应 K3Cloud 生产订单编导出字段，作为来源单号去重键"),
    ("MES工单编号", "工单导入/工序导入", "文本", "否", "MES 内部工单号；留空则由系统生成，工序表需与此列一致"),
    ("产品编码", "工单导入", "文本", "是", "对应 K3Cloud 物料编码"),
    ("产品名称", "工单导入", "文本", "是", "对应 K3Cloud 物料名称"),
    ("规格型号", "工单导入", "文本", "否", "对应 K3Cloud 规格型号"),
    ("计划数量", "工单导入", "数字", "是", "对应 K3Cloud 计划生产数量"),
    ("单位", "工单导入", "文本", "是", "对应 K3Cloud 计量单位"),
    ("计划开工日期", "工单导入", "日期", "否", "对应 K3Cloud 计划开工日期，格式 YYYY-MM-DD"),
    ("计划完工日期", "工单导入", "日期", "否", "对应 K3Cloud 计划完工日期，格式 YYYY-MM-DD"),
    ("生产车间", "工单导入", "文本", "否", "对应 K3Cloud 生产车间"),
    ("工艺路线", "工单导入", "文本", "否", "可先用文本记录，后续对接 K3Cloud 工艺路线"),
    ("优先级", "工单导入", "枚举", "否", "高 / 中 / 低"),
    ("状态", "工单导入", "枚举", "是", "待生产 / 生产中 / 已完工 / 暂停"),
    ("客户", "工单导入", "文本", "否", "对应 K3Cloud 客户名称"),
    ("备注", "工单导入", "文本", "否", "自由文本"),
    ("工序编码", "工序导入", "文本", "否", "工序主数据编码，可留空"),
    ("工序名称", "工序导入", "文本", "是", "如：裁切、焊接、组装、检验、包装"),
    ("工序号", "工序导入", "数字", "是", "工序顺序，正整数"),
    ("标准工时（分钟）", "工序导入", "数字", "否", "用于产能估算与计件工资校验"),
    ("计件单价（元）", "工序导入", "货币（¥）", "否", "用于自动计算计件工资"),
    ("作业要求", "工序导入", "文本", "否", "工艺要求、注意事项"),
]
for row_idx, row_data in enumerate(field_rows, start=3):
    for col_idx, value in enumerate(row_data, start=1):
        cell = ws3.cell(row=row_idx, column=col_idx, value=value)
        cell.font = body_font
        cell.border = thin_border
        cell.alignment = left if col_idx == 5 else center
ws3.freeze_panes = "A3"

wb.save("/Users/ligao/WorkBuddy/2026-11-20-14-54-13/my-first-repo/templates/MES工单导入模板.xlsx")

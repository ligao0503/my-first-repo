import csv
import re
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO

from openpyxl import load_workbook

from .database import get_connection

WAGE_RATE = 22.0

PRODUCT_SHEETS = ("组装线", "包装1线", "包装2线", "华住线", "镜柜线", "返工汇总")


def excel_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, (int, float)):
        return (date(1899, 12, 30) + timedelta(days=int(value))).strftime("%Y-%m-%d")
    return str(value).strip()


def is_real_date(value) -> bool:
    return bool(value and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value)))


def num(value):
    if value is None or value == "":
        return 0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0


def _find_col(headers: list, *keywords) -> int | None:
    for index, header in enumerate(headers):
        text = str(header or "").replace(" ", "")
        if all(key in text for key in keywords):
            return index
    return None


def _cell(row, index):
    if index is None or index >= len(row):
        return None
    return row[index].value


def _parse_product_sheets(wb, conn, now: str) -> int:
    """按产品型号/编码归集产线明细，计算实际人工成本与标准成本差异。"""
    aggregated = {}
    for sheet_name in PRODUCT_SHEETS:
        if sheet_name not in wb.sheetnames:
            continue
        ws = wb[sheet_name]
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        cols = {
            "date": _find_col(headers, "日期"),
            "line": _find_col(headers, "线别"),
            "leader": _find_col(headers, "线长"),
            "code": _find_col(headers, "产品编码"),
            "model": _find_col(headers, "产品型号"),
            "order": _find_col(headers, "订单号"),
            "section": _find_col(headers, "工段"),
            "order_qty": _find_col(headers, "订单数量"),
            "output_qty": _find_col(headers, "实际完成数量"),
            "std_seconds": _find_col(headers, "标准工时"),
            "headcount": _find_col(headers, "投入人数"),
            "work_hours": _find_col(headers, "工作时长"),
            "labor_hours": _find_col(headers, "投入工时"),
            "repair_hours": (
                _find_col(headers, "维修工工时")
                if _find_col(headers, "维修工工时") is not None
                else _find_col(headers, "返工工时")
            ),
            "std_cost": _find_col(headers, "标准成本"),
        }
        if cols["date"] is None or cols["output_qty"] is None:
            continue

        for row in ws.iter_rows(min_row=2, max_col=ws.max_column):
            work_date = excel_date(_cell(row, cols["date"]))
            if not is_real_date(work_date):
                continue
            product_code = str(_cell(row, cols["code"]) or "").strip()
            product_model = str(_cell(row, cols["model"]) or "").strip()
            if not product_code and not product_model:
                continue
            line_name = str(_cell(row, cols["line"]) or sheet_name).strip() or sheet_name
            order_no = str(_cell(row, cols["order"]) or "").strip()
            section = str(_cell(row, cols["section"]) or "").strip()
            key = (work_date, line_name, product_code, product_model, order_no, section, sheet_name)
            item = aggregated.setdefault(
                key,
                {
                    "work_date": work_date,
                    "line_name": line_name,
                    "team_leader": str(_cell(row, cols["leader"]) or "").strip(),
                    "product_code": product_code,
                    "product_model": product_model,
                    "order_no": order_no,
                    "section": section,
                    "source_sheet": sheet_name,
                    "order_qty": 0.0,
                    "output_qty": 0.0,
                    "headcount": 0.0,
                    "work_hours": 0.0,
                    "labor_hours": 0.0,
                    "repair_hours": 0.0,
                    "std_seconds_amount": 0.0,
                    "std_cost_amount": 0.0,
                },
            )
            output_qty = num(_cell(row, cols["output_qty"]))
            item["order_qty"] += num(_cell(row, cols["order_qty"]))
            item["output_qty"] += output_qty
            item["headcount"] += num(_cell(row, cols["headcount"]))
            item["work_hours"] += num(_cell(row, cols["work_hours"]))
            item["labor_hours"] += num(_cell(row, cols["labor_hours"]))
            item["repair_hours"] += num(_cell(row, cols["repair_hours"]))
            item["std_seconds_amount"] += num(_cell(row, cols["std_seconds"])) * output_qty
            item["std_cost_amount"] += num(_cell(row, cols["std_cost"])) * output_qty

    for item in aggregated.values():
        output_qty = item["output_qty"]
        total_hours = item["labor_hours"] + item["repair_hours"]
        std_seconds = item["std_seconds_amount"] / output_qty if output_qty > 0 else 0
        std_cost = item["std_cost_amount"] / output_qty if output_qty > 0 else 0
        total_cost = total_hours * WAGE_RATE
        actual_unit_cost = total_cost / output_qty if output_qty > 0 else 0
        conn.execute(
            """INSERT OR REPLACE INTO product_cost_daily(
                work_date,line_name,team_leader,product_code,product_model,order_no,section,
                order_qty,output_qty,std_seconds,std_capacity,headcount,work_hours,labor_hours,
                repair_hours,std_cost,actual_unit_cost,unit_cost_diff,total_cost,total_cost_diff,
                upph,efficiency,source_sheet,created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item["work_date"],
                item["line_name"],
                item["team_leader"],
                item["product_code"],
                item["product_model"],
                item["order_no"],
                item["section"],
                item["order_qty"],
                output_qty,
                std_seconds,
                0,
                item["headcount"],
                item["work_hours"],
                item["labor_hours"],
                item["repair_hours"],
                std_cost,
                actual_unit_cost,
                actual_unit_cost - std_cost,
                total_cost,
                total_cost - std_cost * output_qty,
                output_qty / total_hours if total_hours > 0 else 0,
                item["std_seconds_amount"] / 3600 / total_hours if total_hours > 0 else 0,
                item["source_sheet"],
                now,
            ),
        )
    return len(aggregated)


def _parse_std_hours(wb, conn, now: str) -> int:
    """从「标准工时汇总」sheet 导入产品标准工时，供 ERP/线平衡与标准成本使用。"""
    if "标准工时汇总" not in wb.sheetnames:
        return 0
    ws = wb["标准工时汇总"]
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    cols = {
        "code": _find_col(headers, "产品编码"),
        "name": _find_col(headers, "名称"),
        "spec": _find_col(headers, "规格型号"),
        "unit": _find_col(headers, "基本单位"),
        "std_hours": _find_col(headers, "标准工时"),
    }
    if cols["code"] is None or cols["std_hours"] is None:
        return 0
    count = 0
    for row in ws.iter_rows(min_row=2, max_col=ws.max_column):
        code = str(_cell(row, cols["code"]) or "").strip()
        if not code:
            continue
        conn.execute(
            """INSERT INTO material_std_hours(
                product_code,product_name,spec_model,std_hours,unit,source,created_at
            ) VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(product_code) DO UPDATE SET
                product_name=excluded.product_name, spec_model=excluded.spec_model,
                std_hours=excluded.std_hours, unit=excluded.unit, source=excluded.source""",
            (
                code,
                str(_cell(row, cols["name"]) or "").strip(),
                str(_cell(row, cols["spec"]) or "").strip(),
                num(_cell(row, cols["std_hours"])),
                str(_cell(row, cols["unit"]) or "").strip(),
                "成本表-标准工时汇总",
                now,
            ),
        )
        count += 1
    return count


def import_workbook(content: bytes) -> dict:
    wb = load_workbook(BytesIO(content), data_only=True)
    now = datetime.now().isoformat(timespec="seconds")
    cost_rows = 0
    balance_rows = 0

    with get_connection() as conn:
        conn.execute("DELETE FROM production_cost_daily WHERE work_date NOT LIKE '____-__-__'")
        conn.execute("DELETE FROM line_balance_daily WHERE work_date NOT LIKE '____-__-__'")
        if "汇总表" in wb.sheetnames:
            ws = wb["汇总表"]
            groups = [
                ("浴室镜", 0, 5),
                ("镜柜", 6, 11),
                ("穿衣镜", 12, 17),
            ]
            for line_name, start_col, end_col in groups:
                for row in ws.iter_rows(min_row=5, max_col=32):
                    work_date = excel_date(row[0].value)
                    if not is_real_date(work_date):
                        continue
                    values = [row[i].value for i in range(start_col, end_col + 1)]
                    if all(v in (None, "") for v in values):
                        continue
                    conn.execute(
                        """INSERT INTO production_cost_daily(
                            work_date,workshop,product_line,output_qty,attendance,hours_per_person,
                            total_hours,labor_cost_per_unit,upph,output_value,labor_cost_per_10k,created_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(work_date,product_line) DO UPDATE SET
                            workshop=excluded.workshop, output_qty=excluded.output_qty,
                            attendance=excluded.attendance, hours_per_person=excluded.hours_per_person,
                            total_hours=excluded.total_hours, labor_cost_per_unit=excluded.labor_cost_per_unit,
                            upph=excluded.upph, output_value=excluded.output_value,
                            labor_cost_per_10k=excluded.labor_cost_per_10k""",
                        (
                            work_date,
                            str(row[1].value or ""),
                            line_name,
                            num(values[0]),
                            num(values[1]),
                            num(values[2]),
                            num(values[3]),
                            num(values[4]),
                            num(values[5]),
                            num(row[29].value),
                            num(row[30].value),
                            now,
                        ),
                    )
                    cost_rows += 1

        if "产线线平衡" in wb.sheetnames:
            ws = wb["产线线平衡"]
            groups = [
                ("组装线", 0),
                ("包装1线", 4),
                ("包装2线", 8),
                ("华住线", 12),
                ("镜柜线", 16),
            ]
            for line_name, start_col in groups:
                for row in ws.iter_rows(min_row=3, max_col=20):
                    work_date = excel_date(row[start_col].value)
                    if not is_real_date(work_date):
                        continue
                    output_qty = num(row[start_col + 1].value)
                    labor_hours = num(row[start_col + 2].value)
                    balance_rate = num(row[start_col + 3].value)
                    if output_qty == 0 and labor_hours == 0 and balance_rate == 0:
                        continue
                    conn.execute(
                        """INSERT INTO line_balance_daily(
                            work_date,line_name,output_qty,labor_hours,balance_rate,created_at
                        ) VALUES(?,?,?,?,?,?)
                        ON CONFLICT(work_date,line_name) DO UPDATE SET
                            output_qty=excluded.output_qty, labor_hours=excluded.labor_hours,
                            balance_rate=excluded.balance_rate""",
                        (work_date, line_name, output_qty, labor_hours, balance_rate, now),
                    )
                    balance_rows += 1

        product_rows = _parse_product_sheets(wb, conn, now)
        std_hours_rows = _parse_std_hours(wb, conn, now)

    return {
        "message": "成本、线平衡、型号人工成本与标准工时导入完成",
        "cost_rows": cost_rows,
        "balance_rows": balance_rows,
        "product_rows": product_rows,
        "std_hours_rows": std_hours_rows,
    }


def summary() -> dict:
    with get_connection() as conn:
        cost = [dict(r) for r in conn.execute(
            "SELECT * FROM production_cost_daily WHERE work_date LIKE '____-__-__' ORDER BY work_date DESC LIMIT 20"
        ).fetchall()]
        balance = [dict(r) for r in conn.execute(
            "SELECT * FROM line_balance_daily WHERE work_date LIKE '____-__-__' ORDER BY work_date DESC LIMIT 20"
        ).fetchall()]
        cost_avg = conn.execute(
            "SELECT COALESCE(AVG(labor_cost_per_unit),0) FROM production_cost_daily WHERE work_date LIKE '____-__-__' AND labor_cost_per_unit>0"
        ).fetchone()[0]
        balance_avg = conn.execute(
            "SELECT COALESCE(AVG(balance_rate),0) FROM line_balance_daily WHERE work_date LIKE '____-__-__' AND balance_rate>0"
        ).fetchone()[0]
    return {
        "cost_rows": cost,
        "balance_rows": balance,
        "avg_labor_cost": round(cost_avg, 2),
        "avg_balance_rate": round(balance_avg, 2),
    }


def save_cost_daily(payload: dict) -> dict:
    work_date = str(payload.get("work_date") or "").strip()
    product_line = str(payload.get("product_line") or "").strip()
    if not is_real_date(work_date) or not product_line:
        raise ValueError("请选择有效日期和产品族")

    output_qty = num(payload.get("output_qty"))
    attendance = num(payload.get("attendance"))
    hours_per_person = num(payload.get("hours_per_person"))
    output_value = num(payload.get("output_value"))
    if not 0 <= attendance <= 500:
        raise ValueError("出勤人数应在 0~500 之间")
    if not 0 <= hours_per_person <= 24:
        raise ValueError("人均工时应在 0~24 小时之间")
    if output_qty < 0 or output_value < 0:
        raise ValueError("入库数和产值不能为负数")
    total_hours = num(payload.get("total_hours")) or attendance * hours_per_person
    labor_cost_per_unit = total_hours * WAGE_RATE / output_qty if output_qty > 0 else 0
    upph = output_qty / total_hours if total_hours > 0 else 0
    labor_cost_per_10k = total_hours * WAGE_RATE / output_value * 10000 if output_value > 0 else 0

    with get_connection() as conn:
        conn.execute(
            """INSERT INTO production_cost_daily(
                work_date,workshop,product_line,output_qty,attendance,hours_per_person,
                total_hours,labor_cost_per_unit,upph,output_value,labor_cost_per_10k,reporter,created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(work_date,product_line) DO UPDATE SET
                workshop=excluded.workshop, output_qty=excluded.output_qty,
                attendance=excluded.attendance, hours_per_person=excluded.hours_per_person,
                total_hours=excluded.total_hours, labor_cost_per_unit=excluded.labor_cost_per_unit,
                upph=excluded.upph, output_value=excluded.output_value,
                labor_cost_per_10k=excluded.labor_cost_per_10k, reporter=excluded.reporter""",
            (
                work_date,
                str(payload.get("workshop") or ""),
                product_line,
                output_qty,
                attendance,
                hours_per_person,
                total_hours,
                labor_cost_per_unit,
                upph,
                output_value,
                labor_cost_per_10k,
                str(payload.get("reporter") or ""),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
    return {
        "message": "人工成本日报已保存",
        "total_hours": round(total_hours, 2),
        "labor_cost_per_unit": round(labor_cost_per_unit, 2),
        "upph": round(upph, 2),
        "labor_cost_per_10k": round(labor_cost_per_10k, 2),
    }


def save_balance_daily(payload: dict) -> dict:
    work_date = str(payload.get("work_date") or "").strip()
    line_name = str(payload.get("line_name") or "").strip()
    if not is_real_date(work_date) or not line_name:
        raise ValueError("请选择有效日期和产线")

    output_qty = num(payload.get("output_qty"))
    std_hours = num(payload.get("std_hours"))
    labor_hours = num(payload.get("labor_hours"))
    if output_qty < 0 or std_hours < 0 or labor_hours < 0:
        raise ValueError("完成数量、标准工时和投入工时不能为负数")
    if std_hours > 86400 or labor_hours > 10000:
        raise ValueError("数值超出合理范围，请检查")
    balance_rate = output_qty * std_hours / (3600 * labor_hours) * 100 if std_hours > 0 and labor_hours > 0 else 0

    with get_connection() as conn:
        conn.execute(
            """INSERT INTO line_balance_daily(
                work_date,line_name,output_qty,labor_hours,balance_rate,reporter,created_at
            ) VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(work_date,line_name) DO UPDATE SET
                output_qty=excluded.output_qty, labor_hours=excluded.labor_hours,
                balance_rate=excluded.balance_rate, reporter=excluded.reporter""",
            (
                work_date,
                line_name,
                output_qty,
                labor_hours,
                balance_rate,
                str(payload.get("reporter") or ""),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
    return {
        "message": "线平衡日报已保存",
        "balance_rate": round(balance_rate, 2),
    }


def _product_where(filters: dict | None) -> tuple[str, list]:
    clauses = ["output_qty > 0"]
    params = []
    if filters:
        mapping = [
            ("product_model", "product_model"),
            ("product_code", "product_code"),
            ("line_name", "line_name"),
            ("order_no", "order_no"),
        ]
        for key, column in mapping:
            value = str(filters.get(key) or "").strip()
            if value:
                clauses.append(f"{column} LIKE ?")
                params.append(f"%{value}%")
        start_date = str(filters.get("start_date") or "").strip()
        end_date = str(filters.get("end_date") or "").strip()
        if is_real_date(start_date):
            clauses.append("work_date >= ?")
            params.append(start_date)
        if is_real_date(end_date):
            clauses.append("work_date <= ?")
            params.append(end_date)
    return " AND ".join(clauses), params


def model_summary(filters: dict | None = None) -> list:
    """按产品型号汇总实际人工成本，作为业财融合的成本对象口径。"""
    where, params = _product_where(filters)
    sql = f"""
        SELECT COALESCE(NULLIF(product_model,''), product_code) AS model_name,
               COUNT(DISTINCT product_code) AS code_count,
               MIN(NULLIF(product_code,'')) AS product_code,
               SUM(output_qty) AS output_qty,
               SUM(order_qty) AS order_qty,
               SUM(labor_hours) AS labor_hours,
               SUM(repair_hours) AS repair_hours,
               SUM(labor_hours + repair_hours) AS total_hours,
               SUM(total_cost) AS total_cost,
               SUM(total_cost_diff) AS total_cost_diff,
               SUM(std_cost * output_qty) AS std_cost_amount,
               SUM(std_seconds * output_qty) AS std_seconds_amount,
               COUNT(*) AS row_count
        FROM product_cost_daily
        WHERE {where}
        GROUP BY model_name
        ORDER BY total_cost DESC
    """
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    result = []
    for row in rows:
        output_qty = row["output_qty"] or 0
        total_hours = row["total_hours"] or 0
        actual_unit_cost = row["total_cost"] / output_qty if output_qty > 0 else 0
        std_unit_cost = row["std_cost_amount"] / output_qty if output_qty > 0 else 0
        result.append(
            {
                "product_model": row["model_name"],
                "product_code": row["product_code"],
                "code_count": row["code_count"],
                "output_qty": round(output_qty, 2),
                "order_qty": round(row["order_qty"] or 0, 2),
                "total_hours": round(total_hours, 2),
                "labor_hours": round(row["labor_hours"] or 0, 2),
                "repair_hours": round(row["repair_hours"] or 0, 2),
                "total_cost": round(row["total_cost"] or 0, 2),
                "actual_unit_cost": round(actual_unit_cost, 2),
                "std_unit_cost": round(std_unit_cost, 2),
                "unit_cost_diff": round(actual_unit_cost - std_unit_cost, 2),
                "total_cost_diff": round(row["total_cost_diff"] or 0, 2),
                "upph": round(output_qty / total_hours, 2) if total_hours > 0 else 0,
                "efficiency": round(row["std_seconds_amount"] / 3600 / total_hours, 4) if total_hours > 0 else 0,
                "row_count": row["row_count"],
            }
        )
    return result


def export_product_cost_csv(filters: dict | None = None) -> str:
    """导出财务对账明细 CSV：成本对象=产品编码，费用口径=实际投入工时×22元/小时。"""
    where, params = _product_where(filters)
    sql = f"""
        SELECT work_date,line_name,team_leader,product_code,product_model,order_no,section,
               output_qty,labor_hours,repair_hours,total_cost,std_cost,actual_unit_cost,
               unit_cost_diff,total_cost_diff,upph,efficiency,source_sheet
        FROM product_cost_daily
        WHERE {where}
        ORDER BY work_date DESC, line_name, product_model
    """
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "日期", "线别", "线长", "成本对象(产品编码)", "产品型号", "订单号/工单号", "工段",
            "实际完成数量", "投入工时(H)", "维修/返工工时(H)", "人工成本总额(元)",
            "标准单价(元/PCS)", "实际单价(元/PCS)", "单价差异(元)", "成本差异(元)",
            "产品UPPH", "产品功效", "数据来源",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                row["work_date"], row["line_name"], row["team_leader"], row["product_code"],
                row["product_model"], row["order_no"], row["section"], row["output_qty"],
                round(row["labor_hours"] or 0, 2), round(row["repair_hours"] or 0, 2),
                round(row["total_cost"] or 0, 2), round(row["std_cost"] or 0, 2),
                round(row["actual_unit_cost"] or 0, 2), round(row["unit_cost_diff"] or 0, 2),
                round(row["total_cost_diff"] or 0, 2), round(row["upph"] or 0, 2),
                round(row["efficiency"] or 0, 4), row["source_sheet"],
            ]
        )
    return "\ufeff" + buffer.getvalue()


def _model_key(name) -> str:
    """归一型号：'灯镜 BU M3042-...' 与 'BU-2374 M3042-...' 归到同一核心型号。"""
    text = str(name or "").strip()
    match = re.search(r"((?:MC|M)\d{4}[-\w]*)", text, re.IGNORECASE)
    if match:
        return re.sub(r"\s+", "", match.group(1)).upper()
    return re.sub(r"[\s\-]+", "", text).upper()


def order_model_summary(filters: dict | None = None) -> list:
    """按销售单号 + 归一产品型号归集全部工段成本。"""
    where, params = _product_where(filters)
    sql = f"""
        SELECT order_no,product_model,product_code,line_name,section,
               output_qty,labor_hours,repair_hours,total_cost,std_cost,
               total_cost_diff,std_seconds
        FROM product_cost_daily
        WHERE {where} AND order_no <> ''
    """
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

    grouped = {}
    for row in rows:
        key = (row["order_no"], _model_key(row["product_model"]))
        item = grouped.setdefault(
            key,
            {
                "order_no": row["order_no"],
                "model_key": key[1],
                "models": set(),
                "codes": set(),
                "sections": set(),
                "section_qty": {},
                "section_cost": {},
                "output_qty": 0.0,
                "total_hours": 0.0,
                "total_cost": 0.0,
                "total_cost_diff": 0.0,
                "std_amount": 0.0,
                "std_seconds_amount": 0.0,
            },
        )
        qty = row["output_qty"] or 0
        hours = (row["labor_hours"] or 0) + (row["repair_hours"] or 0)
        item["models"].add(row["product_model"] or "")
        if row["product_code"]:
            item["codes"].add(row["product_code"])
        item["sections"].add(row["section"] or "未分类")
        item["section_qty"][row["section"] or "未分类"] = item["section_qty"].get(row["section"] or "未分类", 0) + qty
        item["section_cost"][row["section"] or "未分类"] = item["section_cost"].get(row["section"] or "未分类", 0) + (row["total_cost"] or 0)
        item["output_qty"] += qty
        item["total_hours"] += hours
        item["total_cost"] += row["total_cost"] or 0
        item["total_cost_diff"] += row["total_cost_diff"] or 0
        item["std_amount"] += (row["std_cost"] or 0) * qty
        item["std_seconds_amount"] += (row["std_seconds"] or 0) * qty

    result = []
    for item in grouped.values():
        pack_qty = item["section_qty"].get("包装", 0)
        final_qty = pack_qty if pack_qty > 0 else max(item["section_qty"].values(), default=0)
        actual_unit_cost = item["total_cost"] / final_qty if final_qty > 0 else 0
        std_unit_cost = item["std_amount"] / item["output_qty"] if item["output_qty"] > 0 else 0
        result.append(
            {
                "order_no": item["order_no"],
                "model_key": item["model_key"],
                "product_model": next((m for m in item["models"] if m), ""),
                "model_variants": sorted(m for m in item["models"] if m),
                "product_code": sorted(item["codes"])[0] if item["codes"] else "",
                "code_count": len(item["codes"]),
                "sections": sorted(item["sections"]),
                "section_count": len(item["sections"]),
                "has_light_mirror_sections": all(
                    s in item["sections"] for s in ("前加工", "组装", "包装")
                ),
                "final_qty": round(final_qty, 2),
                "section_qty_sum": round(item["output_qty"], 2),
                "total_hours": round(item["total_hours"], 2),
                "total_cost": round(item["total_cost"], 2),
                "actual_unit_cost": round(actual_unit_cost, 2),
                "std_unit_cost": round(std_unit_cost, 2),
                "unit_cost_diff": round(actual_unit_cost - std_unit_cost, 2),
                "total_cost_diff": round(item["total_cost_diff"], 2),
                "upph": round(final_qty / item["total_hours"], 2) if item["total_hours"] > 0 else 0,
            }
        )
    return sorted(result, key=lambda x: x["total_cost"], reverse=True)


def order_model_sections(order_no: str, model_key: str) -> list:
    """某个销售单号 + 型号的全部工段明细。"""
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(
            """SELECT line_name,product_model,product_code,section,output_qty,
                      labor_hours,repair_hours,total_cost,std_cost,actual_unit_cost
               FROM product_cost_daily
               WHERE order_no=? AND output_qty>0
               ORDER BY section,line_name""",
            (order_no,),
        ).fetchall()]
    selected = [row for row in rows if _model_key(row["product_model"]) == model_key]
    grouped = {}
    for row in selected:
        key = (row["section"], row["line_name"], row["product_model"])
        item = grouped.setdefault(
            key,
            {
                "section": row["section"] or "未分类",
                "line_name": row["line_name"],
                "product_model": row["product_model"],
                "product_code": row["product_code"],
                "output_qty": 0.0,
                "total_hours": 0.0,
                "total_cost": 0.0,
            },
        )
        item["output_qty"] += row["output_qty"] or 0
        item["total_hours"] += (row["labor_hours"] or 0) + (row["repair_hours"] or 0)
        item["total_cost"] += row["total_cost"] or 0
    return [
        {
            **item,
            "output_qty": round(item["output_qty"], 2),
            "total_hours": round(item["total_hours"], 2),
            "total_cost": round(item["total_cost"], 2),
            "unit_cost": round(item["total_cost"] / item["output_qty"], 2) if item["output_qty"] > 0 else 0,
        }
        for item in grouped.values()
    ]

from datetime import datetime

from .database import get_connection

ALLOWED_RESULTS = ("合格", "不良", "返工", "让步接收", "报废")
ALLOWED_TYPES = ("首检", "巡检", "终检", "返工复检")


def _next_inspection_no(conn) -> str:
    prefix = "I" + datetime.now().strftime("%Y%m%d")
    count = conn.execute(
        "SELECT COUNT(*) FROM quality_records WHERE inspection_no LIKE ?",
        (prefix + "%",),
    ).fetchone()[0]
    return f"{prefix}{count + 1:04d}"


def create_inspection(payload: dict) -> dict:
    try:
        report_id = int(payload["report_id"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("报工记录不能为空")

    inspect_result = str(payload.get("inspect_result") or payload.get("result") or "合格").strip()
    if inspect_result not in ALLOWED_RESULTS:
        raise ValueError(f"检验结果必须是：{' / '.join(ALLOWED_RESULTS)}")

    inspect_type = str(payload.get("inspect_type") or "首检").strip()
    if inspect_type not in ALLOWED_TYPES:
        raise ValueError(f"检验类型必须是：{' / '.join(ALLOWED_TYPES)}")

    try:
        defect_qty = int(payload.get("defect_qty") or 0)
    except (TypeError, ValueError):
        raise ValueError("不良数量必须是整数")
    if defect_qty < 0:
        raise ValueError("不良数量不能为负数")
    if inspect_result in ("不良", "返工", "让步接收", "报废") and defect_qty <= 0:
        raise ValueError("判定为不良/返工/让步接收/报废时，不良数量必须大于 0")

    handling = str(payload.get("handling") or "").strip()
    if inspect_result in ("返工", "让步接收", "报废") and not handling:
        raise ValueError("返工、让步接收、报废必须填写处理方式")

    with get_connection() as conn:
        report = conn.execute(
            """SELECT wr.*, wo.order_no, wo.material_code, o.op_name, o.op_code, e.name AS emp_name
               FROM work_reports wr
               JOIN work_orders wo ON wr.work_order_id=wo.id
               JOIN operations o ON wr.operation_id=o.id
               JOIN employees e ON wr.emp_no=e.emp_no
               WHERE wr.id=?""",
            (report_id,),
        ).fetchone()
        if not report:
            raise ValueError("报工记录不存在")

        if defect_qty > report["defect_qty"]:
            raise ValueError(f"不良数量不能超过该报工的不良数 {report['defect_qty']}")

        batch_no = str(payload.get("batch_no") or report["batch_no"] or "DEFAULT").strip()
        inspector = str(payload.get("inspector") or "").strip()
        if not inspector:
            raise ValueError("请填写检验员")
        remark = str(payload.get("remark") or "").strip()
        now = datetime.now().isoformat(timespec="seconds")
        inspection_no = _next_inspection_no(conn)

        cursor = conn.execute(
            """INSERT INTO quality_records(
                inspection_no,report_id,work_order_id,operation_id,batch_no,inspect_type,
                defect_type,defect_qty,result,inspect_result,handling,inspector,remark,created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                inspection_no,
                report_id,
                report["work_order_id"],
                report["operation_id"],
                batch_no,
                inspect_type,
                str(payload.get("defect_type") or "").strip(),
                defect_qty,
                inspect_result,
                inspect_result,
                handling,
                inspector,
                remark,
                now,
            ),
        )
        new_report_status = "正常" if inspect_result == "合格" else inspect_result
        conn.execute(
            "UPDATE work_reports SET status=?, batch_no=? WHERE id=?",
            (new_report_status, batch_no, report_id),
        )
        return {
            "id": cursor.lastrowid,
            "inspection_no": inspection_no,
            "message": "检验单已保存",
            "order_no": report["order_no"],
            "batch_no": batch_no,
        }


def inspections(order_no: str = "", batch_no: str = "", limit: int = 100) -> list:
    sql = """
        SELECT q.*, wr.quantity, wr.ok_qty, wr.defect_qty, wr.reported_at,
               wo.order_no, o.op_name, e.name AS emp_name
        FROM quality_records q
        JOIN work_reports wr ON q.report_id=wr.id
        JOIN work_orders wo ON q.work_order_id=wo.id
        LEFT JOIN operations o ON q.operation_id=o.id
        LEFT JOIN employees e ON wr.emp_no=e.emp_no
        WHERE 1=1
    """
    params = []
    if order_no.strip():
        sql += " AND wo.order_no LIKE ?"
        params.append(f"%{order_no.strip()}%")
    if batch_no.strip():
        sql += " AND q.batch_no LIKE ?"
        params.append(f"%{batch_no.strip()}%")
    sql += " ORDER BY q.id DESC LIMIT ?"
    params.append(limit)
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def summary() -> dict:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT COALESCE(inspect_result,result,'未判定') AS result, COUNT(*) AS c FROM quality_records GROUP BY 1"
        ).fetchall()
        counts = {row["result"]: row["c"] for row in rows}
        return {
            "total": sum(counts.values()),
            "counts": counts,
            "defect_qty": conn.execute("SELECT COALESCE(SUM(defect_qty),0) FROM quality_records").fetchone()[0],
        }


def trace(order_no: str = "", batch_no: str = "", limit: int = 50) -> list:
    sql = """
        SELECT DISTINCT wo.id, wo.order_no, wo.k3_order_no, wo.sales_order_no,
               wo.material_code, m.name AS material_name, wo.plan_qty, wo.status
        FROM work_orders wo
        LEFT JOIN materials m ON wo.material_code=m.material_code
        WHERE 1=1
    """
    params = []
    if order_no.strip():
        sql += " AND (wo.order_no LIKE ? OR wo.k3_order_no LIKE ? OR wo.sales_order_no LIKE ?)"
        params.extend([f"%{order_no.strip()}%"] * 3)
    if batch_no.strip():
        sql += """ AND (
            EXISTS(SELECT 1 FROM work_reports wr WHERE wr.work_order_id=wo.id AND wr.batch_no LIKE ?)
            OR EXISTS(SELECT 1 FROM material_transactions mt WHERE mt.work_order_id=wo.id AND mt.batch_no LIKE ?)
        )"""
        params.extend([f"%{batch_no.strip()}%", f"%{batch_no.strip()}%"])
    sql += " ORDER BY wo.id DESC LIMIT ?"
    params.append(limit)

    with get_connection() as conn:
        orders = conn.execute(sql, params).fetchall()
        result = []
        for order in orders:
            reports = conn.execute(
                """SELECT wr.id, wr.reported_at, wr.quantity, wr.ok_qty, wr.defect_qty,
                          wr.status, wr.batch_no, e.name AS emp_name, o.op_no, o.op_name,
                          q.inspection_no, q.inspect_result, q.handling, q.inspector
                   FROM work_reports wr
                   JOIN employees e ON wr.emp_no=e.emp_no
                   JOIN operations o ON wr.operation_id=o.id
                   LEFT JOIN quality_records q ON q.report_id=wr.id
                   WHERE wr.work_order_id=? ORDER BY wr.id DESC""",
                (order["id"],),
            ).fetchall()
            materials = conn.execute(
                """SELECT mt.id, mt.tx_type, mt.quantity, mt.batch_no, mt.reason,
                          mt.operator, mt.created_at, o.op_name
                   FROM material_transactions mt
                   JOIN operations o ON mt.operation_id=o.id
                   WHERE mt.work_order_id=? ORDER BY mt.id DESC""",
                (order["id"],),
            ).fetchall()
            item = dict(order)
            item["reports"] = [dict(row) for row in reports]
            item["materials"] = [dict(row) for row in materials]
            result.append(item)
        return result

from datetime import datetime

from .database import get_connection
from .inventory import sync_material_transaction

INPUT_TYPES = ("领料", "补料")
OUTPUT_TYPES = ("退料", "报废", "未完成")
ALL_TYPES = INPUT_TYPES + OUTPUT_TYPES


def balance(work_order_id: int, operation_id: int) -> dict:
    with get_connection() as conn:
        tx_rows = conn.execute(
            """SELECT tx_type, COALESCE(SUM(quantity),0) AS qty
               FROM material_transactions
               WHERE work_order_id=? AND operation_id=? GROUP BY tx_type""",
            (work_order_id, operation_id),
        ).fetchall()
        report = conn.execute(
            """SELECT COALESCE(SUM(ok_qty),0) AS good, COALESCE(SUM(defect_qty),0) AS defect
               FROM work_reports WHERE work_order_id=? AND operation_id=?""",
            (work_order_id, operation_id),
        ).fetchone()

    tx = {row["tx_type"]: row["qty"] for row in tx_rows}
    issue = tx.get("领料", 0)
    replenish = tx.get("补料", 0)
    returns = tx.get("退料", 0)
    scrap = tx.get("报废", 0)
    wip = tx.get("未完成", 0)
    good = report["good"] if report else 0
    defect = report["defect"] if report else 0

    input_total = issue + replenish
    output_total = returns + good + defect + scrap + wip

    return {
        "issue": issue,
        "replenish": replenish,
        "returns": returns,
        "scrap": scrap,
        "wip": wip,
        "good": good,
        "defect": defect,
        "input_total": input_total,
        "output_total": output_total,
        "diff": round(input_total - output_total, 4),
        "balanced": abs(input_total - output_total) < 0.0001,
    }


def transactions(work_order_id: int, operation_id: int) -> list:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT id,tx_type,quantity,reason,operator,batch_no,created_at
               FROM material_transactions
               WHERE work_order_id=? AND operation_id=? ORDER BY id DESC""",
            (work_order_id, operation_id),
        ).fetchall()
    return [dict(row) for row in rows]


def _validate_item(raw: dict) -> dict:
    tx_type = str(raw.get("tx_type") or "").strip()
    if tx_type not in ALL_TYPES:
        raise ValueError("事务类型必须是：领料 / 补料 / 退料 / 报废 / 未完成")

    try:
        quantity = float(raw.get("quantity"))
    except (TypeError, ValueError):
        raise ValueError("数量必须是数字")
    if quantity <= 0:
        raise ValueError("数量必须大于 0")

    return {
        "tx_type": tx_type,
        "quantity": quantity,
        "reason": str(raw.get("reason") or "").strip(),
        "operator": str(raw.get("operator") or "").strip(),
        "batch_no": str(raw.get("batch_no") or "DEFAULT").strip() or "DEFAULT",
    }


def add_transactions(payload: dict) -> dict:
    """整组提交物料记录；本组提交后必须物料平衡，否则拒绝写入。"""
    try:
        work_order_id = int(payload["work_order_id"])
        operation_id = int(payload["operation_id"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("工单和工序不能为空")

    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("请至少填写一条物料记录")
    items = [_validate_item(raw) for raw in raw_items]

    current = balance(work_order_id, operation_id)
    projected_input = current["input_total"]
    projected_output = current["output_total"]
    for item in items:
        if item["tx_type"] in INPUT_TYPES:
            projected_input += item["quantity"]
        else:
            projected_output += item["quantity"]

    diff = round(projected_input - projected_output, 4)
    if abs(diff) >= 0.0001:
        raise ValueError(
            f"数据不平衡，不能提交：投入 {projected_input:g}，去向 {projected_output:g}，差异 {diff:g}。"
            "请补充对应类型的记录，使领料+补料=退料+合格+不良+报废+未完成后再提交。"
        )

    with get_connection() as conn:
        order = conn.execute("SELECT id FROM work_orders WHERE id=?", (work_order_id,)).fetchone()
        op = conn.execute(
            "SELECT id FROM operations WHERE id=? AND work_order_id=?",
            (operation_id, work_order_id),
        ).fetchone()
        if not order or not op:
            raise ValueError("工单或工序不存在")
        now = datetime.now().isoformat(timespec="seconds")
        inserted = []
        for item in items:
            cursor = conn.execute(
                """INSERT INTO material_transactions(
                    work_order_id,operation_id,tx_type,quantity,reason,operator,batch_no,created_at
                ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    work_order_id,
                    operation_id,
                    item["tx_type"],
                    item["quantity"],
                    item["reason"],
                    item["operator"],
                    item["batch_no"],
                    now,
                ),
            )
            sync_material_transaction(
                conn,
                cursor.lastrowid,
                work_order_id,
                operation_id,
                item["tx_type"],
                item["quantity"],
                item["batch_no"],
                item["operator"],
                now,
            )
            inserted.append(cursor.lastrowid)

    return {
        "message": f"已提交 {len(items)} 条记录，数据平衡",
        "ids": inserted,
        "balance": balance(work_order_id, operation_id),
    }


def add_transaction(payload: dict) -> dict:
    """兼容单条提交；单条也要满足提交后整体平衡。"""
    return add_transactions(
        {
            "work_order_id": payload.get("work_order_id"),
            "operation_id": payload.get("operation_id"),
            "items": [payload],
        }
    )

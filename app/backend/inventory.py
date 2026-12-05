from datetime import datetime

from .database import get_connection

# 物料事务对库存批次的影响：领料/补料出库，退料回库；报废/未完成属于已出库物料的去向，不重复扣库存。
STOCK_DELTA = {"领料": -1, "补料": -1, "退料": 1}


def _ensure_batch(conn, material_code: str, batch_no: str, location: str, unit: str = "") -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """INSERT OR IGNORE INTO inventory_batches(
            material_code,batch_no,location,quantity,unit,supplier,received_at,created_at
        ) VALUES(?,?,?,0,?,'','',?)""",
        (material_code, batch_no, location, unit, now),
    )


def _add_ledger(
    conn,
    material_code: str,
    batch_no: str,
    tx_type: str,
    quantity: float,
    location: str,
    operator: str,
    source: str,
    source_id: int | None,
    work_order_id: int | None = None,
    operation_id: int | None = None,
    created_at: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO inventory_transactions(
            material_code,batch_no,tx_type,quantity,work_order_id,operation_id,
            location,operator,source,source_id,created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            material_code,
            batch_no,
            tx_type,
            quantity,
            work_order_id,
            operation_id,
            location,
            operator,
            source,
            source_id,
            created_at or datetime.now().isoformat(timespec="seconds"),
        ),
    )


def receive(payload: dict) -> dict:
    material_code = str(payload.get("material_code") or "").strip()
    batch_no = str(payload.get("batch_no") or "DEFAULT").strip()
    location = str(payload.get("location") or "原料仓").strip()
    try:
        quantity = float(payload.get("quantity"))
    except (TypeError, ValueError):
        raise ValueError("入库数量必须是数字")
    if quantity <= 0:
        raise ValueError("入库数量必须大于 0")

    with get_connection() as conn:
        material = conn.execute(
            "SELECT unit FROM materials WHERE material_code=?", (material_code,)
        ).fetchone()
        if not material:
            raise ValueError("物料编码不存在，请先在主数据中创建物料")
        _ensure_batch(conn, material_code, batch_no, location, material["unit"] or "")
        conn.execute(
            """UPDATE inventory_batches SET quantity=quantity+?, unit=COALESCE(NULLIF(unit,''),?)
               WHERE material_code=? AND batch_no=? AND location=?""",
            (quantity, material["unit"] or "", material_code, batch_no, location),
        )
        _add_ledger(
            conn,
            material_code,
            batch_no,
            "入库",
            quantity,
            location,
            str(payload.get("operator") or "").strip(),
            "手工入库",
            None,
            created_at=str(payload.get("received_at") or "") or None,
        )
        row = conn.execute(
            """SELECT quantity FROM inventory_batches
               WHERE material_code=? AND batch_no=? AND location=?""",
            (material_code, batch_no, location),
        ).fetchone()
        return {"message": "入库成功", "quantity": row["quantity"]}


def sync_material_transaction(
    conn,
    material_tx_id: int,
    work_order_id: int,
    operation_id: int,
    tx_type: str,
    quantity: float,
    batch_no: str,
    operator: str,
    created_at: str,
) -> None:
    """物料防呆记录写入后同步库存台账；库存不足时整组回滚。"""
    if tx_type not in STOCK_DELTA:
        return
    order = conn.execute(
        "SELECT material_code FROM work_orders WHERE id=?", (work_order_id,)
    ).fetchone()
    if not order or not order["material_code"]:
        return
    material_code = order["material_code"]
    batch_no = str(batch_no or "DEFAULT").strip() or "DEFAULT"
    location = "原料仓"
    _ensure_batch(conn, material_code, batch_no, location)

    delta = STOCK_DELTA[tx_type] * abs(quantity)
    if delta < 0:
        row = conn.execute(
            """SELECT quantity FROM inventory_batches
               WHERE material_code=? AND batch_no=? AND location=?""",
            (material_code, batch_no, location),
        ).fetchone()
        if not row or row["quantity"] + delta < 0:
            raise ValueError(
                f"批次库存不足：{material_code} / {batch_no}，当前库存 "
                f"{row['quantity'] if row else 0:g}，本次需出库 {abs(delta):g}"
            )
    conn.execute(
        """UPDATE inventory_batches SET quantity=quantity+?
           WHERE material_code=? AND batch_no=? AND location=?""",
        (delta, material_code, batch_no, location),
    )
    _add_ledger(
        conn,
        material_code,
        batch_no,
        tx_type,
        abs(quantity),
        location,
        operator,
        "物料防呆",
        material_tx_id,
        work_order_id,
        operation_id,
        created_at,
    )


def batches(material_code: str = "", batch_no: str = "") -> list:
    sql = """
        SELECT b.*, m.name AS material_name
        FROM inventory_batches b
        LEFT JOIN materials m ON b.material_code=m.material_code
        WHERE 1=1
    """
    params = []
    if material_code.strip():
        sql += " AND b.material_code LIKE ?"
        params.append(f"%{material_code.strip()}%")
    if batch_no.strip():
        sql += " AND b.batch_no LIKE ?"
        params.append(f"%{batch_no.strip()}%")
    sql += " ORDER BY b.material_code, b.batch_no, b.location"
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def ledger(material_code: str = "", batch_no: str = "", limit: int = 200) -> list:
    sql = """
        SELECT t.*, m.name AS material_name, wo.order_no
        FROM inventory_transactions t
        LEFT JOIN materials m ON t.material_code=m.material_code
        LEFT JOIN work_orders wo ON t.work_order_id=wo.id
        WHERE 1=1
    """
    params = []
    if material_code.strip():
        sql += " AND t.material_code LIKE ?"
        params.append(f"%{material_code.strip()}%")
    if batch_no.strip():
        sql += " AND t.batch_no LIKE ?"
        params.append(f"%{batch_no.strip()}%")
    sql += " ORDER BY t.id DESC LIMIT ?"
    params.append(limit)
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def wip() -> list:
    sql = """
        WITH mt AS (
            SELECT work_order_id, operation_id,
                   SUM(CASE WHEN tx_type IN ('领料','补料') THEN quantity ELSE 0 END) AS input_qty,
                   SUM(CASE WHEN tx_type='退料' THEN quantity ELSE 0 END) AS return_qty,
                   SUM(CASE WHEN tx_type='报废' THEN quantity ELSE 0 END) AS scrap_qty,
                   SUM(CASE WHEN tx_type='未完成' THEN quantity ELSE 0 END) AS wip_qty
            FROM material_transactions GROUP BY work_order_id, operation_id
        ),
        wr AS (
            SELECT work_order_id, operation_id,
                   SUM(ok_qty) AS good_qty, SUM(defect_qty) AS defect_qty
            FROM work_reports GROUP BY work_order_id, operation_id
        )
        SELECT wo.order_no, wo.k3_order_no, wo.sales_order_no, m.name AS material_name,
               o.op_no, o.op_name,
               COALESCE(mt.input_qty,0) AS input_qty,
               COALESCE(mt.return_qty,0) AS return_qty,
               COALESCE(mt.scrap_qty,0) AS scrap_qty,
               COALESCE(mt.wip_qty,0) AS wip_qty,
               COALESCE(wr.good_qty,0) AS good_qty,
               COALESCE(wr.defect_qty,0) AS defect_qty,
               COALESCE(mt.input_qty,0) - COALESCE(mt.return_qty,0)
                 - COALESCE(wr.good_qty,0) - COALESCE(wr.defect_qty,0)
                 - COALESCE(mt.scrap_qty,0) - COALESCE(mt.wip_qty,0) AS diff_qty
        FROM work_orders wo
        JOIN operations o ON o.work_order_id=wo.id
        LEFT JOIN materials m ON wo.material_code=m.material_code
        LEFT JOIN mt ON mt.work_order_id=wo.id AND mt.operation_id=o.id
        LEFT JOIN wr ON wr.work_order_id=wo.id AND wr.operation_id=o.id
        WHERE mt.work_order_id IS NOT NULL OR wr.work_order_id IS NOT NULL
        ORDER BY wo.id DESC, o.op_no
    """
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(sql).fetchall()]


def _next_no(prefix: str) -> str:
    return f"{prefix}{datetime.now().strftime('%Y%m%d%H%M%S%f')}"


def create_count(payload: dict) -> dict:
    """创建盘点单；确认盘点时按实盘数调整库存并写流水。"""
    items = payload.get("items") or []
    if not isinstance(items, list) or not items:
        raise ValueError("盘点明细不能为空")
    work_date = str(payload.get("work_date") or datetime.now().date().isoformat())
    location = str(payload.get("location") or "原料仓").strip()
    operator = str(payload.get("operator") or "").strip()
    status = str(payload.get("status") or "已确认").strip()
    remark = str(payload.get("remark") or "").strip()
    count_no = str(payload.get("count_no") or "").strip() or _next_no("PD")
    now = datetime.now().isoformat(timespec="seconds")

    with get_connection() as conn:
        cursor = conn.execute(
            """INSERT INTO inventory_counts(count_no,work_date,location,operator,status,remark,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (count_no, work_date, location, operator, status, remark, now),
        )
        count_id = cursor.lastrowid
        adjusted = 0
        for item in items:
            material_code = str(item.get("material_code") or "").strip()
            if not material_code:
                raise ValueError("盘点明细缺少物料编码")
            batch_no = str(item.get("batch_no") or "DEFAULT").strip() or "DEFAULT"
            item_location = str(item.get("location") or location).strip()
            try:
                actual_qty = float(item.get("actual_qty"))
            except (TypeError, ValueError):
                raise ValueError("实盘数量必须是数字")
            if actual_qty < 0:
                raise ValueError("实盘数量不能小于 0")
            row = conn.execute(
                """SELECT quantity FROM inventory_batches
                   WHERE material_code=? AND batch_no=? AND location=?""",
                (material_code, batch_no, item_location),
            ).fetchone()
            book_qty = float(row["quantity"]) if row else 0.0
            diff_qty = round(actual_qty - book_qty, 4)
            conn.execute(
                """INSERT INTO inventory_count_items(
                    count_id,material_code,batch_no,location,book_qty,actual_qty,diff_qty,remark
                ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    count_id,
                    material_code,
                    batch_no,
                    item_location,
                    book_qty,
                    actual_qty,
                    diff_qty,
                    str(item.get("remark") or "").strip(),
                ),
            )
            if status == "已确认":
                _ensure_batch(conn, material_code, batch_no, item_location)
                conn.execute(
                    """UPDATE inventory_batches SET quantity=?
                       WHERE material_code=? AND batch_no=? AND location=?""",
                    (actual_qty, material_code, batch_no, item_location),
                )
                if abs(diff_qty) >= 0.0001:
                    _add_ledger(
                        conn,
                        material_code,
                        batch_no,
                        "盘点调整",
                        diff_qty,
                        item_location,
                        operator,
                        "库存盘点",
                        count_id,
                        created_at=now,
                    )
                    adjusted += 1
    return {
        "message": "盘点单已保存" if status != "已确认" else "盘点已确认并调整库存",
        "count_no": count_no,
        "items": len(items),
        "adjusted": adjusted,
    }


def count_detail(count_id: int) -> dict:
    with get_connection() as conn:
        header = conn.execute(
            "SELECT * FROM inventory_counts WHERE id=?", (count_id,)
        ).fetchone()
        if not header:
            raise ValueError("盘点单不存在")
        items = conn.execute(
            """SELECT i.*, m.name AS material_name
               FROM inventory_count_items i
               LEFT JOIN materials m ON i.material_code=m.material_code
               WHERE i.count_id=? ORDER BY i.id""",
            (count_id,),
        ).fetchall()
    result = dict(header)
    result["items"] = [dict(row) for row in items]
    return result


def counts(limit: int = 100) -> list:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT c.*, COUNT(i.id) AS item_count,
                      COALESCE(SUM(i.diff_qty),0) AS diff_total
               FROM inventory_counts c
               LEFT JOIN inventory_count_items i ON i.count_id=c.id
               GROUP BY c.id ORDER BY c.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def transfer(payload: dict) -> dict:
    material_code = str(payload.get("material_code") or "").strip()
    batch_no = str(payload.get("batch_no") or "DEFAULT").strip() or "DEFAULT"
    from_location = str(payload.get("from_location") or "").strip()
    to_location = str(payload.get("to_location") or "").strip()
    operator = str(payload.get("operator") or "").strip()
    work_date = str(payload.get("work_date") or datetime.now().date().isoformat())
    remark = str(payload.get("remark") or "").strip()
    if not material_code:
        raise ValueError("物料编码不能为空")
    if not from_location or not to_location:
        raise ValueError("调出仓库和调入仓库不能为空")
    if from_location == to_location:
        raise ValueError("调出仓库与调入仓库不能相同")
    try:
        quantity = float(payload.get("quantity"))
    except (TypeError, ValueError):
        raise ValueError("调拨数量必须是数字")
    if quantity <= 0:
        raise ValueError("调拨数量必须大于 0")
    transfer_no = str(payload.get("transfer_no") or "").strip() or _next_no("DB")
    now = datetime.now().isoformat(timespec="seconds")

    with get_connection() as conn:
        source = conn.execute(
            """SELECT quantity,unit FROM inventory_batches
               WHERE material_code=? AND batch_no=? AND location=?""",
            (material_code, batch_no, from_location),
        ).fetchone()
        if not source or float(source["quantity"]) < quantity:
            raise ValueError(
                f"调出批次库存不足：{material_code} / {batch_no} / {from_location}"
            )
        _ensure_batch(conn, material_code, batch_no, to_location, source["unit"] or "")
        conn.execute(
            """UPDATE inventory_batches SET quantity=quantity-?
               WHERE material_code=? AND batch_no=? AND location=?""",
            (quantity, material_code, batch_no, from_location),
        )
        conn.execute(
            """UPDATE inventory_batches SET quantity=quantity+?
               WHERE material_code=? AND batch_no=? AND location=?""",
            (quantity, material_code, batch_no, to_location),
        )
        cursor = conn.execute(
            """INSERT INTO inventory_transfers(
                transfer_no,work_date,material_code,batch_no,from_location,to_location,
                quantity,operator,remark,created_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                transfer_no,
                work_date,
                material_code,
                batch_no,
                from_location,
                to_location,
                quantity,
                operator,
                remark,
                now,
            ),
        )
        transfer_id = cursor.lastrowid
        _add_ledger(
            conn, material_code, batch_no, "调拨出库", quantity, from_location,
            operator, "库存调拨", transfer_id, created_at=now,
        )
        _add_ledger(
            conn, material_code, batch_no, "调拨入库", quantity, to_location,
            operator, "库存调拨", transfer_id, created_at=now,
        )
    return {"message": "调拨成功", "transfer_no": transfer_no}


def transfers(limit: int = 100) -> list:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT t.*, m.name AS material_name
               FROM inventory_transfers t
               LEFT JOIN materials m ON t.material_code=m.material_code
               ORDER BY t.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def summary() -> dict:
    with get_connection() as conn:
        stock = conn.execute("SELECT COALESCE(SUM(quantity),0) FROM inventory_batches").fetchone()[0]
        batch_count = conn.execute("SELECT COUNT(*) FROM inventory_batches").fetchone()[0]
        ledger_count = conn.execute("SELECT COUNT(*) FROM inventory_transactions").fetchone()[0]
        count_count = conn.execute("SELECT COUNT(*) FROM inventory_counts").fetchone()[0]
        transfer_count = conn.execute("SELECT COUNT(*) FROM inventory_transfers").fetchone()[0]
    rows = wip()
    return {
        "stock_qty": round(stock, 4),
        "batch_count": batch_count,
        "ledger_count": ledger_count,
        "count_count": count_count,
        "transfer_count": transfer_count,
        "wip_input": round(sum(row["input_qty"] for row in rows), 4),
        "wip_qty": round(sum(row["wip_qty"] for row in rows), 4),
        "unbalanced": sum(1 for row in rows if abs(row["diff_qty"]) >= 0.0001),
    }

import shutil
from datetime import datetime
from io import BytesIO
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile, Request
from fastapi import Response as FastAPIResponse
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from openpyxl import load_workbook

from .database import DB_PATH, get_connection
from . import auth
from . import erp
from . import cost
from . import attendance
from . import material
from . import quality
from . import inventory

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
BACKUP_DIR = BASE_DIR / "data" / "backups"

app = FastAPI(title="轻量 MES MVP", version="0.1.0")
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")
INDEX_HTML = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
MOBILE_HTML = (FRONTEND_DIR / "mobile.html").read_text(encoding="utf-8")
auth.init_auth()

PUBLIC_API_PATHS = {"/api/health", "/api/auth/login", "/api/auth/me", "/api/auth/logout"}


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/") or path in PUBLIC_API_PATHS or path.startswith("/api/auth/"):
        return await call_next(request)
    user = auth.current_user(request.cookies.get(auth.SESSION_COOKIE))
    if not user:
        return JSONResponse(status_code=401, content={"detail": "请先登录"})
    if not auth.can(user["role"], path, request.method):
        return JSONResponse(status_code=403, content={"detail": "当前角色无权限执行此操作"})
    request.state.user = user
    return await call_next(request)


def rows_to_dicts(rows):
    return [dict(row) for row in rows]


def fmt_value(value):
    if value is None:
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value).strip() if isinstance(value, str) else value


@app.get("/")
def index():
    return HTMLResponse(INDEX_HTML)


@app.get("/m")
def mobile_index():
    return HTMLResponse(MOBILE_HTML)


@app.get("/api/health")
def health():
    return {"ok": True, "service": "mes-mvp"}


@app.get("/api/auth/me")
def auth_me(request: Request):
    user = auth.current_user(request.cookies.get(auth.SESSION_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    return user


@app.post("/api/auth/login")
def auth_login(payload: dict, response: FastAPIResponse):
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    user = auth.authenticate(username, password)
    if not user:
        raise HTTPException(status_code=400, detail="账号或密码错误")
    token = auth.create_session(username)
    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        max_age=auth.SESSION_HOURS * 3600,
        httponly=True,
        samesite="lax",
    )
    return user


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: FastAPIResponse):
    auth.delete_session(request.cookies.get(auth.SESSION_COOKIE))
    response.delete_cookie(auth.SESSION_COOKIE)
    return {"ok": True}


@app.post("/api/auth/change-password")
def auth_change_password(request: Request, payload: dict):
    user = auth.current_user(request.cookies.get(auth.SESSION_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    try:
        auth.change_password(
            user["username"],
            str(payload.get("old_password") or ""),
            str(payload.get("new_password") or ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"message": "密码已更新，请重新登录"}


@app.get("/api/users")
def list_users():
    return auth.list_users()


@app.post("/api/users/{username}/active")
def set_user_active(username: str, payload: dict):
    auth.set_user_active(username, bool(payload.get("active")))
    return {"message": "用户状态已更新"}


@app.post("/api/backup")
def create_backup():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    name = f"mes_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    target = BACKUP_DIR / name
    shutil.copy2(DB_PATH, target)
    return {"message": "数据库备份完成", "name": name, "size": target.stat().st_size}


@app.get("/api/backups")
def list_backups():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for path in sorted(BACKUP_DIR.glob("mes_*.db"), reverse=True):
        stat = path.stat()
        files.append({
            "name": path.name,
            "size": stat.st_size,
            "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        })
    return files


@app.get("/api/work-orders")
def list_work_orders(status: str | None = None, keyword: str | None = None):
    sql = """
        SELECT wo.*, m.name AS material_name
        FROM work_orders wo
        LEFT JOIN materials m ON wo.material_code = m.material_code
        WHERE 1=1
    """
    params = []
    if status:
        sql += " AND wo.status = ?"
        params.append(status)
    if keyword:
        sql += " AND (wo.order_no LIKE ? OR wo.k3_order_no LIKE ? OR m.name LIKE ?)"
        params.extend([f"%{keyword}%"] * 3)
    sql += " ORDER BY wo.id DESC"
    with get_connection() as conn:
        return rows_to_dicts(conn.execute(sql, params).fetchall())


@app.get("/api/work-orders/{order_id}")
def get_work_order(order_id: int):
    with get_connection() as conn:
        order = conn.execute(
            """SELECT wo.*, m.name AS material_name
               FROM work_orders wo LEFT JOIN materials m ON wo.material_code=m.material_code
               WHERE wo.id=?""",
            (order_id,),
        ).fetchone()
        if not order:
            raise HTTPException(status_code=404, detail="工单不存在")
        operations = rows_to_dicts(
            conn.execute("SELECT * FROM operations WHERE work_order_id=? ORDER BY op_no", (order_id,)).fetchall()
        )
        reports = rows_to_dicts(
            conn.execute(
                """SELECT wr.*, e.name AS emp_name, o.op_name
                   FROM work_reports wr
                   JOIN employees e ON wr.emp_no=e.emp_no
                   JOIN operations o ON wr.operation_id=o.id
                   WHERE wr.work_order_id=? ORDER BY wr.id DESC""",
                (order_id,),
            ).fetchall()
        )
        result = dict(order)
        result["operations"] = operations
        result["reports"] = reports
        return result


@app.get("/api/employees")
def list_employees():
    with get_connection() as conn:
        return rows_to_dicts(conn.execute("SELECT * FROM employees ORDER BY emp_no").fetchall())


@app.post("/api/reports")
def create_report(payload: dict):
    required = ["work_order_id", "operation_id", "emp_no", "quantity", "ok_qty", "defect_qty"]
    batch_no = str(payload.get("batch_no") or "DEFAULT").strip() or "DEFAULT"
    source = str(payload.get("source") or "web").strip() or "web"
    for field in required:
        if field not in payload:
            raise HTTPException(status_code=400, detail=f"缺少字段：{field}")

    try:
        quantity = int(payload["quantity"])
        ok_qty = int(payload["ok_qty"])
        defect_qty = int(payload["defect_qty"])
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="数量必须是整数")

    if quantity <= 0:
        raise HTTPException(status_code=400, detail="报工数量必须大于 0")
    if ok_qty + defect_qty != quantity:
        raise HTTPException(status_code=400, detail="合格数量 + 不良数量必须等于报工数量")

    with get_connection() as conn:
        order = conn.execute("SELECT * FROM work_orders WHERE id=?", (payload["work_order_id"],)).fetchone()
        operation = conn.execute("SELECT * FROM operations WHERE id=?", (payload["operation_id"],)).fetchone()
        employee = conn.execute("SELECT * FROM employees WHERE emp_no=?", (payload["emp_no"],)).fetchone()
        if not order or not operation or not employee:
            raise HTTPException(status_code=400, detail="工单、工序或员工不存在")
        if operation["work_order_id"] != order["id"]:
            raise HTTPException(status_code=400, detail="工序不属于该工单")

        reported_at = datetime.now().isoformat(timespec="seconds")
        cursor = conn.execute(
            """INSERT INTO work_reports(
                work_order_id,operation_id,emp_no,quantity,ok_qty,defect_qty,reported_at,status,batch_no,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (order["id"], operation["id"], payload["emp_no"], quantity, ok_qty, defect_qty, reported_at, "正常", batch_no, source),
        )

        total_ok = conn.execute(
            "SELECT COALESCE(SUM(ok_qty),0) FROM work_reports WHERE work_order_id=?", (order["id"],)
        ).fetchone()[0]
        new_status = order["status"]
        if new_status == "待生产":
            new_status = "生产中"
        if total_ok >= order["plan_qty"] and order["plan_qty"] > 0:
            new_status = "已完工"
        conn.execute("UPDATE work_orders SET status=? WHERE id=?", (new_status, order["id"]))

        return {"id": cursor.lastrowid, "message": "报工成功", "order_status": new_status}


@app.post("/api/import")
async def import_excel(file: UploadFile = File(...)):
    content = await file.read()
    try:
        wb = load_workbook(BytesIO(content), data_only=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Excel 解析失败：{exc}")

    def get_headers(ws):
        return {str(cell.value).strip(): idx for idx, cell in enumerate(ws[1]) if cell.value}

    def cell(row, headers, name):
        idx = headers.get(name)
        return fmt_value(row[idx].value) if idx is not None and idx < len(row) else None

    imported_orders = 0
    imported_operations = 0
    skipped = 0
    order_no_to_id = {}

    with get_connection() as conn:
        if "工单导入" in wb.sheetnames:
            ws = wb["工单导入"]
            headers = get_headers(ws)
            for row in ws.iter_rows(min_row=2):
                k3_no = cell(row, headers, "K3Cloud生产订单号")
                if not k3_no:
                    continue
                material_code = cell(row, headers, "产品编码")
                material_name = cell(row, headers, "产品名称")
                if material_code and material_name:
                    conn.execute(
                        """INSERT INTO materials(material_code,name,spec,unit) VALUES(?,?,?,?)
                           ON CONFLICT(material_code) DO UPDATE SET name=excluded.name,spec=excluded.spec,unit=excluded.unit""",
                        (
                            str(material_code),
                            str(material_name),
                            str(cell(row, headers, "规格型号") or ""),
                            str(cell(row, headers, "单位") or ""),
                        ),
                    )

                order_no = cell(row, headers, "MES工单编号")
                existing = conn.execute("SELECT id,order_no FROM work_orders WHERE k3_order_no=?", (str(k3_no),)).fetchone()
                if existing:
                    order_id = existing["id"]
                    order_no = existing["order_no"]
                else:
                    if not order_no:
                        seq = conn.execute("SELECT COUNT(*) FROM work_orders").fetchone()[0] + 1
                        order_no = f"MO{datetime.now().strftime('%Y%m%d')}{seq:04d}"
                    now = datetime.now().isoformat(timespec="seconds")
                    cursor = conn.execute(
                        """INSERT INTO work_orders(
                            order_no,k3_order_no,material_code,plan_qty,unit,plan_start,plan_end,
                            workshop,route,priority,status,customer,remark,created_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            str(order_no),
                            str(k3_no),
                            str(material_code or ""),
                            int(cell(row, headers, "计划数量") or 0),
                            str(cell(row, headers, "单位") or ""),
                            str(cell(row, headers, "计划开工日期") or ""),
                            str(cell(row, headers, "计划完工日期") or ""),
                            str(cell(row, headers, "生产车间") or ""),
                            str(cell(row, headers, "工艺路线") or ""),
                            str(cell(row, headers, "优先级") or "中"),
                            str(cell(row, headers, "状态") or "待生产"),
                            str(cell(row, headers, "客户") or ""),
                            str(cell(row, headers, "备注") or ""),
                            now,
                        ),
                    )
                    order_id = cursor.lastrowid
                    imported_orders += 1
                order_no_to_id[str(order_no)] = order_id

        if "工序导入" in wb.sheetnames:
            ws = wb["工序导入"]
            headers = get_headers(ws)
            for row in ws.iter_rows(min_row=2):
                order_no = cell(row, headers, "MES工单编号")
                op_no = cell(row, headers, "工序号")
                if not order_no or not op_no:
                    skipped += 1
                    continue
                order_id = order_no_to_id.get(str(order_no))
                if not order_id:
                    found = conn.execute("SELECT id FROM work_orders WHERE order_no=?", (str(order_no),)).fetchone()
                    order_id = found["id"] if found else None
                if not order_id:
                    skipped += 1
                    continue
                conn.execute(
                    """INSERT INTO operations(
                        work_order_id,op_no,op_code,op_name,std_minutes,piece_price,requirement,remark
                    ) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(work_order_id,op_no) DO UPDATE SET
                        op_code=excluded.op_code, op_name=excluded.op_name,
                        std_minutes=excluded.std_minutes, piece_price=excluded.piece_price,
                        requirement=excluded.requirement, remark=excluded.remark""",
                    (
                        order_id,
                        int(op_no),
                        str(cell(row, headers, "工序编码") or ""),
                        str(cell(row, headers, "工序名称") or ""),
                        int(cell(row, headers, "标准工时（分钟）") or 0),
                        float(cell(row, headers, "计件单价（元）") or 0),
                        str(cell(row, headers, "作业要求") or ""),
                        str(cell(row, headers, "备注") or ""),
                    ),
                )
                imported_operations += 1

    return {
        "message": "导入完成",
        "orders": imported_orders,
        "operations": imported_operations,
        "skipped": skipped,
    }


@app.get("/api/dashboard")
def dashboard():
    with get_connection() as conn:
        status_rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM work_orders GROUP BY status"
        ).fetchall()
        status_counts = {row["status"]: row["c"] for row in status_rows}

        progress_rows = conn.execute(
            """
            SELECT wo.id, wo.order_no, wo.status, wo.plan_qty,
                   COALESCE(SUM(wr.quantity),0) AS reported_qty,
                   COALESCE(SUM(wr.ok_qty),0) AS ok_qty,
                   COALESCE(SUM(wr.defect_qty),0) AS defect_qty
            FROM work_orders wo
            LEFT JOIN work_reports wr ON wr.work_order_id = wo.id
            GROUP BY wo.id
            ORDER BY wo.id DESC
            """
        ).fetchall()
        progress = []
        for row in progress_rows:
            item = dict(row)
            item["progress_pct"] = round(item["ok_qty"] / item["plan_qty"] * 100, 1) if item["plan_qty"] else 0
            progress.append(item)

        employee_rows = conn.execute(
            """
            SELECT e.emp_no, e.name, e.team,
                   COALESCE(SUM(wr.ok_qty),0) AS ok_qty,
                   COALESCE(SUM(wr.ok_qty * o.piece_price),0) AS wage
            FROM employees e
            LEFT JOIN work_reports wr ON wr.emp_no = e.emp_no
            LEFT JOIN operations o ON wr.operation_id = o.id
            GROUP BY e.emp_no
            ORDER BY wage DESC
            """
        ).fetchall()

        totals = {
            "orders": conn.execute("SELECT COUNT(*) FROM work_orders").fetchone()[0],
            "operations": conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0],
            "reports": conn.execute("SELECT COUNT(*) FROM work_reports").fetchone()[0],
            "plan_qty": conn.execute("SELECT COALESCE(SUM(plan_qty),0) FROM work_orders").fetchone()[0],
            "ok_qty": conn.execute("SELECT COALESCE(SUM(ok_qty),0) FROM work_reports").fetchone()[0],
            "defect_qty": conn.execute("SELECT COALESCE(SUM(defect_qty),0) FROM work_reports").fetchone()[0],
        }
        totals["wage"] = round(
            conn.execute(
                "SELECT COALESCE(SUM(wr.ok_qty * o.piece_price),0) FROM work_reports wr JOIN operations o ON wr.operation_id=o.id"
            ).fetchone()[0],
            2,
        )
        erp_report = conn.execute(
            """SELECT COUNT(*) AS c, COALESCE(SUM(finish_qty),0) AS finish,
                      COALESCE(SUM(qua_qty),0) AS ok, COALESCE(SUM(fail_qty+scrap_qty),0) AS defect
               FROM erp_production_reports"""
        ).fetchone()
        erp_inspect = conn.execute(
            """SELECT COUNT(*) AS c, COALESCE(SUM(inspect_qty),0) AS inspect,
                      COALESCE(SUM(qualified_qty),0) AS ok, COALESCE(SUM(unqualified_qty),0) AS defect
               FROM erp_inspections"""
        ).fetchone()
        totals["erp_reports"] = erp_report["c"]
        totals["erp_finish_qty"] = erp_report["finish"]
        totals["erp_ok_qty"] = erp_report["ok"]
        totals["erp_defect_qty"] = erp_report["defect"]
        totals["erp_inspections"] = erp_inspect["c"]
        totals["erp_inspect_qty"] = erp_inspect["inspect"]
        totals["erp_inspect_ok_qty"] = erp_inspect["ok"]
        totals["erp_inspect_defect_qty"] = erp_inspect["defect"]
        erp_instock = conn.execute(
            """SELECT COUNT(*) AS c, COALESCE(SUM(real_qty),0) AS qty,
                      COUNT(DISTINCT sales_order_no) AS sales_orders
               FROM erp_production_instock"""
        ).fetchone()
        totals["erp_instock_bills"] = erp_instock["c"]
        totals["erp_instock_qty"] = erp_instock["qty"]
        totals["erp_instock_sales_orders"] = erp_instock["sales_orders"]
        erp_purchase = conn.execute(
            """SELECT COUNT(*) AS c, COALESCE(SUM(amount),0) AS amount,
                      COALESCE(SUM(order_qty),0) AS qty
               FROM erp_purchase_orders"""
        ).fetchone()
        erp_sales = conn.execute(
            """SELECT COUNT(*) AS c, COALESCE(SUM(amount),0) AS amount,
                      COALESCE(SUM(real_qty),0) AS qty
               FROM erp_sales_outstock"""
        ).fetchone()
        totals["erp_purchase_bills"] = erp_purchase["c"]
        totals["erp_purchase_amount"] = erp_purchase["amount"]
        totals["erp_purchase_qty"] = erp_purchase["qty"]
        totals["erp_sales_bills"] = erp_sales["c"]
        totals["erp_sales_amount"] = erp_sales["amount"]
        totals["erp_sales_qty"] = erp_sales["qty"]

    return {
        "status_counts": status_counts,
        "progress": progress,
        "employees": rows_to_dicts(employee_rows),
        "totals": totals,
    }


@app.get("/api/erp/config")
def get_erp_config():
    return erp.load_config(mask_password=True)


@app.post("/api/erp/config")
def save_erp_config(payload: dict):
    return erp.save_config(payload)


@app.post("/api/erp/test")
def test_erp_connection():
    try:
        return erp.test_connection(erp.load_config())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/import")
def import_from_erp():
    try:
        return erp.fetch_work_orders(erp.load_config())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/import-std-hours")
def import_std_hours_from_erp():
    try:
        return erp.fetch_std_hours(erp.load_config())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/erp/sync-status")
def erp_sync_status():
    return erp.sync_status()


@app.get("/api/erp/purchase-orders")
def erp_purchase_orders(limit: int = 100):
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT bill_no,work_date,supplier,material_code,material_name,
                      order_qty,receive_qty,stock_in_qty,tax_price,amount,delivery_date,sales_order_no
               FROM erp_purchase_orders ORDER BY id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return rows_to_dicts(rows)


@app.get("/api/erp/sales-outstock")
def erp_sales_outstock(limit: int = 100):
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT bill_no,work_date,customer,material_code,material_name,
                      must_qty,real_qty,stock_name,tax_price,amount,sales_order_no
               FROM erp_sales_outstock ORDER BY id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return rows_to_dicts(rows)


@app.get("/api/erp/reconcile")
def erp_reconcile():
    return erp.reconcile()


@app.post("/api/erp/sync/master")
def erp_sync_master(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_master_data(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/inventory")
def erp_sync_inventory(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_inventory(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/reports")
def erp_sync_reports(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_production_reports(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/instock")
def erp_sync_instock(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_production_instock(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/purchase")
def erp_sync_purchase(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_purchase_orders(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/sales")
def erp_sync_sales(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_sales_outstock(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/inspections")
def erp_sync_inspections(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_inspections(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/usage")
def erp_sync_usage(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_material_usage(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/routes")
def erp_sync_routes(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_routes(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/erp/sync/all")
def erp_sync_all(start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000):
    try:
        return erp.sync_all(erp.load_config(), start_date=start_date, end_date=end_date, max_rows=max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/std-hours")
def list_std_hours(product_code: str = ""):
    sql = "SELECT * FROM material_std_hours"
    params = []
    if product_code.strip():
        sql += " WHERE product_code LIKE ?"
        params.append(f"%{product_code.strip()}%")
    sql += " ORDER BY product_code LIMIT 200"
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@app.post("/api/cost/import")
async def import_cost_workbook(file: UploadFile = File(...)):
    content = await file.read()
    try:
        return cost.import_workbook(content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"成本表解析失败：{exc}")


@app.get("/api/cost/summary")
def cost_summary():
    return cost.summary()


@app.get("/api/cost/models")
def cost_models(
    product_model: str = "",
    product_code: str = "",
    line_name: str = "",
    order_no: str = "",
    start_date: str = "",
    end_date: str = "",
):
    return cost.model_summary(
        {
            "product_model": product_model,
            "product_code": product_code,
            "line_name": line_name,
            "order_no": order_no,
            "start_date": start_date,
            "end_date": end_date,
        }
    )


@app.get("/api/cost/order-models")
def cost_order_models(
    product_model: str = "",
    product_code: str = "",
    line_name: str = "",
    order_no: str = "",
    start_date: str = "",
    end_date: str = "",
):
    return cost.order_model_summary(
        {
            "product_model": product_model,
            "product_code": product_code,
            "line_name": line_name,
            "order_no": order_no,
            "start_date": start_date,
            "end_date": end_date,
        }
    )


@app.get("/api/cost/order-model-sections")
def cost_order_model_sections(order_no: str, model_key: str):
    return cost.order_model_sections(order_no, model_key)


@app.get("/api/cost/export")
def cost_export(
    product_model: str = "",
    product_code: str = "",
    line_name: str = "",
    order_no: str = "",
    start_date: str = "",
    end_date: str = "",
):
    content = cost.export_product_cost_csv(
        {
            "product_model": product_model,
            "product_code": product_code,
            "line_name": line_name,
            "order_no": order_no,
            "start_date": start_date,
            "end_date": end_date,
        }
    )
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="product_labor_cost.csv"'},
    )


@app.post("/api/cost/daily")
def save_cost_daily(payload: dict):
    try:
        return cost.save_cost_daily(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/cost/balance")
def save_cost_balance(payload: dict):
    try:
        return cost.save_balance_daily(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/attendance/import")
async def import_attendance(file: UploadFile = File(...)):
    content = await file.read()
    try:
        rows = attendance.parse_attendance(content, file.filename or "")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"message": "考勤表解析完成", "rows": rows}


@app.get("/api/material/balance")
def get_material_balance(work_order_id: int, operation_id: int):
    return material.balance(work_order_id, operation_id)


@app.get("/api/material/transactions")
def get_material_transactions(work_order_id: int, operation_id: int):
    return material.transactions(work_order_id, operation_id)


@app.post("/api/material/transaction")
def add_material_transaction(payload: dict):
    try:
        return material.add_transaction(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/material/transactions")
def add_material_transactions(payload: dict):
    try:
        return material.add_transactions(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/quality/inspections")
def create_inspection(payload: dict):
    try:
        return quality.create_inspection(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/quality/inspections")
def list_inspections(order_no: str = "", batch_no: str = "", limit: int = 100):
    return quality.inspections(order_no, batch_no, limit)


@app.get("/api/quality/summary")
def quality_summary():
    return quality.summary()


@app.get("/api/quality/trace")
def quality_trace(order_no: str = "", batch_no: str = "", limit: int = 50):
    return quality.trace(order_no, batch_no, limit)


@app.get("/api/inventory/batches")
def list_inventory_batches(material_code: str = "", batch_no: str = ""):
    return inventory.batches(material_code, batch_no)


@app.get("/api/inventory/ledger")
def list_inventory_ledger(material_code: str = "", batch_no: str = "", limit: int = 200):
    return inventory.ledger(material_code, batch_no, limit)


@app.get("/api/inventory/wip")
def inventory_wip():
    return inventory.wip()


@app.get("/api/inventory/summary")
def inventory_summary():
    return inventory.summary()


@app.post("/api/inventory/receive")
def receive_inventory(payload: dict):
    try:
        return inventory.receive(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/inventory/counts")
def list_inventory_counts(limit: int = 100):
    return inventory.counts(limit)


@app.get("/api/inventory/counts/{count_id}")
def get_inventory_count(count_id: int):
    try:
        return inventory.count_detail(count_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/inventory/counts")
def create_inventory_count(payload: dict):
    try:
        return inventory.create_count(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/inventory/transfers")
def list_inventory_transfers(limit: int = 100):
    return inventory.transfers(limit)


@app.post("/api/inventory/transfers")
def create_inventory_transfer(payload: dict):
    try:
        return inventory.transfer(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

import json
import re
from datetime import datetime
from pathlib import Path

import requests

from .database import get_connection

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "erp.json"

DEFAULT_FIELD_KEYS = (
    "FBillNo,FMaterialID.FNumber,FMaterialID.FName,FQty,"
    "FPlanStartDate,FPlanFinishDate,FWorkShopID.FName,FStatus,FSaleOrderNo"
)

DEFAULT_CONFIG = {
    "base_url": "http://121.36.213.44",
    "acct_id": "610742c2894e95",
    "acct_name": "格立光电",
    "username": "qaai01",
    "password": "",
    "lcid": 2052,
    "form_id": "PRD_MO",
    "field_keys": DEFAULT_FIELD_KEYS,
    "std_form_id": "BD_MATERIAL",
    "std_field_keys": "FNumber,FName,FSpecification,FBaseUnitId.FName,FPerUnitStandHour",
    "std_code_index": 0,
    "std_name_index": 1,
    "std_spec_index": 2,
    "std_unit_index": 3,
    "std_hours_index": 4,
    "std_filter_string": "FPerUnitStandHour > 0",
    "std_limit": 1000,
    "top_row_count": 100,
    "status_map": {
        "1": "待生产",
        "2": "待生产",
        "3": "待生产",
        "4": "生产中",
        "5": "已完工",
        "6": "已完工",
        "7": "已完工",
        "C": "已完工",
    },
}


def load_config(mask_password: bool = False) -> dict:
    config = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            config.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    if mask_password and config.get("password"):
        config["password"] = "******"
    return config


def save_config(config: dict) -> dict:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    current = load_config()
    current.update({k: v for k, v in config.items() if v not in (None, "")})
    CONFIG_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        CONFIG_PATH.chmod(0o600)
    except Exception:
        pass
    return load_config(mask_password=True)


def api_url(base_url: str, service: str) -> str:
    base = base_url.rstrip("/")
    if not base.endswith("/k3cloud"):
        base = f"{base}/k3cloud"
    if service.endswith(".common.kdsvc"):
        return f"{base}/{service}"
    return f"{base}/{service}.common.kdsvc"


def _session_and_login(config: dict):
    if not config.get("password"):
        raise RuntimeError("请先在 ERP 接入页填写密码")
    session = requests.Session()
    auth_url = api_url(config["base_url"], "Kingdee.BOS.WebApi.ServicesStub.AuthService.ValidateUser")
    payload = {
        "acctid": config["acct_id"],
        "username": config["username"],
        "password": config["password"],
        "lcid": int(config.get("lcid") or 2052),
    }
    try:
        response = session.post(
            auth_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json;charset=UTF-8"},
            timeout=20,
        )
        response.raise_for_status()
        try:
            data = response.json()
        except Exception:
            raise RuntimeError(response.text[:300])
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"连接 ERP 失败：{exc}")

    if not isinstance(data, dict):
        raise RuntimeError(f"ERP 登录返回格式异常：{str(data)[:200]}")
    result = data.get("Result") or {}
    login_type = result.get("LoginResultType")
    if login_type is None:
        login_type = data.get("LoginResultType")
    if login_type != 1:
        message = (
            data.get("Message")
            or result.get("Message")
            or "账号或账套验证失败"
        )
        raise RuntimeError(str(message))
    return session


def test_connection(config: dict) -> dict:
    _session_and_login(config)
    return {"ok": True, "message": "ERP 连接成功"}


def _query_rows(
    config: dict,
    form_id: str,
    field_keys: str,
    filter_string: str = "",
    order_string: str = "",
    limit: int = 2000,
    start_row: int = 0,
    session=None,
) -> list:
    """通用 ERP 单据查询，返回行数组；表单不存在或字段错误时抛出明确错误。"""
    sess = session or _session_and_login(config)
    url = api_url(
        config["base_url"],
        "Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery",
    )
    payload = {
        "FormId": form_id,
        "FieldKeys": field_keys,
        "FilterString": filter_string,
        "OrderString": order_string,
        "TopRowCount": 0,
        "StartRow": start_row,
        "Limit": limit,
    }
    response = sess.post(
        url,
        data={"data": json.dumps(payload, ensure_ascii=False)},
        timeout=120,
    )
    response.raise_for_status()
    data = response.json()
    rows = data if isinstance(data, list) else (data.get("Result") or data.get("Data") or [])
    if not isinstance(rows, list):
        raise RuntimeError(f"ERP {form_id} 返回格式无法识别：{str(data)[:200]}")
    if rows and isinstance(rows[0], dict) and "Result" in rows[0]:
        status = rows[0]["Result"].get("ResponseStatus", {})
        errors = status.get("Errors") or []
        message = errors[0].get("Message") if errors else "ERP 查询失败"
        raise RuntimeError(f"ERP {form_id} 查询失败：{message}")
    return rows


def _date_filter(start_date=None, end_date=None, field_name="FDate") -> str:
    """构造 K3Cloud 日期过滤串；日期仅接受 YYYY-MM-DD，避免注入。"""
    parts = []
    for label, value, op in (("start", start_date, ">="), ("end", end_date, "<=")):
        if not value:
            continue
        text = str(value).strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            raise ValueError(f"{label} 日期格式必须为 YYYY-MM-DD")
        parts.append(f"{field_name} {op} '{text}'")
    return " AND ".join(parts)


def _paged_rows(config, session, form_id, field_keys, filter_string="", order_string="", page_size=1000, max_rows=200000):
    rows = []
    start = 0
    while start < max_rows:
        batch = _query_rows(
            config,
            form_id,
            field_keys,
            filter_string,
            order_string,
            limit=page_size,
            start_row=start,
            session=session,
        )
        rows.extend(batch)
        if len(batch) < page_size:
            break
        start += page_size
    return rows


def _value(row, index, default=""):
    if len(row) <= index or row[index] is None:
        return default
    return str(row[index]).strip()


def _number(row, index, default=0.0):
    try:
        return float(row[index] or 0)
    except (TypeError, ValueError, IndexError):
        return default


def _date(row, index):
    value = _value(row, index)
    return value[:10] if value else ""


def _log_sync(conn, sync_type: str, result: dict) -> None:
    conn.execute(
        """INSERT INTO erp_sync_log(sync_type,rows,imported,updated,skipped,message,created_at)
           VALUES(?,?,?,?,?,?,?)""",
        (
            sync_type,
            result.get("rows", 0),
            result.get("imported", 0),
            result.get("updated", 0),
            result.get("skipped", 0),
            result.get("message", ""),
            datetime.now().isoformat(timespec="seconds"),
        ),
    )


MASTER_MATERIAL_FIELDS = "FNumber,FName,FSpecification,FBaseUnitId.FName"
MASTER_EMPLOYEE_FIELDS = "FNumber,FName,FStaffNumber,FPostDept.FName,FUserId"
MASTER_SUPPLIER_FIELDS = "FNumber,FName,FShortName"
INVENTORY_FIELDS = "FStockId.FName,FMaterialId.FNumber,FMaterialId.FName,FLot,FQty,FAVBQty,FUpdateTime"
REPORT_FIELDS = (
    "FBillNo,FDate,FMoBillNo,FMaterialId.FNumber,FFinishQty,FQuaQty,FFailQty,"
    "FScrapQty,FReworkQty,FShiftGroupId.FName,FLot,FHrWorkTime,FHrPrepareTime"
)
INSPECTION_FIELDS = (
    "FBillNo,FDate,FMaterialId.FNumber,FInspectQty,FQualifiedQty,FUnqualifiedQty,"
    "FInspectResult,FLot,FSupplierId.FName,FInspectDepId.FName,FInspectorId.FName"
)
PRODUCTION_INSTOCK_FIELDS = (
    "FBillNo,FDate,FStockOrgId.FName,FSTOCKERID.FName,FMaterialId.FNumber,"
    "FMaterialId.FName,FInStockType,FRealQty,FStockId.FName,FLot,FMoBillNo,"
    "F_SCRK_PoNo,FProduceDate"
)
PURCHASE_ORDER_FIELDS = (
    "FBillNo,FDate,FSupplierId.FName,FPurchaseDeptId.FName,FDocumentStatus,FCloseStatus,"
    "FMaterialId.FNumber,FMaterialId.FName,FQty,FReceiveQty,FStockInQty,FRemainReceiveQty,"
    "FRemainStockINQty,FTaxPrice,FEntryAmount,FDeliveryDate,F_CGDD_SalesNO"
)
SALES_OUTSTOCK_FIELDS = (
    "FBillNo,FDate,FCustomerID.FName,FSaleOrgId.FName,FStockOrgId.FName,FDeliveryDeptID.FName,"
    "FSaleDeptID.FName,FMaterialID.FNumber,FMaterialID.FName,FMustQty,FRealQty,FStockID.FName,"
    "FTaxPrice,FAmount,FSoorDerno,FARStatus,FSignQty"
)
USAGE_FIELDS = (
    "FBillNo,FMOBillNO,FMaterialID2.FNumber,FNeedQty2,FPickedQty,FRePickedQty,"
    "FGoodReturnQty,FINCDefectReturnQty,FProcessDefectReturnQty,FScrapQty,FWipQty,FLot"
)
ROUTE_FIELDS = "FNumber,FName,FMATERIALID.FNumber,FOperNumber,FProcessId.FName,FAllocateWorkTime"


def sync_master_data(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    materials = _paged_rows(config, sess, "BD_MATERIAL", MASTER_MATERIAL_FIELDS, order_string="FNumber ASC", max_rows=max_rows)
    employees = _paged_rows(config, sess, "BD_Empinfo", MASTER_EMPLOYEE_FIELDS, order_string="FNumber ASC", max_rows=max_rows)
    suppliers = _paged_rows(config, sess, "BD_SUPPLIER", MASTER_SUPPLIER_FIELDS, order_string="FNumber ASC", max_rows=max_rows)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    with get_connection() as conn:
        for row in materials:
            code = _value(row, 0)
            if not code:
                continue
            conn.execute(
                """INSERT INTO materials(material_code,name,spec,unit) VALUES(?,?,?,?)
                   ON CONFLICT(material_code) DO UPDATE SET name=excluded.name,spec=excluded.spec,unit=excluded.unit""",
                (code, _value(row, 1), _value(row, 2), _value(row, 3)),
            )
            imported += 1
        for row in employees:
            emp_no = _value(row, 2) or _value(row, 0)
            if not emp_no:
                continue
            conn.execute(
                """INSERT INTO employees(emp_no,name,team,wecom_userid) VALUES(?,?,?,?)
                   ON CONFLICT(emp_no) DO UPDATE SET name=excluded.name,team=excluded.team,wecom_userid=excluded.wecom_userid""",
                (emp_no, _value(row, 1), _value(row, 3), _value(row, 4)),
            )
            imported += 1
        for row in suppliers:
            code = _value(row, 0)
            if not code:
                continue
            conn.execute(
                """INSERT INTO suppliers(supplier_code,name,short_name) VALUES(?,?,?)
                   ON CONFLICT(supplier_code) DO UPDATE SET name=excluded.name,short_name=excluded.short_name""",
                (code, _value(row, 1), _value(row, 2)),
            )
            imported += 1
        result = {
            "message": "主数据同步完成",
            "rows": len(materials) + len(employees) + len(suppliers),
            "imported": imported,
            "updated": 0,
            "skipped": 0,
            "materials": len(materials),
            "employees": len(employees),
            "suppliers": len(suppliers),
        }
        _log_sync(conn, "主数据", result)
    return result


def sync_inventory(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(config, sess, "STK_Inventory", INVENTORY_FIELDS, order_string="FMaterialId.FNumber ASC", max_rows=max_rows)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    with get_connection() as conn:
        for row in rows:
            location = _value(row, 0) or "ERP仓库"
            code = _value(row, 1)
            if not code:
                continue
            batch_no = _value(row, 3) or "DEFAULT"
            quantity = _number(row, 4)
            name = _value(row, 2)
            updated_at = _value(row, 6)
            conn.execute(
                """INSERT INTO inventory_batches(
                    material_code,batch_no,location,quantity,unit,supplier,received_at,created_at,source
                ) VALUES(?,?,?,?,'','',?,?, 'ERP-STK_Inventory')
                ON CONFLICT(material_code,batch_no,location) DO UPDATE SET
                    quantity=excluded.quantity, received_at=excluded.received_at, source='ERP-STK_Inventory'""",
                (code, batch_no, location, quantity, updated_at[:10], now),
            )
            imported += 1
        result = {"message": "ERP 即时库存同步完成", "rows": len(rows), "imported": imported, "updated": 0, "skipped": len(rows) - imported}
        _log_sync(conn, "即时库存", result)
    return result


def sync_production_reports(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(config, sess, "PRD_MORPT", REPORT_FIELDS, filter_string=_date_filter(start_date, end_date), order_string="FDate DESC", max_rows=max_rows)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    updated = 0
    with get_connection() as conn:
        for row in rows:
            bill_no = _value(row, 0)
            mo_bill_no = _value(row, 2)
            material_code = _value(row, 3)
            batch_no = _value(row, 10) or "DEFAULT"
            if not bill_no or not material_code:
                continue
            existing = conn.execute(
                """SELECT id FROM erp_production_reports
                   WHERE bill_no=? AND mo_bill_no=? AND material_code=? AND batch_no=?""",
                (bill_no, mo_bill_no, material_code, batch_no),
            ).fetchone()
            values = (
                _date(row, 1),
                _number(row, 4),
                _number(row, 5),
                _number(row, 6),
                _number(row, 7),
                _number(row, 8),
                _value(row, 9),
                _number(row, 11) + _number(row, 12),
                now,
            )
            if existing:
                conn.execute(
                    """UPDATE erp_production_reports SET work_date=?,finish_qty=?,qua_qty=?,fail_qty=?,
                       scrap_qty=?,rework_qty=?,shift_group=?,labor_hours=?,created_at=? WHERE id=?""",
                    values + (existing["id"],),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO erp_production_reports(
                        bill_no,work_date,mo_bill_no,material_code,finish_qty,qua_qty,fail_qty,
                        scrap_qty,rework_qty,shift_group,batch_no,labor_hours,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        bill_no, values[0], mo_bill_no, material_code,
                        values[1], values[2], values[3], values[4], values[5], values[6],
                        batch_no, values[7], values[8],
                    ),
                )
                imported += 1
        result = {"message": "ERP 生产汇报同步完成", "rows": len(rows), "imported": imported, "updated": updated, "skipped": len(rows) - imported - updated}
        _log_sync(conn, "生产汇报", result)
    return result


def sync_production_instock(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(
        config,
        sess,
        "PRD_INSTOCK",
        PRODUCTION_INSTOCK_FIELDS,
        filter_string=_date_filter(start_date, end_date),
        order_string="FDate DESC",
        max_rows=max_rows,
    )
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    updated = 0
    skipped = 0
    with get_connection() as conn:
        for row in rows:
            bill_no = _value(row, 0)
            material_code = _value(row, 4)
            mo_bill_no = _value(row, 10)
            batch_no = _value(row, 9) or "DEFAULT"
            if not bill_no or not material_code:
                skipped += 1
                continue
            existing = conn.execute(
                """SELECT id FROM erp_production_instock
                   WHERE bill_no=? AND material_code=? AND batch_no=? AND mo_bill_no=?""",
                (bill_no, material_code, batch_no, mo_bill_no),
            ).fetchone()
            values = (
                _date(row, 1),
                _value(row, 2),
                _value(row, 3),
                _value(row, 5),
                _value(row, 6),
                _number(row, 7),
                _value(row, 8),
                _value(row, 11),
                _date(row, 12),
                now,
            )
            if existing:
                conn.execute(
                    """UPDATE erp_production_instock SET work_date=?,stock_org=?,stocker=?,material_name=?,
                       in_stock_type=?,real_qty=?,stock_name=?,sales_order_no=?,produce_date=?,created_at=?
                       WHERE id=?""",
                    values + (existing["id"],),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO erp_production_instock(
                        bill_no,work_date,stock_org,stocker,material_code,material_name,in_stock_type,
                        real_qty,stock_name,batch_no,mo_bill_no,sales_order_no,produce_date,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        bill_no,
                        values[0],
                        values[1],
                        values[2],
                        material_code,
                        values[3],
                        values[4],
                        values[5],
                        values[6],
                        batch_no,
                        mo_bill_no,
                        values[7],
                        values[8],
                        values[9],
                    ),
                )
                imported += 1
        result = {
            "message": "ERP 生产入库同步完成",
            "rows": len(rows),
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
        }
        _log_sync(conn, "生产入库", result)
    return result


def sync_purchase_orders(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(config, sess, "PUR_PurchaseOrder", PURCHASE_ORDER_FIELDS, filter_string=_date_filter(start_date, end_date), order_string="FDate DESC", max_rows=max_rows)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    updated = 0
    skipped = 0
    with get_connection() as conn:
        for row in rows:
            bill_no = _value(row, 0)
            material_code = _value(row, 6)
            sales_order_no = _value(row, 16)
            if not bill_no or not material_code:
                skipped += 1
                continue
            existing = conn.execute(
                """SELECT id FROM erp_purchase_orders
                   WHERE bill_no=? AND material_code=? AND sales_order_no=?""",
                (bill_no, material_code, sales_order_no),
            ).fetchone()
            values = (
                _date(row, 1),
                _value(row, 2),
                _value(row, 3),
                _value(row, 4),
                _value(row, 5),
                _value(row, 7),
                _number(row, 8),
                _number(row, 9),
                _number(row, 10),
                _number(row, 11),
                _number(row, 12),
                _number(row, 13),
                _number(row, 14),
                _date(row, 15),
                now,
            )
            if existing:
                conn.execute(
                    """UPDATE erp_purchase_orders SET work_date=?,supplier=?,department=?,document_status=?,
                       close_status=?,material_name=?,order_qty=?,receive_qty=?,stock_in_qty=?,
                       remain_receive_qty=?,remain_stockin_qty=?,tax_price=?,amount=?,delivery_date=?,created_at=?
                       WHERE id=?""",
                    values + (existing["id"],),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO erp_purchase_orders(
                        bill_no,work_date,supplier,department,document_status,close_status,material_code,
                        material_name,order_qty,receive_qty,stock_in_qty,remain_receive_qty,
                        remain_stockin_qty,tax_price,amount,delivery_date,sales_order_no,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (bill_no,) + values[:5] + (material_code,) + values[5:14] + (sales_order_no, values[14]),
                )
                imported += 1
        result = {
            "message": "ERP 采购订单同步完成",
            "rows": len(rows),
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
        }
        _log_sync(conn, "采购订单", result)
    return result


def sync_sales_outstock(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(config, sess, "SAL_OUTSTOCK", SALES_OUTSTOCK_FIELDS, filter_string=_date_filter(start_date, end_date), order_string="FDate DESC", max_rows=max_rows)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    updated = 0
    skipped = 0
    with get_connection() as conn:
        for row in rows:
            bill_no = _value(row, 0)
            material_code = _value(row, 7)
            sales_order_no = _value(row, 14)
            if not bill_no or not material_code:
                skipped += 1
                continue
            existing = conn.execute(
                """SELECT id FROM erp_sales_outstock
                   WHERE bill_no=? AND material_code=? AND sales_order_no=?""",
                (bill_no, material_code, sales_order_no),
            ).fetchone()
            values = (
                _date(row, 1),
                _value(row, 2),
                _value(row, 3),
                _value(row, 4),
                _value(row, 5),
                _value(row, 6),
                _value(row, 8),
                _number(row, 9),
                _number(row, 10),
                _value(row, 11),
                _number(row, 12),
                _number(row, 13),
                _value(row, 15),
                _number(row, 16),
                now,
            )
            if existing:
                conn.execute(
                    """UPDATE erp_sales_outstock SET work_date=?,customer=?,sale_org=?,stock_org=?,
                       delivery_dept=?,sale_dept=?,material_name=?,must_qty=?,real_qty=?,stock_name=?,
                       tax_price=?,amount=?,ar_status=?,sign_qty=?,created_at=? WHERE id=?""",
                    values + (existing["id"],),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO erp_sales_outstock(
                        bill_no,work_date,customer,sale_org,stock_org,delivery_dept,sale_dept,material_code,
                        material_name,must_qty,real_qty,stock_name,tax_price,amount,sales_order_no,
                        ar_status,sign_qty,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (bill_no,) + values[:6] + (material_code,) + values[6:12] + (sales_order_no,) + values[12:],
                )
                imported += 1
        result = {
            "message": "ERP 销售出库同步完成",
            "rows": len(rows),
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
        }
        _log_sync(conn, "销售出库", result)
    return result


def sync_inspections(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(config, sess, "QM_InspectBill", INSPECTION_FIELDS, filter_string=_date_filter(start_date, end_date), order_string="FDate DESC", max_rows=max_rows)
    result_map = {"1": "合格", "2": "不合格", "3": "让步接收", "4": "报废"}
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    updated = 0
    with get_connection() as conn:
        for row in rows:
            bill_no = _value(row, 0)
            material_code = _value(row, 2)
            batch_no = _value(row, 7) or "DEFAULT"
            if not bill_no or not material_code:
                continue
            existing = conn.execute(
                """SELECT id FROM erp_inspections
                   WHERE bill_no=? AND material_code=? AND batch_no=?""",
                (bill_no, material_code, batch_no),
            ).fetchone()
            raw_result = _value(row, 6)
            values = (
                _date(row, 1),
                _number(row, 3),
                _number(row, 4),
                _number(row, 5),
                result_map.get(raw_result, raw_result),
                _value(row, 8),
                _value(row, 9),
                _value(row, 10),
                now,
            )
            if existing:
                conn.execute(
                    """UPDATE erp_inspections SET work_date=?,inspect_qty=?,qualified_qty=?,unqualified_qty=?,
                       inspect_result=?,supplier=?,department=?,inspector=?,created_at=? WHERE id=?""",
                    values + (existing["id"],),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO erp_inspections(
                        bill_no,work_date,material_code,inspect_qty,qualified_qty,unqualified_qty,
                        inspect_result,batch_no,supplier,department,inspector,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        bill_no, values[0], material_code,
                        values[1], values[2], values[3], values[4], batch_no,
                        values[5], values[6], values[7], values[8],
                    ),
                )
                imported += 1
        result = {"message": "ERP 检验单同步完成", "rows": len(rows), "imported": imported, "updated": updated, "skipped": len(rows) - imported - updated}
        _log_sync(conn, "检验单", result)
    return result


def sync_material_usage(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(config, sess, "PRD_PPBOM", USAGE_FIELDS, order_string="FMOBillNO ASC", max_rows=max_rows)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    updated = 0
    with get_connection() as conn:
        for row in rows:
            bill_no = _value(row, 0)
            mo_bill_no = _value(row, 1)
            component_code = _value(row, 2)
            batch_no = _value(row, 11) or "DEFAULT"
            if not bill_no or not component_code:
                continue
            existing = conn.execute(
                """SELECT id FROM erp_material_usage
                   WHERE bill_no=? AND mo_bill_no=? AND component_code=? AND batch_no=?""",
                (bill_no, mo_bill_no, component_code, batch_no),
            ).fetchone()
            values = (
                _value(row, 3) or "",
                _number(row, 3),
                _number(row, 4),
                _number(row, 5),
                _number(row, 6) + _number(row, 7) + _number(row, 8),
                _number(row, 9),
                _number(row, 10),
                now,
            )
            if existing:
                conn.execute(
                    """UPDATE erp_material_usage SET material_code=?,need_qty=?,picked_qty=?,replenish_qty=?,
                       return_qty=?,scrap_qty=?,wip_qty=?,created_at=? WHERE id=?""",
                    values + (existing["id"],),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO erp_material_usage(
                        bill_no,mo_bill_no,material_code,component_code,need_qty,picked_qty,
                        replenish_qty,return_qty,scrap_qty,wip_qty,batch_no,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (bill_no, mo_bill_no) + values[:1] + (component_code,) + values[1:7] + (batch_no,) + values[7:],
                )
                imported += 1
        result = {"message": "ERP 用料清单同步完成", "rows": len(rows), "imported": imported, "updated": updated, "skipped": len(rows) - imported - updated}
        _log_sync(conn, "用料清单", result)
    return result


def sync_routes(config: dict, session=None, start_date: str | None = None, end_date: str | None = None, max_rows: int = 200000) -> dict:
    sess = session or _session_and_login(config)
    rows = _paged_rows(config, sess, "ENG_ROUTE", ROUTE_FIELDS, order_string="FNumber ASC", max_rows=max_rows)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0
    with get_connection() as conn:
        for row in rows:
            route_no = _value(row, 0)
            material_code = _value(row, 2)
            op_no = _value(row, 3) or "0"
            if not route_no or not material_code:
                continue
            conn.execute(
                """INSERT INTO erp_routes(route_no,route_name,material_code,op_no,op_name,std_minutes,created_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(route_no,material_code,op_no) DO UPDATE SET
                       route_name=excluded.route_name, op_name=excluded.op_name,
                       std_minutes=excluded.std_minutes, created_at=excluded.created_at""",
                (route_no, _value(row, 1), material_code, op_no, _value(row, 4), _number(row, 5), now),
            )
            imported += 1
        result = {"message": "ERP 工艺路线同步完成", "rows": len(rows), "imported": imported, "updated": 0, "skipped": len(rows) - imported}
        _log_sync(conn, "工艺路线", result)
    return result


def sync_all(
    config: dict,
    start_date: str | None = None,
    end_date: str | None = None,
    max_rows: int = 200000,
) -> dict:
    session = _session_and_login(config)
    date_args = (start_date, end_date, max_rows)
    steps = {}
    steps["主数据"] = sync_master_data(config, session, max_rows=max_rows)
    steps["工单"] = fetch_work_orders(config)
    steps["标准工时"] = fetch_std_hours(config)
    steps["即时库存"] = sync_inventory(config, session, max_rows=max_rows)
    steps["生产汇报"] = sync_production_reports(config, session, *date_args)
    steps["生产入库"] = sync_production_instock(config, session, *date_args)
    steps["采购订单"] = sync_purchase_orders(config, session, *date_args)
    steps["销售出库"] = sync_sales_outstock(config, session, *date_args)
    steps["检验单"] = sync_inspections(config, session, *date_args)
    steps["用料清单"] = sync_material_usage(config, session, max_rows=max_rows)
    steps["工艺路线"] = sync_routes(config, session, max_rows=max_rows)
    return {"message": "ERP 同步完成", "start_date": start_date, "end_date": end_date, "steps": steps}


def sync_status() -> dict:
    tables = {
        "materials": "materials",
        "employees": "employees",
        "suppliers": "suppliers",
        "work_orders": "work_orders",
        "material_std_hours": "material_std_hours",
        "inventory_batches": "inventory_batches",
        "erp_production_reports": "erp_production_reports",
        "erp_production_instock": "erp_production_instock",
        "erp_purchase_orders": "erp_purchase_orders",
        "erp_sales_outstock": "erp_sales_outstock",
        "erp_inspections": "erp_inspections",
        "erp_material_usage": "erp_material_usage",
        "erp_routes": "erp_routes",
    }
    with get_connection() as conn:
        counts = {key: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for key, table in tables.items()}
        logs = [dict(row) for row in conn.execute(
            "SELECT sync_type,rows,imported,updated,skipped,message,created_at FROM erp_sync_log ORDER BY id DESC LIMIT 8"
        ).fetchall()]
    return {"counts": counts, "logs": logs}


def reconcile() -> dict:
    """ERP 落地数据与 MES 执行数据的口径对账；差异不代表错误，需结合备注判断。"""
    with get_connection() as conn:
        def one(sql, default=0):
            row = conn.execute(sql).fetchone()
            return row[0] if row and row[0] is not None else default

        items = [
            {
                "项目": "生产汇报记录数",
                "ERP": one("SELECT COUNT(*) FROM erp_production_reports"),
                "MES": one("SELECT COUNT(*) FROM work_reports"),
                "单位": "条",
                "口径说明": "ERP 按汇报单明细，MES 按报工明细；导入范围不同会有差异",
            },
            {
                "项目": "合格数量",
                "ERP": round(one("SELECT COALESCE(SUM(qua_qty),0) FROM erp_production_reports"), 2),
                "MES": round(one("SELECT COALESCE(SUM(ok_qty),0) FROM work_reports"), 2),
                "单位": "件",
                "口径说明": "ERP 汇报合格数 vs MES 报工合格数",
            },
            {
                "项目": "生产入库数量",
                "ERP": round(one("SELECT COALESCE(SUM(real_qty),0) FROM erp_production_instock"), 2),
                "MES": round(one("SELECT COALESCE(SUM(ok_qty),0) FROM work_reports"), 2),
                "单位": "件",
                "口径说明": "ERP 实收数量 vs MES 报工合格数；含跨期和直接入库差异",
            },
            {
                "项目": "检验记录数",
                "ERP": one("SELECT COUNT(*) FROM erp_inspections"),
                "MES": one("SELECT COUNT(*) FROM quality_records"),
                "单位": "条",
                "口径说明": "ERP 检验单 vs MES 自建检验记录",
            },
            {
                "项目": "用料清单记录数",
                "ERP": one("SELECT COUNT(*) FROM erp_material_usage"),
                "MES": one("SELECT COUNT(*) FROM material_transactions"),
                "单位": "条",
                "口径说明": "ERP PPBOM 用料明细 vs MES 物料事务明细",
            },
            {
                "项目": "ERP 工单数",
                "ERP": one("SELECT COUNT(*) FROM work_orders WHERE k3_order_no IS NOT NULL"),
                "MES": one("SELECT COUNT(*) FROM work_orders"),
                "单位": "张",
                "口径说明": "MES 中来自 K3Cloud 的工单 vs 全部工单",
            },
        ]
    for item in items:
        item["差异"] = round(float(item["ERP"]) - float(item["MES"]), 2)
    return {"items": items, "generated_at": datetime.now().isoformat(timespec="seconds")}


def fetch_work_orders(config: dict) -> dict:
    session = _session_and_login(config)
    query_url = api_url(
        config["base_url"],
        "Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery",
    )
    payload = {
        "FormId": config.get("form_id") or "PRD_MO",
        "FieldKeys": config.get("field_keys") or DEFAULT_FIELD_KEYS,
        "FilterString": config.get("filter_string") or "",
        "OrderString": "FBillNo DESC",
        "TopRowCount": int(config.get("top_row_count") or 100),
        "StartRow": 0,
        "Limit": int(config.get("top_row_count") or 100),
    }
    try:
        response = session.post(
            query_url,
            data={"data": json.dumps(payload, ensure_ascii=False)},
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        raise RuntimeError(f"ERP 查询失败：{exc}")

    rows = data if isinstance(data, list) else (data.get("Result") or data.get("Data") or [])
    if not isinstance(rows, list):
        raise RuntimeError(f"ERP 返回格式无法识别：{str(data)[:200]}")

    status_map = config.get("status_map") or {}
    grouped = {}
    skipped = 0

    def value_at(row, index):
        return str(row[index]).strip() if len(row) > index and row[index] is not None else ""

    for row in rows:
        if not row or len(row) < 4:
            skipped += 1
            continue
        bill_no = str(row[0] or "").strip()
        if not bill_no:
            skipped += 1
            continue
        try:
            qty = int(float(row[3] or 0))
        except (TypeError, ValueError):
            qty = 0
        item = grouped.setdefault(
            bill_no,
            {
                "bill_no": bill_no,
                "plan_qty": 0,
                "materials": [],
                "sales_orders": [],
                "plan_start": "",
                "plan_end": "",
                "workshop": "",
                "status": "",
            },
        )
        item["plan_qty"] += qty
        material_code = value_at(row, 1)
        material_name = value_at(row, 2)
        if material_code and material_name and (material_code, material_name) not in item["materials"]:
            item["materials"].append((material_code, material_name))
        sales_order_no = value_at(row, 8)
        if sales_order_no and sales_order_no not in item["sales_orders"]:
            item["sales_orders"].append(sales_order_no)
        for field, index in (("plan_start", 4), ("plan_end", 5), ("workshop", 6), ("status", 7)):
            if not item[field]:
                item[field] = value_at(row, index)

    imported = 0
    updated = 0
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection() as conn:
        for item in grouped.values():
            raw_status = item["status"]
            status = status_map.get(raw_status, raw_status)
            if status not in ("待生产", "生产中", "已完工", "暂停"):
                status = "待生产"
            material_code, material_name = item["materials"][0] if item["materials"] else ("", "")
            sales_order_no = ",".join(item["sales_orders"][:5])
            for code, name in item["materials"]:
                conn.execute(
                    """INSERT INTO materials(material_code,name,spec,unit) VALUES(?,?,?,?)
                       ON CONFLICT(material_code) DO UPDATE SET name=excluded.name""",
                    (code, name, "", "件"),
                )
            existing = conn.execute(
                "SELECT id FROM work_orders WHERE k3_order_no=?", (item["bill_no"],)
            ).fetchone()
            if existing:
                conn.execute(
                    """UPDATE work_orders SET material_code=?,plan_qty=?,plan_start=?,plan_end=?,
                       workshop=?,status=?,sales_order_no=? WHERE id=?""",
                    (
                        material_code,
                        item["plan_qty"],
                        item["plan_start"],
                        item["plan_end"],
                        item["workshop"],
                        status,
                        sales_order_no,
                        existing["id"],
                    ),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO work_orders(
                        order_no,k3_order_no,sales_order_no,material_code,plan_qty,unit,plan_start,plan_end,
                        workshop,route,priority,status,customer,remark,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item["bill_no"],
                        item["bill_no"],
                        sales_order_no,
                        material_code,
                        item["plan_qty"],
                        "件",
                        item["plan_start"],
                        item["plan_end"],
                        item["workshop"],
                        "",
                        "中",
                        status,
                        "",
                        "ERP 导入",
                        now,
                    ),
                )
                imported += 1

    return {
        "message": "ERP 导入完成",
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
    }


def fetch_std_hours(config: dict) -> dict:
    """从 ERP 物料主数据抓取标准工时，写入本地标准工时表。"""
    session = _session_and_login(config)
    query_url = api_url(
        config["base_url"],
        "Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery",
    )
    limit = int(config.get("std_limit") or 1000)
    rows = []
    start = 0
    try:
        while start < 50000:
            payload = {
                "FormId": config.get("std_form_id") or "BD_MATERIAL",
                "FieldKeys": config.get("std_field_keys") or DEFAULT_CONFIG["std_field_keys"],
                "FilterString": config.get("std_filter_string") or "",
                "OrderString": "FNumber ASC",
                "TopRowCount": 0,
                "StartRow": start,
                "Limit": limit,
            }
            response = session.post(
                query_url,
                data={"data": json.dumps(payload, ensure_ascii=False)},
                timeout=60,
            )
            response.raise_for_status()
            data = response.json()
            batch = data if isinstance(data, list) else (data.get("Result") or data.get("Data") or [])
            if not isinstance(batch, list):
                raise RuntimeError(f"ERP 标准工时返回格式无法识别：{str(data)[:200]}")
            rows.extend(batch)
            if len(batch) < limit:
                break
            start += limit
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"ERP 标准工时查询失败：{exc}")

    def idx(key):
        return int(config.get(key) or 0)

    code_i, name_i, spec_i = idx("std_code_index"), idx("std_name_index"), idx("std_spec_index")
    unit_i, hours_i = idx("std_unit_index"), idx("std_hours_index")

    def value_at(row, index):
        return str(row[index]).strip() if len(row) > index and row[index] is not None else ""

    imported = 0
    skipped = 0
    seen_codes = set()
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection() as conn:
        for row in rows:
            if not row:
                skipped += 1
                continue
            code = value_at(row, code_i)
            try:
                hours = float(value_at(row, hours_i) or 0)
            except (TypeError, ValueError):
                hours = 0
            if not code or hours <= 0:
                skipped += 1
                continue
            if code in seen_codes:
                skipped += 1
                continue
            seen_codes.add(code)
            conn.execute(
                """INSERT INTO material_std_hours(
                    product_code,product_name,spec_model,std_hours,unit,source,created_at
                ) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(product_code) DO UPDATE SET
                    product_name=excluded.product_name, spec_model=excluded.spec_model,
                    std_hours=excluded.std_hours, unit=excluded.unit, source=excluded.source""",
                (
                    code,
                    value_at(row, name_i),
                    value_at(row, spec_i),
                    hours,
                    value_at(row, unit_i),
                    "ERP-BD_MATERIAL",
                    now,
                ),
            )
            imported += 1
    return {"message": "ERP 标准工时导入完成", "imported": imported, "skipped": skipped}

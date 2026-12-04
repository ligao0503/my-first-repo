import json
from datetime import datetime
from pathlib import Path

import requests

from .database import get_connection

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "erp.json"

DEFAULT_FIELD_KEYS = (
    "FBillNo,FMaterialID.FNumber,FMaterialID.FName,FQty,"
    "FPlanStartDate,FPlanFinishDate,FWorkShopID.FName,FStatus,FCustomerID.FName,FSaleOrderNo"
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
    "std_field_keys": "FNumber,FName,FSpecification,FBaseUnitId.FName,FStandardManHour,FStandardCost",
    "std_code_index": 0,
    "std_name_index": 1,
    "std_spec_index": 2,
    "std_unit_index": 3,
    "std_hours_index": 4,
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
    if login_type != 1:
        message = data.get("Message") or result.get("Message") or "账号或账套验证失败"
        raise RuntimeError(str(message))
    return session


def test_connection(config: dict) -> dict:
    _session_and_login(config)
    return {"ok": True, "message": "ERP 连接成功"}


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
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json;charset=UTF-8"},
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
    imported = 0
    updated = 0
    skipped = 0

    with get_connection() as conn:
        for row in rows:
            if not row or len(row) < 4:
                skipped += 1
                continue
            bill_no = str(row[0] or "").strip()
            if not bill_no:
                skipped += 1
                continue
            material_code = str(row[1] or "").strip()
            material_name = str(row[2] or "").strip()
            try:
                plan_qty = int(float(row[3] or 0))
            except (TypeError, ValueError):
                plan_qty = 0

            def value_at(index):
                return str(row[index]).strip() if len(row) > index and row[index] is not None else ""

            raw_status = value_at(7)
            status = status_map.get(raw_status, raw_status)
            if status not in ("待生产", "生产中", "已完工", "暂停"):
                status = "待生产"

            if material_code and material_name:
                conn.execute(
                    """INSERT INTO materials(material_code,name,spec,unit) VALUES(?,?,?,?)
                       ON CONFLICT(material_code) DO UPDATE SET name=excluded.name""",
                    (material_code, material_name, "", "件"),
                )

            existing = conn.execute("SELECT id FROM work_orders WHERE k3_order_no=?", (bill_no,)).fetchone()
            if existing:
                conn.execute(
                    """UPDATE work_orders SET material_code=?,plan_qty=?,plan_start=?,plan_end=?,
                       workshop=?,status=?,customer=?,sales_order_no=? WHERE id=?""",
                    (
                        material_code,
                        plan_qty,
                        value_at(4),
                        value_at(5),
                        value_at(6),
                        status,
                        value_at(8),
                        value_at(9),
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
                        bill_no,
                        bill_no,
                        value_at(9),
                        material_code,
                        plan_qty,
                        "件",
                        value_at(4),
                        value_at(5),
                        value_at(6),
                        "",
                        "中",
                        status,
                        value_at(8),
                        "ERP 导入",
                        datetime.now().isoformat(timespec="seconds"),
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
    payload = {
        "FormId": config.get("std_form_id") or "BD_MATERIAL",
        "FieldKeys": config.get("std_field_keys") or DEFAULT_CONFIG["std_field_keys"],
        "FilterString": config.get("std_filter_string") or "",
        "OrderString": "FNumber ASC",
        "TopRowCount": int(config.get("top_row_count") or 100),
        "StartRow": 0,
        "Limit": int(config.get("top_row_count") or 100),
    }
    try:
        response = session.post(
            query_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json;charset=UTF-8"},
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        raise RuntimeError(f"ERP 标准工时查询失败：{exc}")

    rows = data if isinstance(data, list) else (data.get("Result") or data.get("Data") or [])
    if not isinstance(rows, list):
        raise RuntimeError(f"ERP 标准工时返回格式无法识别：{str(data)[:200]}")

    def idx(key):
        return int(config.get(key) or 0)

    code_i, name_i, spec_i = idx("std_code_index"), idx("std_name_index"), idx("std_spec_index")
    unit_i, hours_i = idx("std_unit_index"), idx("std_hours_index")

    def value_at(row, index):
        return str(row[index]).strip() if len(row) > index and row[index] is not None else ""

    imported = 0
    skipped = 0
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

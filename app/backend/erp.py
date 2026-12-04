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
    "FPlanStartDate,FPlanFinishDate,FWorkShopID.FName,FStatus,FCustomerID.FName"
)

DEFAULT_CONFIG = {
    "base_url": "http://121.36.213.44",
    "acct_id": "格立光电",
    "username": "qaai01",
    "password": "",
    "lcid": 2052,
    "form_id": "PRD_MO",
    "field_keys": DEFAULT_FIELD_KEYS,
    "top_row_count": 100,
    "status_map": {
        "1": "待生产",
        "2": "生产中",
        "3": "已完工",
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
    if base.endswith("/k3cloud"):
        return f"{base}/{service}"
    return f"{base}/k3cloud/{service}"


def _session_and_login(config: dict):
    if not config.get("password"):
        raise RuntimeError("请先在 ERP 接入页填写密码")
    session = requests.Session()
    auth_url = api_url(config["base_url"], "Kingdee.BOS.WebApi.ServicesStub.AuthService.ValidateUser.cn")
    payload = [config["acct_id"], config["username"], config["password"], int(config.get("lcid") or 2052)]
    try:
        response = session.post(
            auth_url,
            data=json.dumps(payload, ensure_ascii=False),
            headers={"Content-Type": "application/json;charset=UTF-8"},
            timeout=20,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        raise RuntimeError(f"连接 ERP 失败：{exc}")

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
        "Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery.cn",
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
            data=json.dumps(payload, ensure_ascii=False),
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
                       workshop=?,status=?,customer=? WHERE id=?""",
                    (
                        material_code,
                        plan_qty,
                        value_at(4),
                        value_at(5),
                        value_at(6),
                        status,
                        value_at(8),
                        existing["id"],
                    ),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO work_orders(
                        order_no,k3_order_no,material_code,plan_qty,unit,plan_start,plan_end,
                        workshop,route,priority,status,customer,remark,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        bill_no,
                        bill_no,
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

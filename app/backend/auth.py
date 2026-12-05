import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from .database import get_connection

ROLES = ("admin", "leader", "worker", "qc", "finance")
ROLE_LABELS = {
    "admin": "管理员",
    "leader": "班组长",
    "worker": "操作工",
    "qc": "品质",
    "finance": "财务",
}

DEFAULT_USERS = (
    ("admin", "系统管理员", "admin", "Admin@123"),
    ("leader", "班组长", "leader", "Leader@123"),
    ("worker", "操作工", "worker", "Worker@123"),
    ("qc", "品质员", "qc", "Qc@123"),
    ("finance", "财务员", "finance", "Finance@123"),
)

SESSION_COOKIE = "mes_session"
SESSION_HOURS = 12


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120000
    ).hex()


def init_auth() -> None:
    """创建默认本地账号；只在用户表为空时写入。"""
    with get_connection() as conn:
        if conn.execute("SELECT COUNT(*) FROM sys_users").fetchone()[0] > 0:
            return
        now = datetime.now().isoformat(timespec="seconds")
        for username, display_name, role, password in DEFAULT_USERS:
            salt = secrets.token_hex(16)
            conn.execute(
                """INSERT INTO sys_users(
                    username,display_name,role,salt,password_hash,active,created_at
                ) VALUES(?,?,?,?,?,1,?)""",
                (username, display_name, role, salt, _hash_password(password, salt), now),
            )


def authenticate(username: str, password: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM sys_users WHERE username=? AND active=1", (username,)
        ).fetchone()
    if not row:
        return None
    if not hmac.compare_digest(_hash_password(password, row["salt"]), row["password_hash"]):
        return None
    return {
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "role_label": ROLE_LABELS.get(row["role"], row["role"]),
    }


def create_session(username: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now()
    expires_at = (now + timedelta(hours=SESSION_HOURS)).isoformat(timespec="seconds")
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO sys_sessions(token,username,expires_at,created_at) VALUES(?,?,?,?)",
            (token, username, expires_at, now.isoformat(timespec="seconds")),
        )
    return token


def current_user(token: str | None) -> dict | None:
    if not token:
        return None
    with get_connection() as conn:
        row = conn.execute(
            """SELECT u.username,u.display_name,u.role,u.active,s.expires_at
               FROM sys_sessions s JOIN sys_users u ON u.username=s.username
               WHERE s.token=?""",
            (token,),
        ).fetchone()
    if not row or not row["active"]:
        return None
    if row["expires_at"] and row["expires_at"] < datetime.now().isoformat(timespec="seconds"):
        return None
    return {
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "role_label": ROLE_LABELS.get(row["role"], row["role"]),
    }


def delete_session(token: str | None) -> None:
    if not token:
        return
    with get_connection() as conn:
        conn.execute("DELETE FROM sys_sessions WHERE token=?", (token,))


def change_password(username: str, old_password: str, new_password: str) -> None:
    if len(new_password) < 8:
        raise ValueError("新密码至少 8 位")
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM sys_users WHERE username=?", (username,)).fetchone()
        if not row or not hmac.compare_digest(
            _hash_password(old_password, row["salt"]), row["password_hash"]
        ):
            raise ValueError("原密码不正确")
        salt = secrets.token_hex(16)
        conn.execute(
            "UPDATE sys_users SET salt=?, password_hash=? WHERE username=?",
            (salt, _hash_password(new_password, salt), username),
        )


def list_users() -> list:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT username,display_name,role,active,created_at
               FROM sys_users ORDER BY username"""
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["role_label"] = ROLE_LABELS.get(item["role"], item["role"])
        result.append(item)
    return result


def set_user_active(username: str, active: bool) -> None:
    with get_connection() as conn:
        conn.execute("UPDATE sys_users SET active=? WHERE username=?", (1 if active else 0, username))


def can(role: str, path: str, method: str) -> bool:
    if role == "admin":
        return True
    if path.startswith("/api/users") or path.startswith("/api/backup"):
        return False
    if path.startswith("/api/auth/change-password"):
        return True
    if method == "GET":
        return True
    if path.startswith("/api/erp/"):
        return False
    if path.startswith("/api/reports"):
        return role in ("leader", "worker")
    if path.startswith("/api/import") or path.startswith("/api/std-hours"):
        return False
    if path.startswith("/api/cost/export"):
        return role in ("leader", "finance")
    if path.startswith("/api/cost/"):
        return role == "leader"
    if path.startswith("/api/attendance/"):
        return role == "leader"
    if path.startswith("/api/material/"):
        return role in ("leader", "worker")
    if path.startswith("/api/inventory/"):
        return role == "leader"
    if path.startswith("/api/quality/"):
        return role in ("leader", "qc")
    return False

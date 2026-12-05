import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "mes.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS materials (
                material_code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                spec TEXT,
                unit TEXT
            );

            CREATE TABLE IF NOT EXISTS material_std_hours (
                product_code TEXT PRIMARY KEY,
                product_name TEXT,
                spec_model TEXT,
                std_hours REAL DEFAULT 0,
                unit TEXT,
                source TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS employees (
                emp_no TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                team TEXT,
                wecom_userid TEXT
            );

            CREATE TABLE IF NOT EXISTS sys_users (
                username TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                role TEXT NOT NULL,
                salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sys_sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(username) REFERENCES sys_users(username) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS work_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no TEXT NOT NULL UNIQUE,
                k3_order_no TEXT UNIQUE,
                sales_order_no TEXT,
                material_code TEXT,
                plan_qty INTEGER NOT NULL DEFAULT 0,
                unit TEXT,
                plan_start TEXT,
                plan_end TEXT,
                workshop TEXT,
                route TEXT,
                priority TEXT DEFAULT '中',
                status TEXT DEFAULT '待生产',
                customer TEXT,
                remark TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS operations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_order_id INTEGER NOT NULL,
                op_no INTEGER NOT NULL,
                op_code TEXT,
                op_name TEXT NOT NULL,
                std_minutes INTEGER DEFAULT 0,
                piece_price REAL DEFAULT 0,
                requirement TEXT,
                remark TEXT,
                UNIQUE(work_order_id, op_no),
                FOREIGN KEY(work_order_id) REFERENCES work_orders(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS work_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_order_id INTEGER NOT NULL,
                operation_id INTEGER NOT NULL,
                emp_no TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                ok_qty INTEGER NOT NULL,
                defect_qty INTEGER NOT NULL DEFAULT 0,
                reported_at TEXT NOT NULL,
                status TEXT DEFAULT '正常',
                FOREIGN KEY(work_order_id) REFERENCES work_orders(id),
                FOREIGN KEY(operation_id) REFERENCES operations(id),
                FOREIGN KEY(emp_no) REFERENCES employees(emp_no)
            );

            CREATE TABLE IF NOT EXISTS quality_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inspection_no TEXT UNIQUE,
                report_id INTEGER NOT NULL,
                work_order_id INTEGER,
                operation_id INTEGER,
                batch_no TEXT DEFAULT 'DEFAULT',
                inspect_type TEXT DEFAULT '首检',
                defect_type TEXT,
                defect_qty INTEGER DEFAULT 0,
                result TEXT,
                inspect_result TEXT,
                handling TEXT,
                inspector TEXT,
                remark TEXT,
                created_at TEXT,
                FOREIGN KEY(report_id) REFERENCES work_reports(id),
                FOREIGN KEY(work_order_id) REFERENCES work_orders(id),
                FOREIGN KEY(operation_id) REFERENCES operations(id)
            );

            CREATE TABLE IF NOT EXISTS production_cost_daily (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_date TEXT NOT NULL,
                workshop TEXT,
                product_line TEXT NOT NULL,
                output_qty REAL DEFAULT 0,
                attendance REAL DEFAULT 0,
                hours_per_person REAL DEFAULT 0,
                total_hours REAL DEFAULT 0,
                labor_cost_per_unit REAL DEFAULT 0,
                upph REAL DEFAULT 0,
                output_value REAL DEFAULT 0,
                labor_cost_per_10k REAL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(work_date, product_line)
            );

            CREATE TABLE IF NOT EXISTS line_balance_daily (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_date TEXT NOT NULL,
                line_name TEXT NOT NULL,
                output_qty REAL DEFAULT 0,
                labor_hours REAL DEFAULT 0,
                balance_rate REAL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(work_date, line_name)
            );

            CREATE TABLE IF NOT EXISTS material_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_order_id INTEGER NOT NULL,
                operation_id INTEGER NOT NULL,
                tx_type TEXT NOT NULL,
                quantity REAL NOT NULL,
                reason TEXT,
                operator TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(work_order_id) REFERENCES work_orders(id),
                FOREIGN KEY(operation_id) REFERENCES operations(id)
            );

            CREATE TABLE IF NOT EXISTS inventory_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                material_code TEXT NOT NULL,
                batch_no TEXT NOT NULL,
                location TEXT DEFAULT '原料仓',
                quantity REAL NOT NULL DEFAULT 0,
                unit TEXT,
                supplier TEXT,
                received_at TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(material_code, batch_no, location)
            );

            CREATE TABLE IF NOT EXISTS suppliers (
                supplier_code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                short_name TEXT
            );

            CREATE TABLE IF NOT EXISTS erp_production_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_no TEXT NOT NULL,
                work_date TEXT,
                mo_bill_no TEXT,
                material_code TEXT,
                finish_qty REAL DEFAULT 0,
                qua_qty REAL DEFAULT 0,
                fail_qty REAL DEFAULT 0,
                scrap_qty REAL DEFAULT 0,
                rework_qty REAL DEFAULT 0,
                shift_group TEXT,
                batch_no TEXT,
                labor_hours REAL DEFAULT 0,
                source TEXT DEFAULT 'ERP-PRD_MORPT',
                created_at TEXT NOT NULL,
                UNIQUE(bill_no, mo_bill_no, material_code, batch_no)
            );

            CREATE TABLE IF NOT EXISTS erp_production_instock (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_no TEXT NOT NULL,
                work_date TEXT,
                stock_org TEXT,
                stocker TEXT,
                material_code TEXT,
                material_name TEXT,
                in_stock_type TEXT,
                real_qty REAL DEFAULT 0,
                stock_name TEXT,
                batch_no TEXT,
                mo_bill_no TEXT,
                sales_order_no TEXT,
                produce_date TEXT,
                source TEXT DEFAULT 'ERP-PRD_INSTOCK',
                created_at TEXT NOT NULL,
                UNIQUE(bill_no, material_code, batch_no, mo_bill_no)
            );

            CREATE TABLE IF NOT EXISTS erp_purchase_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_no TEXT NOT NULL,
                work_date TEXT,
                supplier TEXT,
                department TEXT,
                document_status TEXT,
                close_status TEXT,
                material_code TEXT,
                material_name TEXT,
                order_qty REAL DEFAULT 0,
                receive_qty REAL DEFAULT 0,
                stock_in_qty REAL DEFAULT 0,
                remain_receive_qty REAL DEFAULT 0,
                remain_stockin_qty REAL DEFAULT 0,
                tax_price REAL DEFAULT 0,
                amount REAL DEFAULT 0,
                delivery_date TEXT,
                sales_order_no TEXT,
                source TEXT DEFAULT 'ERP-PUR_PurchaseOrder',
                created_at TEXT NOT NULL,
                UNIQUE(bill_no, material_code, sales_order_no)
            );

            CREATE TABLE IF NOT EXISTS erp_sales_outstock (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_no TEXT NOT NULL,
                work_date TEXT,
                customer TEXT,
                sale_org TEXT,
                stock_org TEXT,
                delivery_dept TEXT,
                sale_dept TEXT,
                material_code TEXT,
                material_name TEXT,
                must_qty REAL DEFAULT 0,
                real_qty REAL DEFAULT 0,
                stock_name TEXT,
                tax_price REAL DEFAULT 0,
                amount REAL DEFAULT 0,
                sales_order_no TEXT,
                ar_status TEXT,
                sign_qty REAL DEFAULT 0,
                source TEXT DEFAULT 'ERP-SAL_OUTSTOCK',
                created_at TEXT NOT NULL,
                UNIQUE(bill_no, material_code, sales_order_no)
            );

            CREATE TABLE IF NOT EXISTS erp_inspections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_no TEXT NOT NULL,
                work_date TEXT,
                material_code TEXT,
                inspect_qty REAL DEFAULT 0,
                qualified_qty REAL DEFAULT 0,
                unqualified_qty REAL DEFAULT 0,
                inspect_result TEXT,
                batch_no TEXT,
                supplier TEXT,
                department TEXT,
                inspector TEXT,
                source TEXT DEFAULT 'ERP-QM_InspectBill',
                created_at TEXT NOT NULL,
                UNIQUE(bill_no, material_code, batch_no)
            );

            CREATE TABLE IF NOT EXISTS erp_material_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_no TEXT NOT NULL,
                mo_bill_no TEXT,
                material_code TEXT,
                component_code TEXT,
                need_qty REAL DEFAULT 0,
                picked_qty REAL DEFAULT 0,
                replenish_qty REAL DEFAULT 0,
                return_qty REAL DEFAULT 0,
                scrap_qty REAL DEFAULT 0,
                wip_qty REAL DEFAULT 0,
                batch_no TEXT,
                source TEXT DEFAULT 'ERP-PRD_PPBOM',
                created_at TEXT NOT NULL,
                UNIQUE(bill_no, mo_bill_no, component_code, batch_no)
            );

            CREATE TABLE IF NOT EXISTS erp_routes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                route_no TEXT NOT NULL,
                route_name TEXT,
                material_code TEXT,
                op_no TEXT,
                op_name TEXT,
                std_minutes REAL DEFAULT 0,
                source TEXT DEFAULT 'ERP-ENG_ROUTE',
                created_at TEXT NOT NULL,
                UNIQUE(route_no, material_code, op_no)
            );

            CREATE TABLE IF NOT EXISTS erp_sync_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sync_type TEXT NOT NULL,
                rows INTEGER DEFAULT 0,
                imported INTEGER DEFAULT 0,
                updated INTEGER DEFAULT 0,
                skipped INTEGER DEFAULT 0,
                message TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inventory_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                material_code TEXT NOT NULL,
                batch_no TEXT NOT NULL DEFAULT 'DEFAULT',
                tx_type TEXT NOT NULL,
                quantity REAL NOT NULL,
                work_order_id INTEGER,
                operation_id INTEGER,
                location TEXT,
                operator TEXT,
                source TEXT,
                source_id INTEGER,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inventory_counts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                count_no TEXT NOT NULL UNIQUE,
                work_date TEXT,
                location TEXT,
                operator TEXT,
                status TEXT NOT NULL DEFAULT '已确认',
                remark TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inventory_count_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                count_id INTEGER NOT NULL,
                material_code TEXT NOT NULL,
                batch_no TEXT NOT NULL DEFAULT 'DEFAULT',
                location TEXT,
                book_qty REAL NOT NULL DEFAULT 0,
                actual_qty REAL NOT NULL DEFAULT 0,
                diff_qty REAL NOT NULL DEFAULT 0,
                remark TEXT,
                UNIQUE(count_id, material_code, batch_no, location),
                FOREIGN KEY(count_id) REFERENCES inventory_counts(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS inventory_transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transfer_no TEXT NOT NULL UNIQUE,
                work_date TEXT,
                material_code TEXT NOT NULL,
                batch_no TEXT NOT NULL DEFAULT 'DEFAULT',
                from_location TEXT NOT NULL,
                to_location TEXT NOT NULL,
                quantity REAL NOT NULL DEFAULT 0,
                operator TEXT,
                remark TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS product_cost_daily (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_date TEXT NOT NULL,
                line_name TEXT NOT NULL,
                team_leader TEXT,
                product_code TEXT,
                product_model TEXT,
                order_no TEXT,
                section TEXT,
                order_qty REAL DEFAULT 0,
                output_qty REAL DEFAULT 0,
                std_seconds REAL DEFAULT 0,
                std_capacity REAL DEFAULT 0,
                headcount REAL DEFAULT 0,
                work_hours REAL DEFAULT 0,
                labor_hours REAL DEFAULT 0,
                repair_hours REAL DEFAULT 0,
                std_cost REAL DEFAULT 0,
                actual_unit_cost REAL DEFAULT 0,
                unit_cost_diff REAL DEFAULT 0,
                total_cost REAL DEFAULT 0,
                total_cost_diff REAL DEFAULT 0,
                upph REAL DEFAULT 0,
                efficiency REAL DEFAULT 0,
                source_sheet TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(work_date, line_name, product_code, order_no, section, source_sheet)
            );
            """
        )


def seed_demo():
    """首次启动时写入演示数据，避免空系统无法体验。"""
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM work_orders").fetchone()[0]
        if count > 0:
            return

        now = datetime.now()
        materials = [
            ("M1001", "铝合金外壳", "AL-6061", "件"),
            ("M1002", "精密支架", "SUS304", "件"),
            ("M1003", "控制面板", "PC/ABS", "件"),
        ]
        conn.executemany(
            "INSERT OR IGNORE INTO materials(material_code,name,spec,unit) VALUES(?,?,?,?)",
            materials,
        )

        employees = [
            ("E001", "张师傅", "机加工", "zhang"),
            ("E002", "李师傅", "装配", "li"),
            ("E003", "王师傅", "质检", "wang"),
        ]
        conn.executemany(
            "INSERT OR IGNORE INTO employees(emp_no,name,team,wecom_userid) VALUES(?,?,?,?)",
            employees,
        )

        orders = [
            ("MO202612040001", "K3-20261204-001", "M1001", 500, "件", "2026-12-04", "2026-12-06", "一车间", "外壳工艺路线", "高", "生产中", "客户A"),
            ("MO202612040002", "K3-20261204-002", "M1002", 300, "件", "2026-12-04", "2026-12-07", "二车间", "支架工艺路线", "中", "待生产", "客户B"),
            ("MO202612040003", "K3-20261204-003", "M1003", 200, "件", "2026-12-05", "2026-12-08", "三车间", "面板工艺路线", "低", "待生产", "客户C"),
        ]
        for order in orders:
            conn.execute(
                """INSERT OR IGNORE INTO work_orders(
                    order_no,k3_order_no,material_code,plan_qty,unit,plan_start,plan_end,
                    workshop,route,priority,status,customer,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                order + (now.isoformat(timespec="seconds"),),
            )

        operations = [
            ("MO202612040001", 1, "OP10", "裁切", 8, 1.20, "按图纸尺寸裁切"),
            ("MO202612040001", 2, "OP20", "钻孔", 12, 1.80, "孔径公差 ±0.1"),
            ("MO202612040001", 3, "OP30", "检验", 6, 0.80, "全检外观"),
            ("MO202612040002", 1, "OP10", "下料", 10, 1.50, "按单下料"),
            ("MO202612040002", 2, "OP20", "折弯", 15, 2.00, "角度 90°"),
            ("MO202612040003", 1, "OP10", "注塑", 20, 2.50, "外观无瑕疵"),
            ("MO202612040003", 2, "OP20", "丝印", 8, 1.00, "LOGO 清晰"),
        ]
        for order_no, op_no, op_code, op_name, minutes, price, req in operations:
            row = conn.execute("SELECT id FROM work_orders WHERE order_no=?", (order_no,)).fetchone()
            if row:
                conn.execute(
                    """INSERT OR IGNORE INTO operations(
                        work_order_id,op_no,op_code,op_name,std_minutes,piece_price,requirement
                    ) VALUES(?,?,?,?,?,?,?)""",
                    (row["id"], op_no, op_code, op_name, minutes, price, req),
                )

        reports = [
            ("MO202612040001", 1, "E001", 120, 118, 2),
            ("MO202612040001", 2, "E001", 80, 79, 1),
            ("MO202612040001", 3, "E003", 60, 60, 0),
            ("MO202612040002", 1, "E002", 50, 48, 2),
        ]
        for i, (order_no, op_no, emp_no, qty, ok, defect) in enumerate(reports):
            order = conn.execute("SELECT id FROM work_orders WHERE order_no=?", (order_no,)).fetchone()
            op = conn.execute(
                "SELECT id FROM operations WHERE work_order_id=? AND op_no=?",
                (order["id"], op_no),
            ).fetchone()
            if order and op:
                reported_at = (now - timedelta(hours=6 - i)).isoformat(timespec="seconds")
                conn.execute(
                    """INSERT INTO work_reports(
                        work_order_id,operation_id,emp_no,quantity,ok_qty,defect_qty,reported_at,status
                    ) VALUES(?,?,?,?,?,?,?,?)""",
                    (order["id"], op["id"], emp_no, qty, ok, defect, reported_at, "正常"),
                )


def ensure_columns():
    with get_connection() as conn:
        for table in ("production_cost_daily", "line_balance_daily"):
            columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
            if "reporter" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN reporter TEXT")
        work_order_columns = [row["name"] for row in conn.execute("PRAGMA table_info(work_orders)").fetchall()]
        if "sales_order_no" not in work_order_columns:
            conn.execute("ALTER TABLE work_orders ADD COLUMN sales_order_no TEXT")

        report_columns = [row["name"] for row in conn.execute("PRAGMA table_info(work_reports)").fetchall()]
        if "batch_no" not in report_columns:
            conn.execute("ALTER TABLE work_reports ADD COLUMN batch_no TEXT DEFAULT 'DEFAULT'")
        if "source" not in report_columns:
            conn.execute("ALTER TABLE work_reports ADD COLUMN source TEXT DEFAULT 'web'")

        batch_columns = [row["name"] for row in conn.execute("PRAGMA table_info(inventory_batches)").fetchall()]
        if "source" not in batch_columns:
            conn.execute("ALTER TABLE inventory_batches ADD COLUMN source TEXT DEFAULT '手工'")

        tx_columns = [row["name"] for row in conn.execute("PRAGMA table_info(material_transactions)").fetchall()]
        if "batch_no" not in tx_columns:
            conn.execute("ALTER TABLE material_transactions ADD COLUMN batch_no TEXT DEFAULT 'DEFAULT'")

        quality_columns = [row["name"] for row in conn.execute("PRAGMA table_info(quality_records)").fetchall()]
        for column, definition in (
            ("inspection_no", "TEXT"),
            ("work_order_id", "INTEGER"),
            ("operation_id", "INTEGER"),
            ("batch_no", "TEXT DEFAULT 'DEFAULT'"),
            ("inspect_type", "TEXT DEFAULT '首检'"),
            ("inspect_result", "TEXT"),
            ("handling", "TEXT"),
            ("remark", "TEXT"),
            ("created_at", "TEXT"),
        ):
            if column not in quality_columns:
                conn.execute(f"ALTER TABLE quality_records ADD COLUMN {column} {definition}")


def seed_material_demo():
    with get_connection() as conn:
        if conn.execute("SELECT COUNT(*) FROM material_transactions").fetchone()[0] > 0:
            return
        row = conn.execute(
            """SELECT wo.id AS order_id, o.id AS op_id
               FROM work_orders wo JOIN operations o ON o.work_order_id=wo.id
               WHERE wo.order_no='MO-DEMO-001' AND o.op_no=1"""
        ).fetchone()
        if not row:
            return
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            "INSERT INTO material_transactions(work_order_id,operation_id,tx_type,quantity,reason,operator,created_at) VALUES(?,?,?,?,?,?,?)",
            (row["order_id"], row["op_id"], "领料", 22, "演示数据", "系统", now),
        )
        conn.execute(
            "INSERT INTO material_transactions(work_order_id,operation_id,tx_type,quantity,reason,operator,created_at) VALUES(?,?,?,?,?,?,?)",
            (row["order_id"], row["op_id"], "退料", 2, "演示数据", "系统", now),
        )


def seed_inventory_batches():
    """为已有物料建立默认批次占位，不虚构库存数量。"""
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO inventory_batches(
                material_code,batch_no,location,quantity,unit,supplier,received_at,created_at
            )
            SELECT material_code,'DEFAULT','原料仓',0,unit,'','',? FROM materials""",
            (now,),
        )


init_db()
ensure_columns()
seed_demo()
seed_material_demo()
seed_inventory_batches()

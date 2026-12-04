import csv
import io
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import load_workbook

from .cost import excel_date, is_real_date, num


def _find_column(headers, candidates):
    normalized = {str(h).strip(): idx for idx, h in enumerate(headers) if h is not None}
    for name in candidates:
        if name in normalized:
            return normalized[name]
    for header, idx in normalized.items():
        for name in candidates:
            if name in header:
                return idx
    return None


def _parse_hours(value):
    hours = num(value)
    if hours > 0:
        return hours
    return 0


def _time_to_hours(start, end):
    def parse(v):
        if v is None:
            return None
        if isinstance(v, datetime):
            return v.hour + v.minute / 60
        if isinstance(v, timedelta):
            return v.total_seconds() / 3600
        text = str(v).strip()
        match = re.match(r"(\d{1,2}):(\d{2})", text)
        if match:
            return int(match.group(1)) + int(match.group(2)) / 60
        return None

    s, e = parse(start), parse(end)
    if s is None or e is None:
        return 0
    diff = e - s
    if diff < 0:
        diff += 24
    return diff


def parse_attendance(content: bytes, filename: str) -> list:
    rows = []
    if filename.lower().endswith(".csv"):
        text = content.decode("utf-8-sig", errors="ignore")
        reader = csv.reader(io.StringIO(text))
        rows = [list(r) for r in reader]
    else:
        wb = load_workbook(io.BytesIO(content), data_only=True)
        ws = wb[wb.sheetnames[0]]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]

    if not rows:
        return []

    headers = rows[0]
    date_idx = _find_column(headers, ["日期", "考勤日期", "打卡日期"])
    emp_idx = _find_column(headers, ["工号", "员工工号", "人员编号", "人员工号"])
    hours_idx = _find_column(headers, ["工时", "出勤工时", "工作时间", "实际工时", "出勤时数"])
    start_idx = _find_column(headers, ["上班时间", "签到时间", "上班打卡"])
    end_idx = _find_column(headers, ["下班时间", "签退时间", "下班打卡"])

    if date_idx is None or emp_idx is None:
        raise ValueError("考勤表需要包含「日期」和「工号」列")

    grouped = {}
    for row in rows[1:]:
        if date_idx >= len(row) or emp_idx >= len(row):
            continue
        work_date = excel_date(row[date_idx])
        emp_no = str(row[emp_idx] or "").strip()
        if not is_real_date(work_date) or not emp_no:
            continue
        hours = _parse_hours(row[hours_idx]) if hours_idx is not None and hours_idx < len(row) else 0
        if hours <= 0 and start_idx is not None and end_idx is not None:
            start = row[start_idx] if start_idx < len(row) else None
            end = row[end_idx] if end_idx < len(row) else None
            hours = _time_to_hours(start, end)
        if hours <= 0:
            continue
        bucket = grouped.setdefault(work_date, {"emps": set(), "hours": []})
        bucket["emps"].add(emp_no)
        bucket["hours"].append(hours)

    result = []
    for work_date in sorted(grouped.keys()):
        bucket = grouped[work_date]
        result.append(
            {
                "work_date": work_date,
                "attendance": len(bucket["emps"]),
                "avg_hours": round(sum(bucket["hours"]) / len(bucket["hours"]), 2),
                "employee_count": len(bucket["emps"]),
            }
        )
    return result

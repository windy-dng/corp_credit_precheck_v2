from __future__ import annotations

import re
from datetime import date


def parse_license_end(term: str) -> date | None:
    """'2016-03-09 至 2046-03-08' → date；'至 长期' → None（无到期日）。"""
    if "长期" in term or "无固定期限" in term:
        return None
    ds = re.findall(r"\d{4}-\d{2}-\d{2}", term)
    return date.fromisoformat(ds[-1]) if len(ds) >= 2 else None


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    import calendar

    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))

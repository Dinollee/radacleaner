#!/usr/bin/env python3
"""sync_schedule_legacy.py — Синхронізація графіку пленарних засідань ВРУ.

Джерело: meeting.rada.gov.ua/work/main/daypYYYYMM — календарний план сесій
(старий w1.c1.rada.gov.ua/pls/radan_gs09/ns_el_h видалено з DNS у листопаді 2026).
Дні з подією «Пленарні засідання» → rada_schedule (event_type='plenary').

Usage:
    python sync_schedule_legacy.py                 — поточний + наступний місяць
    python sync_schedule_legacy.py --since 202608  — бекфіл з вказаного місяця
"""
import os
import re
import sys
from datetime import date

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.d1_client import d1_exec_sql
from src.config import log

CALENDAR_URL = "https://meeting.rada.gov.ua/work/main/dayp{ym}"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36",
    "Referer": "https://meeting.rada.gov.ua/work/main/index",
}


def fetch_calendar(ym: str):
    """Fetch month calendar page (ym = YYYYMM)."""
    try:
        r = requests.get(CALENDAR_URL.format(ym=ym), headers=HEADERS, timeout=30)
        r.raise_for_status()
        return r.text
    except Exception as e:
        log.error("Failed to fetch calendar %s: %s", ym, e)
        return None


def extract_plenary_dates(html):
    """Extract plenary session dates from calendar HTML grid."""
    dates = set()
    for block in re.split(r'(?=<div class="day)', html):
        dm = re.search(r'data-cal="(\d{4})(\d{2})(\d{2})"', block)
        if dm and re.search(r'<div class="event[^"]*">\s*Пленарні засідання', block):
            dates.add(f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}")
    return sorted(dates)


def month_range(start_ym: str | None = None):
    """YYYYMM від start_ym (або поточного місяця) до наступного після поточного."""
    today = date.today()
    y, m = today.year, today.month
    if start_ym:
        y, m = int(start_ym[:4]), int(start_ym[4:6])
    end = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    months = []
    while (y, m) <= end:
        months.append(f"{y}{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return months


def sync_plenary_from_legacy(start_ym: str | None = None):
    """Синхронізація пленарних засідань з календаря meeting.rada.gov.ua."""
    log.info("Syncing plenary sessions from meeting.rada.gov.ua calendar...")

    synced = 0
    for ym in month_range(start_ym):
        html = fetch_calendar(ym)
        if not html:
            continue
        dates = extract_plenary_dates(html)
        log.info("%s: %d plenary session dates", ym, len(dates))
        for date_str in dates:
            if d1_exec_sql("""
                INSERT INTO rada_schedule (date, event_type, title, description, session)
                VALUES (%s, 'plenary', 'Пленарне засідання', %s, %s)
                ON CONFLICT (date, event_type) DO NOTHING
            """, [
                date_str,
                "Дані з календаря ВРУ",
                "П'ятнадцята сесія IX скликання",
            ]):
                synced += 1

    log.info("Plenary sessions: %d synced", synced)
    return synced


def main():
    log.info("=== Plenary schedule sync ===")
    start_ym = None
    args = sys.argv[1:]
    if "--since" in args:
        i = args.index("--since")
        start_ym = args[i + 1] if i + 1 < len(args) else None
    p = sync_plenary_from_legacy(start_ym)
    log.info("Done: %d plenary sessions", p)


if __name__ == "__main__":
    main()

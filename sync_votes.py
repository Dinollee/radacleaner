#!/usr/bin/env python3
"""sync_votes.py — Парсер голосувань з RADA → D1 (через Worker API).

Usage:
    python sync_votes.py 0374           — один закон за номером
    python sync_votes.py 34579          — одне голосування за g_id
    python sync_votes.py --all          — всі відомі закони з голосуваннями
    python sync_votes.py --recent 10    — останні 10 голосувань з кожного закону
"""
import html as html_lib
import json
import re
import sys
import time
import urllib.parse
from datetime import datetime

import requests

from src.config import log
from src.d1_client import d1_query, d1_exec


def get_vote_weight(title: str) -> float:
    """Класифікує вагу голосування за заголовком."""
    t = title.lower() if title else ""
    if any(kw in t for kw in ("друге читання", "прийняття", "останнє", "в цілому")):
        return 3.0
    if any(kw in t for kw in ("перше читання", "за основу")):
        return 2.0
    return 1.0


# Кнопка фракцій — idf → назва
FACTION_MAP = {
    "idf1": "СЛУГА НАРОДУ",
    "idf4": "Європейська Солідарність",
    "idf3": "Батьківщина",
    "idf9": "Платформа за життя та мир",
    "idf7": "ДОВІРА",
    "idf8": "Партія \"За майбутнє\"",
    "idf5": "ГОЛОС",
    "idf10": "Відновлення України",
    "idf0": "Позафракційні",
}

STATUS_MAP = {
    "за": "yes", "проти": "no",
    "утримався": "abstain", "утрималися": "abstain",
    "не голосував": "not_present", "не голосували": "not_present",
    "відсутній": "absent", "відсутня": "absent", "відсутні": "absent",
}

STATUS_IDS = {"yes": 1, "no": 2, "abstain": 3, "not_present": 4, "absent": 5}


MEETING_BASE = "https://meeting.rada.gov.ua/work/vote"
MEETING_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36",
    "Referer": "https://itd.rada.gov.ua/billinfo/Bills/Card/",
}

# CSS-класи картки депутата на meeting.rada.gov.ua → код статусу
CARD_STATUS = {"for": "yes", "against": "no", "abstain": "abstain",
               "novote": "not_present", "absent": "absent"}
POINT_STATUS = {"point-for": "yes", "point-against": "no", "point-abstain": "abstain",
                "point-novote": "not_present", "point-absent": "absent"}


def fetch_url(url, timeout=30):
    resp = requests.get(url, headers=MEETING_HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def find_g_ids(bill_number):
    """g_id голосувань закону — iframe «Результати голосування» картки закону."""
    zn = urllib.parse.quote(bill_number, safe="")
    html = fetch_url(f"{MEETING_BASE}/voting/{zn}_skl9.frame")
    ids = []
    for x in re.findall(r"vot-(\d+)_skl9", html):
        if int(x) not in ids:
            ids.append(int(x))
    return ids


def parse_vote_page(g_id):
    html = fetch_url(f"{MEETING_BASE}/vot-{g_id}_skl9")

    results = {}
    for cls, num in re.findall(r'<li class="(point-[a-z]+)">[^<]*<b>(\d+)</b>', html):
        if cls in POINT_STATUS:
            results[POINT_STATUS[cls]] = int(num)

    vote_date = None
    dm = re.search(r"(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})", html)
    if dm:
        vote_date = f"{dm.group(3)}-{dm.group(2)}-{dm.group(1)} {dm.group(4)}:{dm.group(5)}"

    tm = re.search(r"<title>(.*?)</title>", html, re.S)
    title = ""
    if tm:
        title = html_lib.unescape(re.sub(r"\s+", " ", tm.group(1)).split(" / ")[0].strip())[:500]

    mps = []
    for block in re.split(r'(?=<li id="mp\d+")', html)[1:]:
        block = block.split("</li>")[0]
        cm = re.search(r'class="mp-card[^"]*?\b(for|against|abstain|novote|absent)\b', block)
        nm = re.search(r'<span class="short[^"]*">.*?</i>\s*([^<]+)</span>', block, re.S)
        if cm and nm:
            mps.append({"name": nm.group(1).strip(), "faction": "",
                        "status": CARD_STATUS[cm.group(1)]})

    return {
        "g_id": g_id,
        "title": title,
        "vote_date": vote_date,
        "results": results,
        "mps": mps,
    }


def ensure_vote_statuses():
    """Створює vote_statuses якщо їх немає."""
    existing = d1_query("SELECT id FROM vote_statuses")
    if existing:
        return
    for code, label in [("yes", "За"), ("no", "Проти"), ("abstain", "Утримався"),
                         ("not_present", "Не голосував"), ("absent", "Відсутній")]:
        d1_exec("raw_sql", {
            "sql": "INSERT INTO vote_statuses (code, label) VALUES (?, ?) ON CONFLICT (code) DO NOTHING",
            "params": [code, label],
        })


def resolve_bill_id(bill_number):
    rows = d1_query("SELECT id FROM bills WHERE bill_number = ?", [bill_number])
    return rows[0]["id"] if rows else None


def save_vote(vote_data, bill_number=None):
    ensure_vote_statuses()

    bill_id = None
    if bill_number:
        bill_id = resolve_bill_id(bill_number)

    title = vote_data.get("title", "")[:500]
    weight = get_vote_weight(title)

    d1_exec("raw_sql", {
        "sql": """INSERT INTO votes (vote_id, bill_id, title, vote_date, yes_count, no_count, abstain_count, not_present_count, absent_count, weight)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                  ON CONFLICT(vote_id) DO UPDATE SET
                    title=excluded.title, vote_date=excluded.vote_date,
                    yes_count=excluded.yes_count, no_count=excluded.no_count,
                    abstain_count=excluded.abstain_count, not_present_count=excluded.not_present_count,
                    absent_count=excluded.absent_count, weight=excluded.weight""",
        "params": [
            vote_data["g_id"], bill_id, title,
            vote_data.get("vote_date"),
            vote_data.get("results", {}).get("yes", 0),
            vote_data.get("results", {}).get("no", 0),
            vote_data.get("results", {}).get("abstain", 0),
            vote_data.get("results", {}).get("not_present", 0),
            vote_data.get("results", {}).get("absent", 0),
            weight,
        ],
    })

    # Resolve mp_id from name via mps table
    mps_lookup = {}
    mps_rows = d1_query("SELECT id, name, faction FROM mps")
    for m in mps_rows:
        mps_lookup[m["name"]] = {"id": m["id"], "faction": m["faction"] or ""}

    # історичні прізвища (deputy_aliases): «Ар'єв В.І.» → «Ар’єв В.І.»
    aliases = {a["old_name"]: a["new_name"]
               for a in d1_query("SELECT old_name, new_name FROM deputy_aliases")}

    mps = vote_data.get("mps", [])
    valid_mps = []
    for mp in mps:
        if not STATUS_IDS.get(mp["status"]):
            continue
        hit = mps_lookup.get(mp["name"]) or mps_lookup.get(aliases.get(mp["name"], ""))
        valid_mps.append((hit["id"] if hit else None, STATUS_IDS[mp["status"]]))

    # Insert mp_votes using mp_id FK
    for i in range(0, len(valid_mps), 20):
        batch = valid_mps[i:i+20]
        values = []
        params = []
        for mp_id, status_id in batch:
            if not mp_id:
                continue
            values.append("(?, ?, ?, ?)")
            params.extend([vote_data["g_id"], mp_id, status_id, vote_data.get("vote_date")])
        if values:
            try:
                d1_exec("raw_sql", {
                    "sql": f"""INSERT INTO mp_votes (vote_id, mp_id, status_id, vote_date)
                              VALUES {','.join(values)}
                              ON CONFLICT(vote_id, mp_id) DO UPDATE SET
                                status_id=excluded.status_id, vote_date=excluded.vote_date""",
                    "params": params,
                })
            except Exception as e:
                log.warning("mp_votes batch insert failed: %s", str(e)[:100])

    log.info("Saved vote %d: %d MPs (weight=%.1f)", vote_data["g_id"], len(mps), weight)


def process_bill(bill_number, limit=None):
    log.info("=== Processing bill %s ===", bill_number)
    g_ids = find_g_ids(bill_number)
    log.info("Found %d votes", len(g_ids))
    if limit:
        g_ids = g_ids[:limit]
    for g_id in g_ids:
        try:
            data = parse_vote_page(g_id)
            if data:
                save_vote(data, bill_number)
            time.sleep(1)
        except Exception as e:
            log.error("Vote %d failed: %s", g_id, str(e)[:200])


# Відомі закони з голосуваннями (з rada-endpoints.md)
KNOWN_BILLS = ["0371", "0374", "0376"]

if __name__ == "__main__":
    args = sys.argv[1:]

    if not args:
        print(__doc__)
        sys.exit(0)

    if args[0] == "--all":
        for bn in KNOWN_BILLS:
            process_bill(bn)
    elif args[0] == "--recent":
        limit = int(args[1]) if len(args) > 1 else 5
        for bn in KNOWN_BILLS:
            process_bill(bn, limit=limit)
    elif args[0].isdigit() and len(args[0]) <= 5:
        # g_id
        data = parse_vote_page(int(args[0]))
        if data:
            print(f"Vote {args[0]}: {data['results']}, {len(data['mps'])} MPs")
            if "--save" in sys.argv:
                save_vote(data)
    else:
        process_bill(args[0])

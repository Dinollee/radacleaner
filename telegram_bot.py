#!/usr/bin/env python3
"""Telegram bot — інтерактивний інтерфейс для моніторингу законопроектів."""
import logging
import re
import json

import psycopg2
import os
from pathlib import Path
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, Bot, BotCommand
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters,
)

from src.telegram_notifier import chunk_blocks, format_citizen_impact

load_dotenv(Path(__file__).parent / ".env")

log = logging.getLogger("tg_bot")

DB_DSN = f"host={os.getenv('DB_HOST', '192.168.1.244')} dbname={os.getenv('DB_NAME', 'radacleaner')} user={os.getenv('DB_USER', 'postgres')} password={os.getenv('DB_PASSWORD', '164352')}"


def db_query(sql, params=None):
    conn = psycopg2.connect(DB_DSN)
    cur = conn.cursor()
    cur.execute(sql, params or [])
    cols = [d[0] for d in cur.description] if cur.description else []
    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
    cur.close()
    conn.close()
    return rows


def db_exec(sql, params=None):
    conn = psycopg2.connect(DB_DSN)
    cur = conn.cursor()
    cur.execute(sql, params or [])
    conn.commit()
    cur.close()
    conn.close()


# --- Info attacks / fakes formatters (чистые, покрыты тестами) ---

def format_attacks(alerts):
    """attack_alerts rows -> український текст. Пусто -> спокійний стейт."""
    if not alerts:
        return "✅ <b>Синхронних хвиль не зафіксовано.</b>\n\nЦе добре — координованих кампаній зараз не видно."
    lines = ["🚨 <b>Зафіксовані синхронні хвилі:</b>\n"]
    for a in alerts:
        d = a.get("detected_at")
        when = d.strftime("%d.%m %H:%M") if d else ""
        lines.append(
            f"🚨 <b>{(a.get('label') or 'нарратив')[:80]}</b>\n"
            f"   {a.get('posts_count', 0)} постів × {a.get('channels_count', 0)} каналів · {when}")
        if a.get("debunk_url"):
            lines.append(f"   🔎 <a href='{a['debunk_url']}'>спростування ↗</a>")
    lines.append("\n<i>Ознаки скоординованої хвилі; вердикт — за фактчекерами.</i>")
    return "\n".join(lines)


def format_fakes(digest):
    """info_digest dict -> ТОП перевірок фактчекерів. None/пусто -> заглушка."""
    fakes = (digest or {}).get("fakes") or []
    if not fakes:
        return "🧪 <b>ТОП перевірок фактчекерів</b>\n\nЗа останню добу розборів немає — зазирни пізніше."
    lines = ["🧪 <b>ТОП перевірок фактчекерів (24г):</b>\n"]
    for i, f in enumerate(fakes[:10], 1):
        src = f.get("source") or ""
        line = f"{i}. {(f.get('one_line') or f.get('title') or '')[:180]}"
        if src:
            line = f"{i}. [{src}] {(f.get('one_line') or f.get('title') or '')[:170]}"
        if f.get("url"):
            line += f"\n   <a href='{f['url']}'>повний розбір ↗</a>"
        lines.append(line)
    return "\n".join(lines)


def build_attacks_text():
    rows = db_query(
        "SELECT label, channels_count, posts_count, debunk_url, detected_at "
        "FROM attack_alerts ORDER BY detected_at DESC LIMIT 5")
    return format_attacks(rows)


def build_fakes_text():
    rows = db_query("SELECT value FROM stats_cache WHERE key = 'info_digest' LIMIT 1")
    try:
        digest = json.loads(rows[0]["value"]) if rows else None
    except Exception:
        digest = None
    return format_fakes(digest)


def ensure_subscriber(chat_id):
    """Реєструє користувача бота з дефолтними підписками (тільки «Закони, що змінюють життя»)."""
    db_exec(
        "INSERT INTO bot_subscribers (chat_id, subscribed_at) VALUES (%s, now()) "
        "ON CONFLICT (chat_id) DO NOTHING",
        [chat_id])


def sub_keyboard(chat_id):
    rows = db_query(
        "SELECT attacks, digest, laws_signed, weekly, eu, status FROM bot_subscribers WHERE chat_id = %s",
        [chat_id])
    row = rows[0] if rows else {"laws_signed": True}

    def state(field, default=False):
        v = row.get(field)
        return bool(default if v is None else v)

    def btn(label, field, cb, default=False):
        return InlineKeyboardButton(
            f"{label}: {'✅ увімк' if state(field, default) else '❌ вимк'}", callback_data=cb)

    return InlineKeyboardMarkup([
        [btn("📜 Закони, що змінюють життя", "laws_signed", "sub_toggle_laws", default=True)],
        [btn("📰 Щоденний дайджест", "digest", "sub_toggle_digest")],
        [btn("📅 Тижневий підсумок", "weekly", "sub_toggle_weekly")],
        [btn("🚨 Інфоатаки", "attacks", "sub_toggle_attacks")],
        [btn("🇪🇺 Євроінтеграція", "eu", "sub_toggle_eu")],
        [btn("🔄 Нові законопроекти та зміни статусів", "status", "sub_toggle_status")],
        [InlineKeyboardButton("🗑 Видалити мене повністю", callback_data="sub_off")],
    ])


# --- Command handlers ---

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton("📜 Закон за номером", callback_data="bill_search")],
        [InlineKeyboardButton("👤 Депутат", callback_data="dep_search")],
        [InlineKeyboardButton("🏆 Топ депутатів", callback_data="top_deputies")],
        [InlineKeyboardButton("🇪🇺 Євроінтеграція", callback_data="eu_top")],
        [InlineKeyboardButton("🚨 Інфоатаки", callback_data="ia_attacks"),
         InlineKeyboardButton("🧪 Фейкі дня", callback_data="ia_fakes")],
        [InlineKeyboardButton("🔔 Підписки", callback_data="sub_menu")],
        [InlineKeyboardButton("ℹ️ Допомога", callback_data="help")],
    ]
    reply = InlineKeyboardMarkup(keyboard)
    ensure_subscriber(update.effective_chat.id)
    await update.message.reply_text(
        "🛡 <b>Страж Демократії</b>\n\n"
        "Моніторинг законопроектів Верховної Ради IX скликання.\n\n"
        "📜 За замовчуванням ти отримуєш сповіщення про підписані закони, "
        "що змінюють життя громадян. Інші розсилки (дайджест, інфоатаки, "
        "євроінтеграція) можна увімкнути в /sub.\n\n"
        "Оберіть дію:",
        reply_markup=reply,
        parse_mode="HTML",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 <b>Команди бота:</b>\n\n"
        "/bill <i>номер</i> — інформація про закон\n"
        "/dep <i>ім'я</i> — профіль депутата (ІЕД)\n"
        "/top — топ депутатів за ІЕД\n"
        "/eu — топ за євроінтеграцією\n"
        "/attacks — синхронні інфохвилі\n"
        "/fakes — ТОП перевірок фактчекерів дня\n"
        "/sub — керування підписками на сповіщення\n"
        "/off — видалити себе та всі підписки\n"
        "/help — це повідомлення\n\n"
        "Або скористайтесь кнопками нижче.",
        parse_mode="HTML",
    )


async def cmd_bill(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Обробка /bill <номер>."""
    text = update.message.text or ""
    match = re.search(r"/bill\s+(\S+)", text)
    if not match:
        await update.message.reply_text("Введіть номер закону. Приклад: /bill 14332")
        return
    await send_bill_info(update, match.group(1))


async def cmd_top(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    rows = db_query(
        "SELECT name, faction, kpi_v12_score, eu_integration_score "
        "FROM mps WHERE (end_date IS NULL OR end_date = '') AND kpi_v12_score > 0 "
        "ORDER BY kpi_v12_score DESC LIMIT 10"
    )
    if not rows:
        await update.message.reply_text("Дані відсутні.")
        return
    lines = ["🏆 <b>Топ-10 депутатів за ІЕД:</b>\n"]
    for i, r in enumerate(rows, 1):
        eu = f"🇪🇺 {r['eu_integration_score']:.0f}" if r.get("eu_integration_score", 0) > 0 else ""
        lines.append(f"{i}. <b>{r['name']}</b> ({r['faction']}) — ІЕД {r['kpi_v12_score']:.1f} {eu}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_eu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    rows = db_query(
        "SELECT name, faction, eu_integration_score, eu_euro_bills, eu_state_aid_bills "
        "FROM mps WHERE (end_date IS NULL OR end_date = '') AND eu_integration_score > 0 "
        "ORDER BY eu_integration_score DESC LIMIT 10"
    )
    if not rows:
        await update.message.reply_text("Дані відсутні.")
        return
    lines = ["🇪🇺 <b>Топ-10 за євроінтеграцією:</b>\n"]
    for i, r in enumerate(rows, 1):
        lines.append(
            f"{i}. <b>{r['name']}</b> ({r['faction']}) — {r['eu_integration_score']:.1f} "
            f"(ЄС: {r['eu_euro_bills']}, допомога: {r['eu_state_aid_bills']})"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


def progress_bar(value, max_val=100, length=10):
    """Generate text progress bar."""
    filled = int(value / max_val * length)
    return "█" * filled + "░" * (length - filled)


async def cmd_dep(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Профіль депутата з KPI v11."""
    text = update.message.text or ""
    match = re.search(r"/dep\s+(.+)", text)
    if not match:
        await update.message.reply_text("Введіть ім'я депутата. Приклад: /dep Юрчишин")
        return
    await send_dep_profile(update, match.group(1).strip())


async def send_dep_profile(update, name_query):
    rows = db_query(
        "SELECT id, name, faction, kpi_v12_score, kpi_v12_discipline, kpi_v12_legislation, "
        "kpi_v12_efficiency, kpi_v12_committee, kpi_v12_requests, kpi_v12_impact, "
        "committee_score, shannon_diversity, eu_integration_score, eu_euro_bills, "
        "authorship_ratio, total_bills, total_laws, bill_quality_score, "
        "signal_warnings, signal_strengths, signal_features, "
        "(SELECT committee_name FROM committee_members WHERE member_uid = mps.rada_uid LIMIT 1) as committee "
        "FROM mps WHERE (end_date IS NULL OR end_date = '') "
        "AND (name ILIKE %s OR rada_uid IN "
        "(SELECT rada_uid FROM deputy_aliases WHERE old_name ILIKE %s)) LIMIT 1",
        [f"%{name_query}%", f"%{name_query}%"],
    )
    if not rows:
        await update.message.reply_text(f"❌ Депутата '{name_query}' не знайдено.")
        return

    d = rows[0]
    lines = []
    lines.append(f"═══ <b>{d['name']}</b> ({d['faction']}) ═══")

    # ІЕД v12 — 6 рівних категорій
    lines.append("\n📊 <b>ІЕД</b> (v12, 6 рівних компонент)")
    lines.append(f"  C1 Дисципліна       {progress_bar(d['kpi_v12_discipline'])} {d['kpi_v12_discipline']:.0f}")
    lines.append(f"  C2 Законотворчість  {progress_bar(d['kpi_v12_legislation'])} {d['kpi_v12_legislation']:.0f}")
    lines.append(f"  C3 Результативність {progress_bar(d['kpi_v12_efficiency'])} {d['kpi_v12_efficiency']:.0f}")
    lines.append(f"  C4 Комітет          {progress_bar(d['kpi_v12_committee'])} {d['kpi_v12_committee']:.0f}")
    lines.append(f"  C5 Звернення        {progress_bar(d['kpi_v12_requests'])} {d['kpi_v12_requests']:.0f}")
    lines.append(f"  C6 Вплив            {progress_bar(d['kpi_v12_impact'])} {d['kpi_v12_impact']:.0f}")
    lines.append(f"  <b>ІЕД  {progress_bar(d['kpi_v12_score'])} {d['kpi_v12_score']:.1f}</b>")

    # Profile
    lines.append("\n📋 <b>Профіль</b>")
    if d.get("committee"):
        lines.append(f"  Комітет: {d['committee']}")
    shannon = d.get("shannon_diversity", 0) or 0
    spec = "Дуже вузька" if shannon < 2 else "Вузька" if shannon < 3 else "Середня" if shannon < 4.5 else "Широка"
    lines.append(f"  Спеціалізація: {spec} (H={shannon:.1f})")
    eu = d.get("eu_integration_score", 0) or 0
    if eu > 0:
        lines.append(f"  EU: {eu:.1f}")
    ar = d.get("authorship_ratio", 0) or 0
    style = "Індивідуальний" if ar > 0.5 else "Змішаний" if ar > 0.2 else "Колективний"
    lines.append(f"  Стиль: {style}")
    lines.append(f"  Законів: {d['total_bills']} (прийнято {d['total_laws']})")

    # Signals
    warnings = d.get("signal_warnings") or []
    strengths = d.get("signal_strengths") or []
    features = d.get("signal_features") or []

    if warnings:
        lines.append("\n⚠️ <b>Попередження</b>")
        for w in warnings:
            lines.append(f"  ⚠ {w}")
    if strengths:
        lines.append("\n✓ <b>Сильні сторони</b>")
        for s in strengths:
            lines.append(f"  ✓ {s}")
    if features:
        lines.append("\nℹ <b>Особливості</b>")
        for f in features:
            lines.append(f"  ℹ {f}")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML", disable_web_page_preview=True)


# --- Info attacks / subscriptions (v2) ---

async def cmd_attacks(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        build_attacks_text(), parse_mode="HTML", disable_web_page_preview=True)


async def cmd_fakes(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        build_fakes_text(), parse_mode="HTML", disable_web_page_preview=True)


async def cmd_sub(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    ensure_subscriber(chat_id)
    await update.message.reply_text(
        "🔔 <b>Підписки на сповіщення</b>\n\n"
        "За замовчуванням увімкнено лише 📜 <b>Закони, що змінюють життя</b> — пуш, коли "
        "підписано закон із поясненням «що зміниться для громадянина».\n\n"
        "Опційно (увімкни, якщо потрібно):\n"
        "📰 <b>Щоденний дайджест</b> — зведення змін за день (20:00).\n"
        "📅 <b>Тижневий підсумок</b> — огляд тижня (пн 08:00).\n"
        "🚨 <b>Інфоатаки</b> — пуш, коли ≥4 каналів синхронно поширюють один наратив.\n"
        "🇪🇺 <b>Євроінтеграція</b> — новини про переговорні кластери та реформи.\n"
        "🔄 <b>Нові законопроекти та зміни статусів</b> — стрічка всіх змін (гучно).\n\n"
        "Твій статус:",
        reply_markup=sub_keyboard(chat_id),
        parse_mode="HTML",
    )


async def cmd_off(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    db_exec("DELETE FROM bot_subscribers WHERE chat_id = %s", [chat_id])
    await update.message.reply_text(
        "🗑 Тебе видалено зі списку підписників. Дані про тебе не зберігаються.\n\n"
        "Повернутись: /sub")


# --- Bill info ---

def normalize_bill_number(number: str) -> str:
    """Нормалізує номер закону: видаляє суфікси /П, /П1, -1, -2, тощо.

    Приклади:
    - "14191/П" → "14191"
    - "14191-2" → "14191"
    - "15579" → "15579"
    """
    import re
    # Видаляємо суфікси: /П, /П1, /П2, ..., -1, -2, ..., -9
    return re.sub(r'[/\-]\w+$', '', number.strip())


async def send_bill_info(update, bill_number):
    """Шукає закон за номером та відправляє інформацію."""
    # 1. Точне совпадання (bill_number = '14191')
    rows = db_query(
        "SELECT b.id, b.bill_number, b.title, b.current_status, b.stage, "
        "b.toxicity, b.is_urgent, b.is_euro, b.url, b.agenda_category "
        "FROM bills b WHERE b.bill_number = %s LIMIT 1",
        [bill_number],
    )

    # 2. Якщо не знайдено — пробуємо нормалізований номер (без суфіксів)
    if not rows:
        normalized = normalize_bill_number(bill_number)
        if normalized != bill_number:
            # Точне совпадання з нормалізованим + всі варіанти з суфіксами (14191, 14191/П, 14191-1, тощо)
            rows = db_query(
                "SELECT b.id, b.bill_number, b.title, b.current_status, b.stage, "
                "b.toxicity, b.is_urgent, b.is_euro, b.url, b.agenda_category "
                "FROM bills b WHERE b.bill_number = %s OR b.bill_number ILIKE %s "
                "ORDER BY b.bill_number LIMIT 1",
                [normalized, f"{normalized}%"],
            )

    # 3. Якщо все ще не знайдено — partial match (початок або /номер)
    if not rows:
        rows = db_query(
            "SELECT b.id, b.bill_number, b.title, b.current_status, b.stage, "
            "b.toxicity, b.is_urgent, b.is_euro, b.url, b.agenda_category "
            "FROM bills b WHERE b.bill_number ILIKE %s OR b.bill_number ILIKE %s "
            "ORDER BY b.bill_number LIMIT 1",
            [f"{bill_number}%", f"%/{bill_number}"],
        )

    if not rows:
        await update.message.reply_text(f"❌ Закон #{bill_number} не знайдено.")
        return

    b = rows[0]
    bill_id = b["id"]

    # Risk assessment
    risks = db_query(
        "SELECT significance, impact, risk_score, toxicity, risk_level, "
        "raw_response FROM risk_assessments WHERE bill_id = %s LIMIT 1",
        [bill_id],
    )

    # Authors
    authors = db_query(
        "SELECT mp_name FROM bill_sponsors WHERE bill_id = %s ORDER BY sponsor_order LIMIT 5",
        [bill_id],
    )

    # Format message
    lines = []
    url = b.get("url", "")
    title = b.get("title") or ""
    if url:
        lines.append(f"📜 <b>#{b['bill_number']}</b> — <a href='{url}'>{title}</a>")
    else:
        lines.append(f"📜 <b>#{b['bill_number']}</b> — {title}")

    # Status + stage
    stage = b.get("stage", 0) or 0
    bar = "█" * stage + "░" * (5 - stage)
    status = b.get("current_status", "Невідомо")
    lines.append(f"📊 Статус: <b>{status}</b> | Стадія: {bar} {stage}/5")

    # Tags
    tags = []
    if b.get("is_urgent"):
        tags.append("⚡ Терміновий")
    if b.get("is_euro"):
        tags.append("🇪🇺 ЄС-інтеграція")
    if tags:
        lines.append(f"🏷 {' | '.join(tags)}")

    # Category
    if b.get("agenda_category"):
        lines.append(f"📂 {b['agenda_category']}")

    # Risk assessment
    if risks:
        r = risks[0]
        risk_level = r.get("risk_level") or "—"
        tox = r.get("toxicity")
        tox_str = f"toxicity={tox:.2f}" if tox else ""
        emoji = {"low": "🟢", "medium": "🟡", "high": "🟠", "critical": "🔴"}.get(risk_level, "⚪")
        lines.append(f"\n⚠️ <b>Ризик:</b> {emoji} {risk_level} {tox_str}")

        # Summary from raw_response
        if r.get("raw_response"):
            try:
                import json
                raw = json.loads(r["raw_response"]) if isinstance(r["raw_response"], str) else r["raw_response"]
                summary = raw.get("summary", "")
                if summary:
                    lines.append(f"📝 {summary[:300]}")
                detailed = raw.get("detailed_risks", [])
                if detailed:
                    lines.append("\n<b>Ризики:</b>")
                    for dr in detailed[:3]:
                        lines.append(f"  • {dr[:150]}")
            except Exception:
                pass
    else:
        lines.append("\n⚠️ Аналіз: не проведено")

    # Authors
    if authors:
        names = [a["mp_name"] for a in authors if a.get("mp_name")]
        if names:
            lines.append(f"\n👤 <b>Автори:</b> {', '.join(names[:3])}")

    # Citizen impact — «Що зміниться для громадянина»
    imp_rows = db_query(
        "SELECT json_data::jsonb -> 'citizen_impact' as impact "
        "FROM risk_assessments WHERE bill_id = %s LIMIT 1",
        [bill_id],
    )
    impact_blocks = format_citizen_impact(imp_rows[0].get("impact")) if imp_rows else []

    for msg in chunk_blocks(["\n".join(lines), *impact_blocks]):
        await update.message.reply_text(msg, parse_mode="HTML", disable_web_page_preview=True)


# --- Callback handlers (inline buttons) ---

async def callback_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "bill_search":
        await query.edit_message_text(
            "📜 Введіть номер закону:\n\nПриклад: <code>14332</code>",
            parse_mode="HTML",
        )
        ctx.user_state = "awaiting_bill_number"
        return

    if query.data == "top_deputies":
        rows = db_query(
            "SELECT name, faction, kpi_v12_score FROM mps "
            "WHERE (end_date IS NULL OR end_date = '') AND kpi_v12_score > 0 "
            "ORDER BY kpi_v12_score DESC LIMIT 10"
        )
        lines = ["🏆 <b>Топ-10 за ІЕД:</b>\n"]
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. <b>{r['name']}</b> ({r['faction']}) — {r['kpi_v12_score']:.1f}")
        await query.edit_message_text("\n".join(lines), parse_mode="HTML")
        return

    if query.data == "eu_top":
        rows = db_query(
            "SELECT name, faction, eu_integration_score FROM mps "
            "WHERE (end_date IS NULL OR end_date = '') AND eu_integration_score > 0 "
            "ORDER BY eu_integration_score DESC LIMIT 10"
        )
        lines = ["🇪🇺 <b>Топ-10 за євроінтеграцією:</b>\n"]
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. <b>{r['name']}</b> ({r['faction']}) — {r['eu_integration_score']:.1f}")
        await query.edit_message_text("\n".join(lines), parse_mode="HTML")
        return

    if query.data == "help":
        await cmd_help(update, ctx)
        return

    if query.data == "ia_attacks":
        await query.edit_message_text(
            build_attacks_text(), parse_mode="HTML", disable_web_page_preview=True)
        return

    if query.data == "ia_fakes":
        await query.edit_message_text(
            build_fakes_text(), parse_mode="HTML", disable_web_page_preview=True)
        return

    if query.data == "dep_search":
        await query.edit_message_text(
            "👤 Введіть прізвище депутата:\n\nПриклад: <code>Юрчишин</code>",
            parse_mode="HTML",
        )
        ctx.user_state = "awaiting_dep_name"
        return

    if query.data == "sub_menu":
        ensure_subscriber(query.message.chat_id)
        await query.edit_message_text(
            "🔔 <b>Підписки на сповіщення</b>\n\n"
            "За замовчуванням увімкнено лише 📜 Закони, що змінюють життя. "
            "Керуй тим, що приходитиме у твій чат:",
            reply_markup=sub_keyboard(query.message.chat_id),
            parse_mode="HTML",
        )
        return

    if query.data in ("sub_toggle_attacks", "sub_toggle_digest", "sub_toggle_laws",
                      "sub_toggle_weekly", "sub_toggle_eu", "sub_toggle_status"):
        chat_id = query.message.chat_id
        ensure_subscriber(chat_id)
        field = {
            "sub_toggle_attacks": "attacks",
            "sub_toggle_digest": "digest",
            "sub_toggle_laws": "laws_signed",
            "sub_toggle_weekly": "weekly",
            "sub_toggle_eu": "eu",
            "sub_toggle_status": "status",
        }[query.data]
        db_exec(
            f"""INSERT INTO bot_subscribers (chat_id, {field}, subscribed_at)
                VALUES (%s, true, now())
                ON CONFLICT (chat_id) DO UPDATE SET {field} = NOT bot_subscribers.{field}""",
            [chat_id])
        await query.edit_message_reply_markup(reply_markup=sub_keyboard(chat_id))
        return

    if query.data == "sub_off":
        chat_id = query.message.chat_id
        db_exec("DELETE FROM bot_subscribers WHERE chat_id = %s", [chat_id])
        await query.edit_message_text(
            "🗑 Тебе видалено зі списку підписників.\n\nПовернутись: /sub")
        return


async def text_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Обробка текстових повідомлень (номер закону / ім'я депутата)."""
    state = getattr(ctx, "user_state", None)
    if state == "awaiting_bill_number":
        ctx.user_state = None
        text = update.message.text.strip()
        if re.match(r"^\d+(-д)?$", text):
            await send_bill_info(update, text)
        else:
            await update.message.reply_text("Введіть коректний номер (наприклад: 14332)")
    elif state == "awaiting_dep_name":
        ctx.user_state = None
        name = update.message.text.strip()
        if 2 <= len(name) <= 60:
            await send_dep_profile(update, name)
        else:
            await update.message.reply_text("Введіть прізвище депутата (наприклад: Юрчишин)")


def main():
    token = os.getenv("TG_BOT_TOKEN", "")
    if not token:
        print("TG_BOT_TOKEN not set!")
        return

    # PID lock — prevent multiple instances
    pid_file = Path("/tmp/telegram_bot.pid")
    if pid_file.exists():
        old_pid = pid_file.read_text().strip()
        import subprocess
        try:
            subprocess.run(["kill", "-0", old_pid], check=True)
            print(f"Another bot instance running (PID {old_pid}). Exiting.")
            return
        except (subprocess.CalledProcessError, ProcessLookupError):
            pid_file.unlink()

    pid_file.write_text(str(os.getpid()))

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("bill", cmd_bill))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("eu", cmd_eu))
    app.add_handler(CommandHandler("dep", cmd_dep))
    app.add_handler(CommandHandler("attacks", cmd_attacks))
    app.add_handler(CommandHandler("fakes", cmd_fakes))
    app.add_handler(CommandHandler("sub", cmd_sub))
    app.add_handler(CommandHandler("off", cmd_off))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    # Register bot commands menu
    import asyncio
    bot = Bot(token=token)
    asyncio.run(bot.set_my_commands([
        BotCommand("start", "Запустити бота"),
        BotCommand("bill", "Інформація про закон"),
        BotCommand("dep", "Профіль депутата"),
        BotCommand("top", "Топ депутатів за ІЕД"),
        BotCommand("eu", "Топ за євроінтеграцією"),
        BotCommand("attacks", "Синхронні інфохвилі"),
        BotCommand("fakes", "ТОП перевірок фактчекерів дня"),
        BotCommand("sub", "Підписки на сповіщення"),
        BotCommand("off", "Видалити підписки"),
        BotCommand("help", "Довідка"),
    ]))

    print("Bot started...")
    try:
        app.run_polling(drop_pending_updates=True)
    finally:
        pid_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

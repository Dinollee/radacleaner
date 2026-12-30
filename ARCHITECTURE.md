# Architecture — Rada Cleaner

## Stack
- **Python 3** — sync scripts, LLM analysis, KPI calculation
- **PostgreSQL 18.4** — primary DB at 192.168.1.244/radacleaner
- **Express (Node.js)** — API server (worker/api-server.js, port 8788)
- **Cloudflare Pages** — dashboard (dashboard/)
- **Cloudflare Tunnel** — exposes API as api.dino.pp.ua
- **LLM** — Google AI Studio free tier: `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemma-4-31b-it` (короткі промпти) → OpenRouter free `nvidia/nemotron-3-ultra-550b-a55b:free` (резерв). All free tiers. See `scripts/test_llm_providers.py`.
- **Telegram Bot** — `telegram_bot.py` (python-telegram-bot v22), systemd `telegram-bot.service`

## Directory layout
```
src/              — shared Python modules (db, llm_client, helpers, telegram_notifier, prompts)
worker/           — Express API server (api-server.js)
dashboard/        — Cloudflare Pages frontend (index.html)
data/             — конфіги (disinfo_channels.json — канали моніторингу детектора атак)
migrations/       — SQL migration files
scripts/          — utility scripts (test_llm_providers.py, backfill_summaries.py)
systemd/          — .service unit files
tests/            — tests (tests/test_kpi_v12.py — ІЕД формула + compute_kpi)
telegram_bot.py   — Telegram bot (interactive commands)
calc_kpi_v12.py   — ІЕД calculation (active, 6 equal-weight categories)
```

## Data flow: Bill Assessment → Deputy ІЕД

```
RADA API (billinfo_full JSON)
  ↓
bills (significance, impact, risk_score, toxicity, is_urgent, is_euro)
  ↓
LLM Analysis (rag_engine.py → risk_assessments)
  ↓
bill_sponsors (rada_uid → links bill to deputy)
  ↓
calc_bill_quality.py → mps (bill_quality_score, avg_risk_score, authorship_ratio)
  ↓
calc_kpi_v12.py → mps (kpi_v12_score, kpi_v12_* — ІЕД)
```

## ІЕД — Індекс ефективної діяльності (v12, ACTIVE)

**6 рівних категорій, без ваг.** Кожна ∈ [0, 1]. `ІЕД = (C1+C2+C3+C4+C5+C6) / 6 × 100`

| # | Категорія | Метрики | Джерело |
|---|-----------|---------|---------|
| C1 | Дисципліна | `py×0.5 + pda×0.3 + vkp×0.2` | mp_votes |
| C2 | Законотворчість | `quality/5×0.3 + (1-risk/5)×0.3 + docs/2000×0.2 + authorship/0.5×0.2` | risk_assessments |
| C3 | Результативність | `adoption/100×0.7 + min(primary/10)×0.3` | bill_sponsors + bills |
| C4 | Комітет | публічна монотонна шкала `C4_LADDER`: немає ролі **40** · член **55** · секретар/голова підком. **70** · заступник **85** · голова/спікер **100** | committee_members |
| C5 | Звернення | `min(req_resp/20) × (0.7 + 0.3 × response_rate)` | itd.rada.gov.ua mprequests API (з пагінацією) |
| C6 | Вплив | `(1-risk/5)×0.6 + eu/35×0.4` | risk_assessments + eu_alignment |

Defaults: C2=0.5 (no LLM data), C3=0.5 (primary<3), C6=0.5 (no data). C1=0 if py<10%.
C4 — єдина опублікована шкала для всіх (v2.1): будь-яка роль ≥ відсутність ролі, крок 15.

### Методологія — публічна (v2.2, 2026-10-08)

Дашборд, футер на КОЖНІЙ сторінці: карточка «📖 Методологія ІЕД» (всі компоненти,
ваги, шкали, правила нейтралей) + «🤖 Промпт ШІ-аналізу законопроєктів» (дослівний
текст system+main промпта з `src/prompts.py`, нотатки про чанкинг і пост-перевірки).
⚠️ При зміні формул ІЕД або промптів — оновити розділ на дашборді і bump версії.

### Signals (Level 3 — auto-generated insights)

Three categories:
- ⚠ Warnings: spam, no committee work, narrow specialization, high urgent ratio
- ✓ Strengths: high quality, stable specialization, high efficiency, high discipline
- ℹ Features: collective authorship, narrow expert, EU profile

### Dashboard (UPDATED 2026-07-08)

- **"KPI" renamed to "ІЕД"** (Індекс ефективної діяльності) — legal safety
- **Deputies table**: sorted by ІЕД, shows 6 component columns with progress bars + color coding
- **Clickable column headers**: click to sort by that column
- **Deputy detail**: SVG hexagon radar chart (6 axes) + Profile grid + Signal badges
- **Schedule calendar**: activity badges (+N new, ~N changes) per day, clickable → modal with bill list
- **All dates**: dd.mm.yyyy format, UTC→Kyiv timezone conversion
- **API**: `/api/deputies` returns `ked12`, `kedDisc12`, `kedLegis12`, `kedEff12`, `kedComm12`, `kedReq12`, `kedImpact12`, `kedRank12`

### Home dashboard (2026-12-30, dev)
- Main screen (`dashboard/index.html`, `hm-*`) answers one question — how a bill becomes law:
  - 100-square chart (became law / in progress / stopped; resolutions excluded) + registration→signature days, both from `/api/lifecycle` (`counts`, `days.median`, `days.p75`)
  - vertical path of 6 steps (registration, committee + 1st reading, 2nd reading, President, law, stopped); a step expands its rules and bills via `/api/laws?mode=stage&stage=...`
  - 5 latest laws from `/api/laws?mode=impact`, headline → було/стане → modal. Tag filters and search removed from the UI (API params remain)
  - law card opens `/api/laws/:id` modal (citizen impact, passings timeline, votes, sponsors, links)
  - roll-call votes in the modal: clicking a vote / «За · Проти · Утримались» expands the deputy list, lazily loaded from `/api/votes/:voteId/deputies`, with faction dots and vote filters
  - old hub widgets (threats/KPI/EU/info attacks/clubs/lobbying/schedule) moved to secondary section «Розширений аналіз»; header counters removed
- ⚠️ Lifecycle mapping is based on `current_status`/`stage` (see `LIFECYCLE_CASE` in `worker/api-server.js`); `stage=4` is NOT used as the signed-laws list — only `current_status='Закон підписано'`.

### Auto-recalculation
- `radacleaner-mpstats.timer` (every 6h): sync factions → sync stats (with adoption_rate) → calc_kpi_v12
- `sync_eu_tracker.timer` (daily 09:00): EU cluster news monitoring + Telegram alerts

## Гармонізація законодавства (вхід EU Integration Index)

**Метод:** частка прийнятих законів (stage 4) серед EU-релевантних по главах.

### Дані
- `stats_cache`: `harmonization_ch1..32` (значення `"процент:всього:прийнято"`, пише calc_harmonization.py щоночі) + overall **31.1%**
- ⚠️ Старі ключі `harmonization_cluster1-6` МЕРТВІ з 2026-07-09 (пись/читання розійшлися — виправлено 2026-08-21 агрегацією ch→cluster на стороні API)
- `eu_alignment_chapters` / `eu_alignment_overall` — keyword alignment (legacy, історія тренду)
- Агрегація по кластерах для дашборда: `EU_CLUSTER_CHAPTERS` в api-server.js (harm = середнє harmonization_ch глав кластера)

### Джерела для трекінгу кластерів
1. EC RSS: `enlargement.ec.europa.eu/node/2/rss_en`
2. Європравда: `eurointegration.com.ua` (скрапінг)
3. pulse.kmu.gov.ua: моніторинг 24 напрямків асоціації

## EU Integration Index v1 (гіпотетичний рівень євроінтеграції)

Композитний індекс: переговорний трек (статуси кластерів) + законодавчий трек (гармонізація).

### Формула
```
INDEX       = round(0.5 × NEGOTIATION + 0.5 × LEGISLATION, 1)
NEGOTIATION = середнє по 6 кластерах: not_opened=0, opened=50, provisionally_closed=100
LEGISLATION = overall гармонізація (calc_harmonization.py: total_signed/total_bills×100)
```
Поточне значення: **23.9** (NEGOTIATION=16.7 — відкриті C1+C6; LEGISLATION=31.1).

### Дані
- Таблиця `eu_cluster_status` (migration 023): cluster_id PK, status CHECK, event_date, source_url
- Ключ `stats_cache` → `eu_integration_v1`: JSON `{v, index, negotiation, legislation, clusters[], computed_at}` — пише calc_harmonization.py при нічному перерахунку
- API `/api/eu-alignment`: повертає `index{value,negotiation,legislation,computedAt}`, `clusters[{id,status,eventDate,sourceUrl,harm}]` (harm = середнє harmonization_ch по главах кластера), `timeline[]`, `news[]` (8 свіжих з eu_news_*), `trend[]` + legacy поля (overall, chapters, harmonizationScore...)

### Авто-детекція відкриттів
`sync_eu_tracker.py` (щоденно 09:00): консервативна регекс-детекція `detect_cluster_opening(title, summary)` — потрібні одночасно контекст «accession negotiations/cluster», дієслово відкриття та номер/назва кластера. При збігу — UPSERT статусу 'opened' в eu_cluster_status (тільки якщо статус ще не змінювався).

## Key scripts
| Script | Purpose |
|---|---|
| sync_all.py | Master pipeline: factions → stats → committees → MSI/K_pb → Quality/Risk → EU scores → requests (ІЕД v12 рахує окремо mpstats) |
| bill_sync.py | Bill sync from RADA bulk JSON (status, documents, **authors**, isUrgent, isEuro) |
| sync_bill_passings.py | Bill passings from bulk JSON (1x/day) |
| sync_bill_passings_html.py | **Bill passings from HTML (every 4h): АКТИВНІ закони (остання подія ≤7 днів) першими, потім ніколи не синхронізовані, потім ротация застарілих (500/запуск)** |
| sync_votes.py / sync_votes_bulk.py | Fetch voting records from **meeting.rada.gov.ua**: `work/vote/voting/{bill_number}_skl9.frame` → g_id (`vot-NNNN_skl9`) → `work/vote/vot-{g_id}_skl9` (per-MP card HTML: `mp-card` class for/against/abstain/novote/absent; names = `mps.name` short form, resolved via deputy_aliases). ⚠️ Старий `w1.c1.rada.gov.ua/pls/radan_gs09/*` видалено з DNS ~04.11.2026 (403 з 28.10) — голосування не синкалися 28.10–30.12. Bulk (6h): дві групи Bulk (6h): дві групи — stage≥2 з updated_at за 4 дні (нові голоси = новий статус) + voteless зі статусом, що передбачає пленарне голосування; парсить ЛИШЕ нові g_id (diff vs votes); `--since YYYY-MM-DD` — catch-up. ⚠️ Прогрес-файл чорним списком вилучено (2026-10-08) — див. RESEARCH T4 |
| sync_mp_factions.py | Deputy faction membership |
| sync_mp_bills.py | Bills per deputy (FULL NAME matching!) |
| sync_mp_stats.py | Voting stats per deputy (ПЯ/ПДА/ВКП) + adoption_rate |
| sync_committee_members.py | Committee assignments |
| sync_deputy_requests.py | Deputy requests (matches by first+patronymic initials) |
| calc_bill_quality.py | Quality/Risk/Authorship recalculation (weighted by sponsor_order) |
| calc_kpi_v12.py | **ІЕД**: 6 equal-weight categories (C1-C6) |
| calc_eu_llm.py | EU Score from LLM aggregation (raw_analysis) |
| sync_eu_tracker.py | EU cluster monitoring (EC RSS + Європравда) + авто-детекція відкриттів кластерів → eu_cluster_status. Пуш: групування за категорією («🔓 Відкриття кластера N» окремо, «📜 Реформи», «💰 Фінансування»), переклад en→uk батчем через nemotron, дедуп по md5(url) |
| sync_schedule_legacy.py | Plenary calendar from **meeting.rada.gov.ua/work/main/daypYYYYMM** (daily 07:30): дні з `<div class="event">Пленарні засідання` → rada_schedule (event_type='plenary'). `--since YYYYMM` — бекфіл. Старий w1.c1.rada.gov.ua мертвий. |
| sync_committee_schedule.py | Committee meetings from committees.rada.gov.ua (daily 07:40) |
| sync_holidays.py | Holidays → rada_schedule |
| sync_info_monitor.py | **Info attack collector** (every 30 min): factcheck RSS + t.me/s disinfo channels → info_items (simhash dedup) |
| detect_attacks.py | **Burst detector**: union-find кластеризація 48ч вікна, правило ≥4 TG-каналів/≥8 постів, debunk lookup, bill linking, TG-алерт з cooldown+ескалацією |
| label_narratives.py | **Nightly LLM labeling** (07:15): 2 nemotron виклики → stats_cache `info_digest` (нарративи дня + ТОП фактчеків) |
| sync_disinfo_channels.py | **Monthly watchlist refresh** (1st 06:50): список СБУ → новые каналы авто (SearXNG `site:t.me` + og:title fuzzy-match UA/RU нормализация), liveness всех, prune dead_streak≥3. ⚠️ SearXNG повертає 403 — автоматичний пошук не працює, потрібне ручне додавання каналів до data/disinfo_channels.json.
| calc_voting_clubs.py | **Клуби голосування** (щотижня пн 05:00): numpy-матриця голосувань активних депутатів, попарна узгодженість у СПІРНИХ голосуваннях (були і «за», і «проти»), пари ≥400 спільних і ≥70% → voting_allies + stats_cache `voting_clubs_meta` |
| backfill_interest_sectors.py | **Бекфілл interest_sectors** (щодня 08:30): процедурним — [] без LLM, непроцедурним — LLM-екстракція 0-3 галузей з raw_analysis (300/запуск, пріоритет risk_score DESC) |
| backfill_citizen_impact.py | **«Що зміниться для громадянина»** (щодня 05:30): процедурним/без тексту — фіксований об'єкт без LLM, непроцедурним — LLM-генерація до/після (3-5 пар, max 1-2 речення) з ПОВНОГО plain_text (до 50K символів, не з raw_analysis!), 300/запуск, пріоритет risk_score DESC, мовний чекер + retry |
| calc_deputy_portraits.py | **Портрет депутата** (щодня 04:30, свіжі <6д пропускаються): факт-лист з наших даних (ІЕД+ранги, однодумці, інтереси) → LLM пише характеристику + персональні сигнали → mps.portrait/portrait_signals |
| sync_nazk_declarations.py | **Декларації НАЗК** (щодня 06:00, другим ExecStart — enrich_company_sectors.py): пошук за прізвищем public.nazk.gov.ua/documents/list з серверними фільтрами (responsible_position=52 «народний депутат», лише декларації; догуляє ?page=N до 5) → фільтр посада депутата/комітету + ПІБ з ініціалами ім'я та по батькові → v2 JSON API → корпоративні права (компанії, ЄДРПОУ) + LLM-класифікація галузі за назвою (sector_source=auto_name) → deputy_declarations |
| calc_interest_profiles.py | **Профіль інтересів** (щодня 08:30, після бекфілу): авторство + голосування «за»/«проти» за галузями → deputy_interests |
| sync_lobbying_registry.py | **Реєстр лобіювання НАЗК** (щодня 07:00): transparency.nazk.gov.ua/api/v1/public (allsubjects + report?id={guid}, подвійне JSON-кодування відповідей!) → lobbying_subjects/lobbying_objects; №NNNN з предмета лобіювання валідується EXISTS bills.bill_number |
| eu_alignment.py | EU keyword alignment scoring (legacy, replaced by harmonization) |
| analyze_api.py | LLM risk analysis worker |
| night_batch.py | Nightly bill fetch + analysis trigger (3 workers, sliding window, language check) |
| monitor.py | Telegram monitor: NEW bills + status change posts |
| daily_digest_llm.py | **Daily digest: deterministic format (no LLM)** — fixed template, data from DB + rada.gov.ua scraping |
| weekly_digest.py | **Weekly digest (пн 08:00):** детерміновані групи (підписані / відхилено / ризиковані) + **один LLM-виклик** для «📝 ГОЛОВНЕ» (3-5 буллетів українською для звичайного користувача). Мовний гейт (латинка>30% / mix «wprowadжує» → fallback на без LLM). Посилання itd.rada.gov.ua + dashboard |
| telegram_bot.py | **Telegram bot**: /bill, /dep, /top, /eu, /attacks (синхронні хвилі), /fakes (ТОП фактчеків), /sub+/off (персональні підписки: 📜 Закони, що змінюють життя [default ON], 📰 Щоденний дайджест, 📅 Тижневий підсумок, 🚨 Інфоатаки, 🇪🇺 Євроінтеграція, 🔄 Нові законопроекти та зміни статусів; /start реєструє підписника з дефолтами). Search: exact match → normalized (strip /П, -N) → strict partial (starts-with or /number). `normalize_bill_number()` helper. |
| telegram_notifier.py | Telegram alerts (send_message, format_risk/status) |
| d1_client.py | PostgreSQL client (auto-converts ? → %s) |
| worker/api-server.js | Express API (port 8788) — bills, deputies, EU integration index, schedule, info-digest, voting-clubs, interests |
| dashboard/index.html | Cloudflare Pages frontend — single-page app: Дашборд (життєвий цикл + стрічка підписаних законів), Розширений аналіз (старі віджети ризиків/ІЕД), Закони (таб «🏛 Лобіювання»), Депутати (ІЕД + radar + Портрет + Однодумці + Профіль інтересів + Бізнес за декларацією), Графік (календар активностей), EU Alignment (індекс євроінтеграції), Інфоатаки, Клуби (крос-фракційні пари + реєстр лобіювання НАЗК), Бот (підключення до @RadaCleaner_bot) |
| scripts/sync_prompt_to_dashboard.py | Синхронізація тексту промптів у методологію дашборда (маркери PROMPT-SYSTEM/PROMPT-MAIN) — запускати після кожної зміни src/prompts.py |

## Night Batch (UPDATED 2026-07-15)

**night_batch.py** — пакетний LLM аналіз законів (21:00-08:00).

### Конфігурація
| Параметр | Значення |
|----------|----------|
| Workers | **3** (parallel threads) |
| Context window | Sliding window: max 9 messages (~153K tokens) |
| Rate limiting | Gemini: 15 RPM / 250K TPM / 500 RPD на модель (2 lite-моделі), OpenRouter: 10/min |
| Language check | Ukrainian only (retry if English) |

### Фікси (2026-07-15)
1. **Sliding window** — фікс 400 помилок OpenRouter (контекст >262K tokens)
2. **Rate limiting** — запобігає 429 помилкам при 3 воркерах
3. **Language check** — retry при англійському аналізі (>30% українських літер)

### Швидкість
| Метрика | 1 worker | 3 workers |
|---------|----------|-----------|
| Чанків/хв | 0.10 | 1.40 |
| Законів/день | ~50 | ~350 |
| Прискорення | — | **13.3x** |

## Data sources
- **billinfo_list-skl9.json** — bill list (15K records, no authors)
- **billinfo-skl9.json** — full bill data (130MB, has `initiators` field with authors)
- Both from `data.rada.gov.ua/ogd/zpr/skl9/`
- Updated daily (usually overnight)

## DB schema (key tables)
- **bills** — 15K+ bills from RADA API. Has: significance, impact, risk_score, toxicity (set by LLM), is_urgent, is_euro (from JSON)
- **bill_sponsors** — 15K+ author records (extracted from JSON initiators). Columns: bill_id, mp_id, mp_name, rada_uid, sponsor_order
- **mps** — 460 deputies. rada_uid = stable identity key (from RADA API person.id). Name changes live in deputy_aliases; lookups go through src/aliases.resolve_name_candidates().
  - kpi_v12_score, kpi_v12_rank — ІЕД results (6 equal-weight categories)
  - kpi_v12_discipline/legislation/efficiency/committee/requests/impact — 6 components
  - kpi_v11_score, kpi_v11_rank — KPI v11 results (legacy, 5 weighted components)
  - kpi_v11_effectiveness/discipline/efficiency/control/quality — 5 components (legacy)
  - signal_warnings, signal_strengths, signal_features — JSONB signal arrays
  - lei, bill_quality_score, avg_risk_score — quality metrics
  - authorship_ratio, adoption_rate, shannon_diversity, unique_coauthors — profile
  - eu_integration_score, eu_euro_bills, eu_risk_bills, eu_state_aid_bills — EU
  - requests_with_response, committee_score — interaction
  - documents_count — bill document richness
- **mp_votes** — 7.5M voting records
- **bill_sponsors** — deputy↔bill links (rada_uid, mp_id, sponsor_order)
- **risk_assessments** — LLM analysis results. json_data (TEXT, потрібен `::jsonb` cast) містить: has_risks, risk_categories, interest_sectors, **citizen_impact** ({affects_citizens, headline, changes[{before,after,who}], no_impact_reason} — «що зміниться для громадянина» простою мовою; пише backfill_citizen_impact.py, читає дашборд у картці закону)
- **committee_members** — 385 members, 24 committees
- **eu_alignment_overall / eu_alignment_chapters** — EU alignment scores (trend history)
- **eu_cluster_status** — переговорні кластери: status CHECK(not_opened|opened|provisionally_closed), event_date, source_url (migration 023)
- **rada_schedule** — пленарні/день запитань/свята (uniq date+event_type); **rada_committee_schedule** — засідання комітетів (uniq_rcs_meeting)
- **info_items** — сырий інфопотік детектора атак: factcheck RSS + t.me/s канали, url UNIQUE, simhash BIGINT, cluster_id (migration 024)
- **attack_alerts** — зафіксовані синхронні хвилі: label, channels/posts count, debunk_url, related_bill_number, alert_sent
- **bot_subscribers** — персональні підписки пушів бота: chat_id PK + флаги `laws_signed` (default **TRUE**), `digest`, `weekly`, `attacks`, `eu`, `status` (усі default FALSE; migration 025 + 031 + 032). Запис створюється при першому /start (`ensure_subscriber`) — новий користувач отримує лише «Закони, що змінюють життя» (laws_signed); решта вмикається в /sub. Розсилка — через `src/telegram_notifier.broadcast_to_subscribers(text, flag, exclude=TELEGRAM_CHAT_ID)`: laws_signed — monitor.py (B variant law-impact), digest — daily_digest_llm.py, weekly — weekly_digest.py, attacks — detect_attacks.py, eu — sync_eu_tracker.py, status — monitor.py (нові законопроєкти + зміни статусів + high-risk). Адмін-чат (TG_CHAT_ID) отримує все як і раніше, з розсилки виключений (exclude), щоб не було дублів.
- **voting_allies** — попарна узгодженість голосувань активних депутатів: mp_a<mp_b, common/agree (по спірних голосуваннях), pct, cross_faction (migration 026); пише calc_voting_clubs.py, читає /api/voting-clubs
- **deputy_interests** — профіль інтересів депутата: mp_id+sector PK, authored/voted_for/voted_against (migration 027); джерело = risk_assessments.json_data.interest_sectors (словник INTEREST_SECTORS у src/prompts.py); пишуть backfill_interest_sectors.py + calc_interest_profiles.py, читає /api/interests
- **lobbying_subjects / lobbying_objects** — Реєстр прозорості НАЗК (закон №3606-20): суб'єкти лобіювання та їх декларації (акт, відомство, представник, дати контактів), bill_number витягнутий з тексту і валідований по bills (migration 028); пише sync_lobbying_registry.py, читає /api/lobbying
- **deputy_declarations** — остання декларація депутата в НАЗК: uuid, submitted_at, declaration_year, companies jsonb (назва/ЄДРПОУ/частка) (migration 030); пише sync_nazk_declarations.py, читає /api/declarations
- mps.portrait / portrait_signals — LLM-портрет депутата з даних моніторингу (migration 029); пише calc_deputy_portraits.py; дашборд показує portrait, старі signal_* — fallback
- **deputy_aliases** — name change history (marriage/divorce): old_name → new_name per rada_uid. Auto-populated by src/bill_sync.py when RADA shows a surname that differs from mps.name for a known rada_uid; seeded with 6 manual entries (2026-06). Consumers: sync_nazk_declarations.py (searches declarations under old surnames), sync_mp_factions/dates/bills, worker/api-server.js `/api/deputies/:name`, telegram_bot.py /dep — via src/aliases.resolve_name_candidates() or `rada_uid IN (SELECT … FROM deputy_aliases WHERE old_name ILIKE $1)`

## API
- Express: `https://api.dino.pp.ua` (tunnel → localhost:8788)
- Dashboard: Cloudflare Pages static site
- Key endpoints: `/api/bills`, `/api/deputies`, `/api/deputies/:name`, `/api/eu-alignment` (EU integration index v1 + clusters/timeline/news + legacy compat), `/api/eu-alignment/trend`, `/api/schedule`, `/api/plenary-sessions`, `/api/activity-calendar` (bills activity + votes/committee/eu), `/api/activity-day`, `/api/info-digest` (нарративи дня + атаки), `/api/voting-clubs` (клуби голосування: `?limit=` топ крос-фракційних пар, `?mp=ID` однодумці депутата), `/api/interests?mp=ID` (профіль інтересів за галузями), `/api/lifecycle` (counts етапів), `/api/laws` (`mode=impact|signed|stage`, `tag`, `q`, `limit`, `offset`), `/api/laws/:id` (легка картка + citizen_impact + passings/votes/sponsors), `/api/votes/:voteId/deputies` (поіменний список для картки закону), `/api/dashboard` (unified)
- Timezone: all date queries convert UTC→Europe/Kyiv
- ⚠️ Календар активностей: «зміни» рахуються за ОФІЦІЙНОЮ датою події (`bill_passings.pass_date` — та сама, що в хронології картки закону), а НЕ за моментом виявлення синком (`change_log.created_at`) — інакше вечірні події з'їжджали на наступний день. «Нові» — за моментом появи в моніторингу (офіційної дати реєстрації немає в 100% покриття).
- Dashboard deploy: `npx wrangler pages deploy dashboard --project-name radacleaner-dashboard`

## Free LLM Providers (перехід на Gemini free tier — 2026-12-30)

Провайдер-тест: `./venv/bin/python scripts/test_llm_providers.py`. Усе безкоштовно.

### Google AI Studio (основний) — `GEMINI_MODELS` в .env
Ланцюг: `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemma-4-31b-it` (лише короткі промпти) → OpenRouter (резерв).
| Модель | RPM | TPM | RPD | Примітка |
|---|---|---|---|---|
| `gemini-3.5-flash-lite` | 15 | 250K | 500 | основна: 3.4с на 20K-токенному промпті, валідний UA JSON |
| `gemini-3.1-flash-lite` | 15 | 250K | 500 | друга (коли перша вичерпала RPD) |
| `gemma-4-31b-it` | 30 | **16K** | 14.4K | тільки промпти ≤12K ток.; часто 503 |
| `gemini-3.8/3.6/3.5/3-flash`, `helium`, `4-hydrogen` | 5 | 250K | 20 | для батчів непридатні |
| `gemini-3.1-pro`, `4-neon`, `4-carbon` | 0 | — | — | безкоштовно недоступні |
- Квоти в `src/llm_client.py` (`_ModelQuota`: RPM + TPM-вікно + RPD-лічильник на модель, запас 10%; TPM оцінюється як симв/2.5 + відповідь, потім замінюється на `usageMetadata.totalTokenCount`). RPD-лічильник скидається за локальною північчю (Google — за PT, різниця до ~10 год → можливі 429 вранці, код їх ретраїть і переходить на наступну модель).
- Оцінка навантаження: ~150–250 викликів/день у спокої (портрети ~386 за цикл, nazk ~40/день, citizen-impact 0–15, night-batch 1–5 законів × 2–4 виклики), пик ~600–700; 2 lite-моделі дають 900 RPD і 500K TPM.

### OpenRouter (резерв) — `LLM_MODEL` в .env
- `nvidia/nemotron-3-ultra-550b-a55b:free` (1M ctx, ~3с) — 1000 req/day free; лімітер 10/min.
- Альтернативи: `nvidia/nemotron-3.5-super-vl:free`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`.
- DEAD: `nvidia/nemotron-3-super-120b-a12b` (404/410 з 2026-10-03), `openrouter/owl-alpha` (404).
- ⚠️ `:free` slugs rotate — re-probe before blaming keys/network.
- NVIDIA API (integrate.api.nvidia.com) вилучено з ланцюга 2026-12-30 (модель EOL, дублювала OpenRouter).

## Systemd Services
| Service | Timer | Purpose |
|---------|-------|---------|
| `radacleaner-api` | — (daemon) | Express API (port 8788) |
| `radacleaner-tunnel` | — (daemon) | Cloudflare Tunnel → api.dino.pp.ua |
| `telegram-bot` | — (daemon) | Telegram bot polling (@RadaCleaner_bot) |
| `radacleaner-analyze` | — (daemon) | pending_analysis worker (poll 30s, timeout 3600s/bill) |
| `monitor` | :05 и :35 | Telegram monitor: new bills, status changes, high-risk alerts |
| `digest` | daily 09:00 | Daily digest #1 (`monitor.py --daily`) |
| `digest-llm` | daily 20:00 | Daily digest #2 (`daily_digest_llm.py`, deterministic, no LLM) |
| `sync_schedule` | daily 07:30 | VRU plenary calendar sync (legacy HTML calendar) |
| `sync_committee_schedule` | daily 07:40 | Committee meetings sync (committees.rada.gov.ua weekly pages) |
| `sync_info_monitor` | every 30 min | Info attack collector: factcheck RSS (ЦПД/VoxCheck/StopFake/Детектор/SPRAVDI) + t.me/s disinfo channels → info_items; другим ExecStart — `detect_attacks.py` (Phase 2 burst detector: union-find кластеризация simham/Jaccard, бьорст ≥4 TG-каналов и ≥8 постов за ≤24ч, спростування фактчекеров, cooldown кампаний, TG-алерт) |
| `sync_disinfo_channels` | monthly 01 06:50 | Watchlist refresh: парсинг списка СБУ (5.ua), резолвинг новых каналов через SearXNG site:t.me + og:title, liveness-проверка всех, prune мёртвых ≥3 дней, TG-отчёт при изменениях. ⚠️ SearXNG 403 — автоматичний пошук не працює.
| `voting-clubs` | Mon 05:00 weekly | Клуби голосування: попарна узгодженість депутатів у спірних голосуваннях → voting_allies (вкладка «🤝 Клуби» + блок «Однодумці» в профілі) |
| `interest-profiles` | daily 08:30 | Бекфілл interest_sectors (LLM-екстракція 300/день з raw_analysis) + профіль інтересів депутатів → deputy_interests (блок «Профіль інтересів» в профілі депутата) |
| `citizen-impact` | daily 05:30 | «Що зміниться для громадянина»: до/після простою мовою з повного тексту закону → risk_assessments.json_data.citizen_impact (блок «👥 Що зміниться для громадянина» в картці закону; TimeoutStartSec=43200, резюмиться сам) |
| `lobbying-registry` | daily 07:00 | Синхронізація Реєстру прозорості НАЗК → lobbying_subjects/lobbying_objects (вкладка «🏛 Лобіювання» в картці закону + блок на вкладці Клуби) |
| `deputy-portraits` | daily 04:30 | Портрети депутатів: LLM-узагальнення даних моніторингу → mps.portrait (блок «🧭 Портрет депутата») |
| `nazk-declarations` | daily 06:00 | Декларації НАЗК: компанії депутатів (корпоративні права) → deputy_declarations (блок «Бізнес за декларацією») |
| `sync_bills` | hourly :55 | Bill sync from RADA (bulk JSON + passings) |
| `sync_bill_passings_html` | every 4h :15 | Bill passings sync (HTML parsing, real-time) |
| `sync_eu_tracker` | daily 09:00 | EU cluster news monitoring + Telegram alerts |
| `radacleaner-votesync` | every 6h :00 | Voting records sync (`sync_votes_bulk.py`, дві групи + g_id diff, без progress-файлу) |
| `radacleaner-mpstats` | every 6h | factions + stats + **ІЕД recalc** (calc_kpi_v12.py) |
| `night-batch` | 21:00 (+stop 08:00) | LLM analysis, 3 workers, alert on err>10 |

Cron ліквідовано (2026-08-21): все планування — systemd timers (17 активних). sync_period */10 пн-пт; eu_alignment daily 04:00.
Всі unit-файли зберігаються в `systemd/`. Після редагування: `sudo cp systemd/<unit> /etc/systemd/system/ && sudo systemctl daemon-reload` (в /etc — КОПІЇ, не symlink).

## Roadmap
See `RESEARCH.md` — "ROADMAP — Project Plan" section. 7 groups, dependency graph.
Current status (2026-10-09): **ІЕД v12 + аналітика впливу + citizen-impact ACTIVE**. Дашборд: ІЕД radar + Графік + EU Integration Index + Інфоатаки + **🤝 Клуби голосування** (крос-фракційні пари) + профілі депутатів (**Портрет** LLM 387/387 активних, **Однодумці**, **Профіль інтересів**, **Бізнес за декларацією НАЗК** з банером перетину «бізнес ∩ закони») + **👥 «Що зміниться для громадянина»** в картці закону (до/після простою мовою з повного тексту, citizen-impact.timer 05:30). Реєстр лобіювання НАЗК (вкладка в картці закону). Telegram bot menu v2 (/attacks /fakes /sub) + персональні підписки на пуші (атаки, дайджест, **закони з citizen_impact** — окремий пуш при stage 4). 21 канал моніторингу дезінфо.

**Останні сесії (2026-10-08/09):**
- **votesync re-verify (T4)**: синк був мертвий (progress-файл = перманентний чорний список через `--resume` у таймері + `NOT EXISTS votes` не перечитував нові g_id). `sync_votes_bulk.py` переписано: дві групи вибору (updated_at за 4 дні ∪ voteless з `VOTE_IMPLYING_STATUSES`) + diff нових g_id, `--since` catch-up, progress-файл вилучено, юніт timeout 1800→7200. Catch-up: +197 votes/+32k mp_votes, max vote_date 01.09→17.09.
- **Класифікація процедурних (3 пункти)**: МЕЖА КЛАСИФІКАЦІЇ в `prompts.py` **і** `rag_engine.CHUNK1_PROMPT` (chunk-етап має власний промпт + early-stop — правки тільки в FINAL не працювали); детермінований тайбрейкер `PROCEDURAL_TITLE_RE` (з `\b`, лише true-напрямок) + data-fix 78; рераналіз: хибно-процедурних «Проєкт Закону» **67→10**. Методологія v2.2 (дашборд prod).
- **Аудит 5 stage-4 + гігієна карточок**: PROCEDURAL_IMPACT нарешті застосовується (3084 рядки), HTML-entities у 67 title (unescape у `_exec_bill`), мовні викачки в json_data. Виявлено: llm_client тихий hang (kill+`timeout`-обгортка), `d1_query` literal `%` → `%%`.

**Сесія 2026-12-30 (вечір): підписки Telegram-бота.** Аудит розсилок за тиждень (23–30.12, усі в адмін-чат 349941927): 66 повідомлень — monitor 54 (нові законопроєкти 22, групові зміни статусів ~20, пуші «ЗАКОН ПІДПИСАНО + що зміниться» 4 закони/6 повідомлень, high-risk 0), digest 09:00 — 5, digest-llm 20:00 — 6, weekly — 1; атаки/євро — 0. Рішення: новий користувач отримує лише laws_signed (за підписані закони з citizen_impact), решта — опційно в /sub (digest, weekly, attacks, eu, status). Додано migration 032, `broadcast_to_subscribers()` в telegram_notifier, `ensure_subscriber()` на /start+/sub, пуші monitor/daily_digest_llm/weekly_digest/sync_eu_tracker/detect_attacks переведені на флаги (адмін-чат виключений з broadcast, щоб не дублювати). Тест `test_subscriber_defaults_only_laws_signed`.

**Остання сесія (2026-12-30):** votesync + пленарний календар оживлено. `w1.c1.rada.gov.ua` помер (403 з 28.10, NXDOMAIN з 04.11) → джерело `meeting.rada.gov.ua`: `work/vote/voting/{bn}_skl9.frame` → `work/vote/vot-{id}_skl9` (картки `mp-card for/against/abstain/novote/absent`, імена = коротка форма `mps.name` + `deputy_aliases`), календар `work/main/daypYYYYMM` (подія `<div class="event">Пленарні засідання`). Catch-up `--since 2026-10-01`: +319 голосувань / +124k mp_votes (max vote_date 14.10 → 23.12); календар `--since 202608`: 44 пленарні дати (max 23.12). LLM-модель: `nemotron-3-ultra-550b-a55b:free` (стара super-120b — 404/410).

## Rules
- NEVER match deputies by last name alone — always full name
- mps.rada_uid is the stable identity key (from RADA API person.id); text names are mutable
- FK relationships use mps.id, never text mp_name
- Dashboard uses ІЕД (not "KPI") — legal safety
- Dashboard deploys: `npx wrangler pages deploy dashboard --project-name radacleaner-dashboard`
- PostgreSQL uses %s placeholders, not ?
- PostgreSQL numeric returns as strings — use Number() in JS before .toFixed()
- created_at is text in UTC — convert to Kyiv timezone in API queries
- Gemini rate limit: 12 req/min, 1400 req/day (enforced in llm_client.py)
- PDF downloads: retry 3 times with backoff on 503/429/500
- `bills.act_number` — official law number in IX-convocation register (e.g. «4931-ІХ»), 100% заповнений для stage 4. Дашборд показує бейдж із посиланням на zakon.rada.gov.ua/laws/show/{номер} (кирилиця ІХ → латиниця IX для URL)
- `d1_client._exec_bill` розкодовує HTML-сутності в `title` при записі: RADA bulk `name` містить `&#xA;`/`&#x27;` — це єдиний writer, фікс централізований (67 старих рядків очищено 2026-10-08)
- `json_data.has_risks` — обов'язковий ключ: фронтенд фільтрує рендеринг ризиків за ним. rag_engine гарантує його для непроцедурних аналізів (модель nemotron іноді пропускає; міграція 017 бекфіллила 246 старих рядків)
- **citizen_impact push notifications**: при статусі "Закон підписано" → monitor.py надсилає окремий пуш для законів з `affects_citizens=true` (B variant) в адмін-чат і всім підписникам з `laws_signed=true`; решта йде в групі статусів (A variant, розсилка за флагом `status`, default off). Кнопка 📜 «Закони, що змінюють життя» в /sub — увімк/вимк (`bot_subscribers.laws_signed`, default TRUE). Рендер: `src/telegram_notifier.py` → `format_citizen_impact()` (блоки «Було/Стане», без обрізання, HTML-екранування) + `chunk_blocks()` (ділить на повідомлення ≤4000 по межах блоків). Використовують monitor.py (`_format_law_impact_messages`) і telegram_bot.py (картка /bill).
- **`is_procedural` — гібридна класифікація (2026-10-09)**: LLM (зрідка хибить, відносячи substantive до процедурних) + детермінований тайбрейкер `PROCEDURAL_TITLE_RE` у rag_engine — **лише true-напрямок** (ПРОЦЕДУРНИЙ понад LLM для заголовків «порядок денний / депутатський запит / зміни до регламенту»). `\b` в regex обов'язковий — без нього «приведення порядку оподаткування» (ПК/МК) матчило як процедурне. Chunk-етап робить early-stop (`if is_procedural: return`) і має **ВЛАСНИЙ** промпт `CHUNK1_PROMPT` — бордерлайн-правки класифікації додавати в **ОБИДВА** промпти (prompts.py FINAL + rag_engine CHUNK1), інакше вони не доходять до ранніх стопів.
- `w1.c1.rada.gov.ua` (pls/radan_gs09) — МЕРТВИЙ хост (NXDOMAIN з ~04.11.2026): голосування/календар тепер на `meeting.rada.gov.ua` (`work/vote/vot-{id}_skl9`, `work/main/daypYYYYMM`); старі `/pls/*` на itd редиректять на idsrv
- **rag-кеш без оцінки недійсний**: `rag_documents.content_hash` (get_stored_hash) може існувати, навіть якщо LLM упав і `risk_assessments` не створено — `process_bill` ігнорує stored_hash, поки немає жодного risk_assessment (інакше закон назавжди «Cache hit» і ніколи не аналізується; так застрягло 626 законів).
- One session = one logical step = one commit
- Before finishing: self-reflection — did I add dependencies/tables/scripts/APIs not in ARCHITECTURE.md?

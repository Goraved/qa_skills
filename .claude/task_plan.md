# Task: S1 «Збір» — raw-колектор DOU і Djinni RSS → Postgres (Neon) + cron
## Goal: якнайшвидше почати накопичувати історію вакансій QA (raw-first), ідемпотентно, з видимими збоями
## Status: DONE (залишились дії власника: секрет `DATABASE_URL` у GitHub + push)
Рішення власника: DOU+Djinni RSS запускаємо зараз як особисте дослідження (`approved_limited`). План: `.claude/plans/bi-corpus.md` (розділ 0c).

### Steps
- [x] 1 — `migrations/001_init.sql` застосовано в Neon (production): source_registry, source_queries, collection_runs, query_runs, listings, raw_items
- [x] 2 — `collector/feeds.py`: парсинг DOU/Djinni, external_id з посилання, content_hash без utm/guid/pubDate, defusedxml
- [x] 3 — `collector/http.py`: ≥3 с на хост на весь процес, 2 ретраї, 429 двічі = джерело пропущене; TLS через certifi
- [x] 4 — `collector/db.py` + `collector/run.py`: міграції, синхронізація конфігу, ingest, адаптивні зрізи, код виходу 1 при нездоровому запуску
- [x] 5 — тести `tests/collector` (15, зелені на Python 3.15, тимчасова схема Postgres); знайдено й виправлено баг подвійного рахунку `seen`
- [x] 6 — dry-run, потім run 1 у Neon: 585 переглянуто, 295 нових (DOU 152, Djinni 143), 28 запитів, ok
- [x] 7 — `.github/workflows/collect.yml` (cron 04:17/11:17/18:17 UTC, concurrency, workflow_dispatch), `collector-tests.yml`; старі воркфлоу виключають `collector`

### Notes
- DOU `guid` має змінну частину (`?<число>`), тому external_id беремо з посилання `/vacancies/<id>/`.
- User-Agent без контактів/імен (приватність); додати контакт — рішення власника.
- Середовище: uv оновлено 0.6.17 → 0.14.0, Python 3.15.3, `.venv` у корені (gitignore).
- Прогалини охоплення (насичені листки): `dou:exp=1-3+city:Київ`; решта насичених зрізів покрита дочірніми. DOU 152 проти ~186 за ручним підрахунком від 14.12 (не перевірено).
- Старі воркфлоу (Python 3.8, живий MySQL) не чіпали, окрім виключення `collector` з pytest і pylint.

### Results
Збір працює локально й готовий до розкладу. Не розгорнуто: секрет `DATABASE_URL` і push у GitHub — дії власника.

# Task: S2a «dou_list + djinni_list: повний список і метрики»
## Goal: DOU повний список (xhr-load, 180/180) і картки Djinni (перегляди, відгуки, $, домен, англійська) як спостереження
## Status: DONE

### Steps
- [x] 1 — міграція 004 (`vacancy_metric_observations`, `source_queries.kind`, coverage `partial`)
- [x] 2 — `http.request` (POST/заголовки), `lists.py`, config (kind/limit), run.py, `db.ingest_item`
- [x] 3 — 51 тест зелений (було 39), ruff чистий
- [x] 4 — живі прогони в Neon: DOU 180/180 (+27 нових), Djinni 158 (+15), усі зі спостереженням
- [x] 5 — план (2.7, 2.8, вимірювання S2a, нотатки), коміт

### Results
- Урок: перший живий прогін дав 403, бо Cookie не поверталася; тепер у заголовках POST і в тесті.
- 45% спостережень Djinni мають відгуки «за 30 днів» — зберігається `applications_window_days`.

### Not done / next
- Міграція `owner_decision`/`collection_method`, дата robota як `source_date_*`, редагування email/телефону (розділ 0f).
- Частота: списки Djinni зараз 3 рази на добу разом з усім (рівно 1 раз на добу було б достатньо; не оптимізовано).
- Перший запуск у GitHub Actions ще не робився (потрібен секрет і merge).

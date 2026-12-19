# Task: S4 «Деплой: legacy-гілка, GitHub Actions, Vercel, favicon»
## Goal: чиста основна лінія без старого коду, зелений CI, сайт, який можна розгорнути на Vercel без витоку сирих текстів
## Status: DONE (крім кроків власника)

### Steps
- [x] 1 — гілка `legacy` від master (109bd36), стару реалізацію прибрано з основної лінії
- [x] 2 — воркфлоу: видалено два на Python 3.8; `tests.yml` (ruff + pytest усієї теки tests), permissions, concurrency
- [x] 3 — Vercel: `app.py`, `requirements.txt`, `.python-version`, `public/` (статика, favicon), пароль, ліміт відповіді
- [x] 4 — favicon.ico (16/32/48) і favicon.svg
- [x] 5 — 164 тести, ruff, чисте середовище лише з requirements.txt проти живого Neon

### Owner steps (not done)
- Запушити гілку `legacy`: `git push origin legacy`.
- Vercel: змінні `DATABASE_URL` (Sensitive) і `UI_PASSWORD`; гілка master; секрет `DATABASE_URL` у GitHub для collect/health.

### Done
- uv + `pyproject.toml` + `uv.lock` (залежності зафіксовано, ruff налаштований у pyproject); `requirements.txt` для Vercel експортується з lock хуком `uv-export`; CI ставить залежності через `uv sync --locked`.
- Хуки pre-commit на кожен коміт (гілки, AST, ruff, djLint, тести на справжньому Postgres); CI перевіряє те саме.

- Сайт публічний без входу; повні тексти вакансій на Vercel не віддаються (2026-12-20). Наступне: роль Postgres лише на читання для сайту (P7.14).

### Not done / next
- Фаза 2 (P7 у плані): облік місця в Neon, політика зберігання, стиснення, індекси, кеш, паралельність, бекапи, стани інтерфейсу й посібник; починати з 7.1–7.2, бо база 36 МБ, а 59% — навички за версіями словника.
- Не розгорталось на самому Vercel (немає доступу до акаунта); перший деплой покаже cold start і розмір пакета.
- Стрімінг зроблено (див. S4 у плані); PDF будується в пам'яті, але його розмір не росте з даними.

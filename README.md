# QA Skills

A daily-collected corpus of QA/SDET vacancies from Ukrainian job sites, stored in Postgres (Neon), with a local analytics UI
and exports. Skills are found by a hand-maintained dictionary with a quoted piece of evidence for every match; no LLM is involved.

## Layout

| Path | What it is |
|---|---|
| `collector/` | Daily collection (DOU, Djinni, robota.ua), skill extraction, deduplication, health check. |
| `migrations/` | Plain SQL migrations applied by the collector. |
| `corpus_ui/` | Flask analytics UI: dashboard, analysis pages, CSV/ZIP export, PDF report. |
| `public/` | Static files (CSS, JS, favicon); Vercel serves this folder from its CDN. |
| `app.py` | Entrypoint for Vercel (`from corpus_ui.app import app`). |
| `.github/workflows/` | `tests` (every PR), `collect` (3 times a day), `health` (twice a day). |

## Run locally

```bash
uv sync && uv run pre-commit install   # .venv from uv.lock, then the git hooks
export DATABASE_URL=...            # a Postgres URL; never commit it
uv run python -m collector.run  # one collection pass
uv run python -m corpus_ui      # UI on http://127.0.0.1:5055
uv run python .pre-commit-scripts/run_tests.py   # starts a throwaway Postgres itself (needs initdb on PATH) or uses TEST_DATABASE_URL
```

Every commit runs the hooks in `.pre-commit-config.yaml`: no direct commit or push to `master`/`main`/`dev`, `uv.lock` in sync with `pyproject.toml` and `requirements.txt` (which Vercel reads) exported from it, Python AST check, ruff lint and format, djLint on the templates and the whole test suite on a real Postgres (it never skips). `--no-verify` is the emergency bypass.

Dependencies live in `pyproject.toml` and are locked in `uv.lock`: add one with `uv add <pkg>` (dev tools with `uv add --dev <pkg>`). The hook re-exports `requirements.txt` for Vercel; never edit it by hand.

## Deploy (Vercel)

Import the repository with the Flask preset and the repository root as the root directory. Set one environment variable,
`DATABASE_URL` (the Postgres URL, marked Sensitive), for Production and Preview.

The site is public and needs no login. It only reads the database, and it does not republish vacancy descriptions: there the
raw-version export has ids, hashes and times only and the skills export has no context column (run the app locally with your
own `DATABASE_URL` for both). Vacancy and skill pages still show a short context snippet (about 100 characters) next to a
found skill.
Pages are sent with `noindex`. Anything that would change data, such as a button that starts a collection, must come with
authorisation first. Preview deployments may still be behind Vercel's own Deployment Protection (a project setting).

CSV and ZIP exports are streamed from server-side database cursors, so their size is not limited by Vercel's 4.5 MB response cap.

## The previous version

The original Flask/MySQL site that counted skills on jobs.dou.ua is kept as it was in the `legacy` branch.

# QA Skills

A daily-collected corpus of QA/SDET vacancies from Ukrainian job sites, stored in Postgres (Neon), with a local analytics UI
and exports. Skills are found by a hand-maintained dictionary with a quoted piece of evidence for every match; no LLM is involved.

## Layout

| Path | What it is |
|---|---|
| `collector/` | Daily collection (DOU, Djinni, robota.ua, the open [ATS dataset](https://github.com/kalil0321/ats-scrapers)), skill extraction, deduplication, monthly market figures (`market.py`), health check. |
| `migrations/` | Plain SQL migrations applied by the collector. |
| `corpus_ui/` | Flask analytics UI: dashboard, analysis pages, CSV/ZIP export, PDF report. |
| `public/` | Static files (CSS, JS, icons, web app manifest, `sw.js` for offline use); Vercel serves this folder from its CDN. |
| `app.py` | Entrypoint for Vercel (`from corpus_ui.app import app`). |
| `.github/workflows/` | `tests` (every PR), `collect` (3 times a day), `health` (twice a day). |

Schedules run on GitHub Actions, from the default branch only: `collect` at 04:17, 11:17 and 18:17 UTC, `health` at 07:43
and 21:43 UTC. GitHub may start them hours late. In a public repository it also disables schedules after 60 days without
repository activity, which silences `health` too: commit at least that often, or re-enable both in the Actions tab.
Vercel cron is not used: a collection takes longer than a function may run, it would need a route that changes data on a
read-only public site, and a failed cron is not retried (the Hobby plan also allows only one run a day).

## Run locally

```bash
uv sync && uv run pre-commit install   # .venv from uv.lock, then the git hooks
export DATABASE_URL=...            # a Postgres URL; never commit it
uv run python -m collector.run  # one collection pass
uv run python -m collector.market          # monthly figures DOU and Djinni publish about the whole market; both pages show a rolling window
uv run python -m corpus_ui.ai_role         # how well the AI rules agree with the labelled vacancies
uv run python -m corpus_ui      # UI on http://127.0.0.1:5055
uv run python .pre-commit-scripts/run_tests.py   # starts a throwaway Postgres itself (needs initdb on PATH) or uses TEST_DATABASE_URL
```

Every commit runs the hooks in `.pre-commit-config.yaml`: no direct commit or push to `master`/`main`/`dev`, `uv.lock` in sync with `pyproject.toml` and `requirements.txt` (which Vercel reads) exported from it, Python AST check, ruff lint and format, djLint on the templates and the whole test suite on a real Postgres (it never skips). `--no-verify` is the emergency bypass.

Dependencies live in `pyproject.toml` and are locked in `uv.lock`: add one with `uv add <pkg>` (dev tools with `uv add --dev <pkg>`). The hook re-exports `requirements.txt` for Vercel; never edit it by hand.

## Space, backups and history

The database plan is small, so the space has its own tools. `DATABASE_URL` selects the database for each.

```bash
uv run python -m collector.storage                 # size, biggest tables, growth per day, days left
uv run python -m collector.backup dump DIR         # every table as gzip CSV plus a manifest with checksums
uv run python -m collector.backup verify DIR       # the files still match the manifest
uv run python -m collector.backup restore DIR --url URL   # into an empty database; compares every table
uv run python -m collector.retention               # what could be removed (changes nothing)
uv run python -m collector.retention --apply --backup DIR # remove it, only if DIR holds exactly those rows
```

Retention removes only what can be recomputed or repeats itself: skill rows of dictionary versions older than the last two
(totals are kept), match runs older than the last three, and all but the last metric observation of a day after 30 days.
Raw texts and listings stay. A backup holds full vacancy texts: keep it private. The limit is read from `DB_SIZE_LIMIT_MB`
(default 1024, the Neon free plan's 1 GB per project). The collect run and `health` fail when the database is at 85% of it.

After collection `python -m corpus_ui.snapshot` stores the prepared corpus, so the site does not rebuild it on a cold start.

## Deploy (Vercel)

Import the repository with the Flask preset and the repository root as the root directory. Set one environment variable,
`DATABASE_URL` (the Postgres URL, marked Sensitive), for Production and Preview. Use a login that can only read: run
`scripts/readonly_role.sql` once as the database owner and put that role's URL into Vercel; the collector keeps the owner's.
`vercel.json` runs the function in Frankfurt (`fra1`), next to a Neon database in that region; change both together.

The site is public and needs no login. It has no route that changes data, it only reads the database, and it does not republish vacancy descriptions: there the
raw-version export has ids, hashes and times only and the skills export has no context column (run the app locally with your
own `DATABASE_URL` for both). Vacancy and skill pages still show a short context snippet (about 100 characters) next to a
found skill.
Pages are sent with `noindex`. Anything that would change data, such as a button that starts a collection, must come with
authorisation first. Preview deployments may still be behind Vercel's own Deployment Protection (a project setting).

CSV and ZIP exports are streamed from server-side database cursors, so their size is not limited by Vercel's 4.5 MB response cap.

## The previous version

The original Flask/MySQL site that counted skills on jobs.dou.ua is kept as it was in the `legacy` branch.

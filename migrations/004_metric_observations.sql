-- List pages (DOU xhr-load, Djinni job cards) add per-run observations without touching listing text.
alter table source_queries add column kind text not null default 'feed';

alter table query_runs drop constraint query_runs_coverage_status_check;
alter table query_runs add constraint query_runs_coverage_status_check
    check (coverage_status in ('complete','saturated','partial','failed','unknown'));

create table vacancy_metric_observations (
    id                   bigserial primary key,
    source               text   not null,
    external_id          text   not null,
    run_id               bigint not null references collection_runs(run_id),
    query_id             text   not null references source_queries(query_id),
    observed_at          timestamptz not null default now(),
    views_raw            text,
    views                integer,
    applications_raw     text,
    applications         integer,
    applications_window_days smallint,  -- 30 when the card shows 'N відгуків за 30 днів'; NULL = plain count. Compare deltas only within one window
    salary_level         smallint,   -- Djinni $..$$$$: ordinal platform indicator, not an amount
    source_updated_raw   text,       -- tooltip timestamp as shown; time zone not verified
    source_updated_label text,
    payload              jsonb not null,
    foreign key (source, external_id) references listings(source, external_id),
    unique (run_id, source, external_id)
);
create index vacancy_metric_observations_listing on vacancy_metric_observations(source, external_id, observed_at);

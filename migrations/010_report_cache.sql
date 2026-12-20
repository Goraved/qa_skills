-- P7.7: the prepared corpus, written by the collect job and only read by the site. One row, replaced each time.
create table report_cache (
    key         text primary key,
    fingerprint text not null,
    created_at  timestamptz not null default now(),
    body        bytea not null
);

-- S1: raw-first storage for the daily vacancy corpus. Postgres only.
-- Append-only history lives in raw_items; listings is the current state of each posting.

create table source_registry (
    source             text primary key,
    host               text not null,
    permission_status  text not null check (permission_status in
                         ('approved','approved_limited','pending_review','prohibited','unknown')),
    rate_limit_seconds integer not null default 3,
    notes              text
);

create table source_queries (
    query_id            text primary key,
    source              text not null references source_registry(source),
    url                 text not null,
    parent_query_id     text references source_queries(query_id),
    expected_limit      integer,
    pagination_verified boolean not null default false,
    enabled             boolean not null default true,
    last_verified_at    timestamptz
);

create table collection_runs (
    run_id        bigserial primary key,
    started_at    timestamptz not null default now(),
    finished_at   timestamptz,
    status        text not null default 'running' check (status in ('running','ok','failed')),
    trigger       text,
    items_seen    integer not null default 0,
    items_new     integer not null default 0,
    items_changed integer not null default 0,
    error         text
);

create table query_runs (
    id              bigserial primary key,
    run_id          bigint not null references collection_runs(run_id),
    query_id        text not null references source_queries(query_id),
    requested_at    timestamptz not null default now(),
    http_status     integer,
    response_count  integer,
    source_limit    integer,
    is_saturated    boolean,
    coverage_status text not null default 'unknown'
                    check (coverage_status in ('complete','saturated','failed','unknown')),
    error           text
);
create index on query_runs (query_id, requested_at desc);

create table listings (
    source                  text not null references source_registry(source),
    external_id             text not null,
    url                     text not null,
    title                   text,
    company_slug            text,
    published_at            timestamptz,
    first_seen_at           timestamptz not null default now(),
    last_seen_at            timestamptz not null default now(),
    last_content_changed_at timestamptz not null default now(),
    current_hash            text not null,
    first_query_id          text references source_queries(query_id),
    primary key (source, external_id)
);
create index on listings (last_seen_at);

create table raw_items (
    id               bigserial primary key,
    source           text not null,
    external_id      text not null,
    run_id           bigint references collection_runs(run_id),
    query_id         text references source_queries(query_id),
    fetched_at       timestamptz not null default now(),
    raw_payload_hash text not null,
    content_hash     text not null,
    payload          text not null,
    foreign key (source, external_id) references listings(source, external_id) deferrable initially deferred,
    unique (source, external_id, content_hash)
);

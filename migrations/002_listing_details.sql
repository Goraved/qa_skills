-- Structured data from a vacancy's own page (schema.org JobPosting JSON-LD), fetched once per content version.
-- json_ld is NULL when the page was fetched but has no JobPosting block: unknown, not empty.
create table listing_details (
    id               bigserial primary key,
    source           text not null,
    external_id      text not null,
    run_id           bigint references collection_runs(run_id),
    fetched_at       timestamptz not null default now(),
    for_content_hash text not null,
    http_status      integer,
    json_ld          jsonb,
    foreign key (source, external_id) references listings(source, external_id),
    unique (source, external_id, for_content_hash)
);

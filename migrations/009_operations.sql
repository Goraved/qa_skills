-- P7.1: one size measurement per day, so growth and the days left can be forecast.
create table storage_stats (
    day         date primary key,
    measured_at timestamptz not null default now(),
    db_bytes    bigint not null,
    tables      jsonb  not null
);

-- P7.2: what is left of an old dictionary version after its rows are removed.
create table skill_version_summary (
    dict_version text not null,
    skill_id     integer not null,
    listings     integer not null,
    mentions     integer not null,
    primary key (dict_version, skill_id)
);

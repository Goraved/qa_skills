-- Deduplication: every run of the algorithm stores a COMPLETE partition of the listings (append-only), with the pair
-- decisions as evidence. Listings are never deleted or merged in place; a "group" is a canonical_posting_group, not a proven
-- requisition (plan 0f).
create table vacancy_match_runs (
    match_run_id      bigserial primary key,
    algorithm_version text   not null,
    created_at        timestamptz not null default now(),
    params            jsonb  not null,
    listing_count     integer not null,
    group_count       integer not null
);

create table vacancy_match_groups (
    match_run_id bigint  not null references vacancy_match_runs(match_run_id),
    group_id     integer not null,
    source       text    not null,
    external_id  text    not null,
    primary key (match_run_id, source, external_id),
    foreign key (source, external_id) references listings(source, external_id)
);
create index vacancy_match_groups_group on vacancy_match_groups(match_run_id, group_id);

create table vacancy_match_decisions (
    match_run_id bigint not null references vacancy_match_runs(match_run_id),
    a_source text not null, a_external_id text not null,
    b_source text not null, b_external_id text not null,
    link_type text not null check (link_type in
        ('cross_source_duplicate', 'same_source_repost', 'same_company_similar_role')),
    decision  text not null check (decision in ('merged', 'vetoed', 'candidate', 'blocked_by_cluster')),
    reason    text not null,
    scores    jsonb not null,
    primary key (match_run_id, a_source, a_external_id, b_source, b_external_id)
);

-- Human verdicts, read by every run: 'different' is an absolute veto, 'same' forces the pair.
create table vacancy_match_overrides (
    a_source text not null, a_external_id text not null,
    b_source text not null, b_external_id text not null,
    verdict text not null check (verdict in ('same', 'different')),
    reason  text not null,
    created_at timestamptz not null default now(),
    primary key (a_source, a_external_id, b_source, b_external_id)
);

create view vacancy_match_latest as
select * from vacancy_match_runs order by match_run_id desc limit 1;

-- One row per group of the latest run: how many publications, on which sources, when seen.
create view canonical_posting_groups_current as
select g.group_id,
       count(*)                                     as listings,
       count(distinct l.source)                     as sources,
       array_agg(distinct l.source order by l.source) as source_list,
       min(l.first_seen_at)                         as first_seen_at,
       max(l.last_seen_at)                          as last_seen_at,
       min(l.title)                                 as sample_title
from vacancy_match_groups g
join listings l on l.source = g.source and l.external_id = g.external_id
where g.match_run_id = (select match_run_id from vacancy_match_latest)
group by g.group_id;

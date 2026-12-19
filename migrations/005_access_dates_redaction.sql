-- Plan 0f: access status split in three, robota date kept as observed, redaction metadata.

-- 1. permission_status = what the source confirmed; owner_decision = who accepted the risk; method per query.
alter table source_registry drop constraint source_registry_permission_status_check;
update source_registry set permission_status = case source when 'dou' then 'limited' else 'unknown' end
 where permission_status in ('approved_limited', 'approved', 'pending_review');
alter table source_registry add constraint source_registry_permission_status_check
    check (permission_status in ('confirmed','limited','unknown','prohibited'));
alter table source_registry add column owner_decision text not null default 'pending'
    check (owner_decision in ('accepted_risk','approved_by_source','declined','pending'));
-- every source registered so far was switched on by the owner's decision of 2026-12-19
update source_registry set owner_decision = 'accepted_risk';

alter table source_queries add column collection_method text not null default 'rss'
    check (collection_method in ('rss','documented_api','undocumented_endpoint','public_html','licensed_dataset'));
update source_queries set collection_method = case
    when kind = 'dou_list' then 'undocumented_endpoint'
    when kind = 'djinni_list' then 'public_html'
    when source = 'robota' then 'documented_api'
    else 'rss' end;

-- 2. A date whose meaning and time zone are unknown is not a published_at (robota.ua `date`).
alter table listings add column source_date_raw text;
alter table listings add column source_date_value timestamp;      -- no time zone on purpose
alter table listings add column source_date_semantics text;       -- 'unknown' until verified
alter table listings add column source_timezone text;
update listings l set source_date_raw = r.d, source_date_value = r.d::timestamp, source_date_semantics = 'unknown',
                      published_at = null
  from (select distinct on (external_id) external_id, payload::jsonb->>'date' as d
          from raw_items where source = 'robota' order by external_id, id desc) r
 where l.source = 'robota' and l.external_id = r.external_id and r.d is not null;

-- 3. Texts are stored without email/phone; raw_payload_hash still covers the original.
alter table raw_items add column redaction_version smallint;
alter table raw_items add column redaction_count integer;
alter table listing_details add column redaction_version smallint;
alter table listing_details add column redaction_count integer;

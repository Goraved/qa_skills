-- P7.3: one row per found skill used to repeat source, id, a 64-character content hash and the dictionary version.
-- It now points at its analysis row. Old names stay as views, so every reader (export, pages) is unchanged.
alter table vacancy_text_analysis add column analysis_id serial;
alter table vacancy_text_analysis add constraint vacancy_text_analysis_analysis_id_key unique (analysis_id);

create table skill_hits (
    analysis_id integer  not null references vacancy_text_analysis(analysis_id) on delete cascade,
    skill_id    smallint not null references skills(skill_id),
    section     text     not null,
    mentions    smallint not null,
    char_start  integer  not null,
    evidence    text     not null,
    primary key (analysis_id, skill_id, section)
);

insert into skill_hits
select a.analysis_id, v.skill_id, v.section, least(v.mentions, 32767), v.char_start, v.evidence
  from vacancy_skills v join vacancy_text_analysis a using (source, external_id, content_hash, dict_version);

-- the whole migration is one transaction: a lost row aborts it and nothing changes
do $$
begin
    if (select count(*) from skill_hits) <> (select count(*) from vacancy_skills) then
        raise exception 'skill_hits would lose rows: % of %', (select count(*) from skill_hits), (select count(*) from vacancy_skills);
    end if;
end $$;

drop view vacancy_skills_current;
drop table vacancy_skills;

create view vacancy_skills as
select a.source, a.external_id, a.content_hash, a.dict_version, h.skill_id::integer as skill_id, h.section,
       h.mentions::integer as mentions, h.evidence, h.char_start
  from skill_hits h join vacancy_text_analysis a using (analysis_id);

create view vacancy_skills_current as
select vs.* from vacancy_skills vs
 where vs.dict_version = (select dict_version from skill_dictionary_versions order by loaded_at desc limit 1);

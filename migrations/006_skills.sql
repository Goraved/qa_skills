-- Skill dictionary (source of truth: collector/skills.yaml) and per-listing-version extraction results.
create table skill_dictionary_versions (
    dict_version text primary key,
    loaded_at    timestamptz not null default now(),
    skill_count  integer not null
);

create table skills (
    skill_id serial primary key,
    name     text not null unique,
    category text not null,
    aliases  jsonb not null,
    active   boolean not null default true  -- false when a skill was removed from the dictionary file
);

-- One row per (listing version, dictionary version, skill, section of the text). Re-analysis appends a new dict_version.
create table vacancy_skills (
    source       text   not null,
    external_id  text   not null,
    content_hash text   not null,
    dict_version text   not null references skill_dictionary_versions(dict_version),
    skill_id     integer not null references skills(skill_id),
    section      text   not null,   -- title | requirements | nice_to_have | responsibilities | offer | company | unknown (heuristic)
    mentions     integer not null,
    evidence     text   not null,   -- text around the first mention in that section
    char_start   integer not null,
    primary key (source, external_id, content_hash, dict_version, skill_id, section),
    foreign key (source, external_id) references listings(source, external_id)
);
create index vacancy_skills_skill on vacancy_skills(skill_id);

-- Which listing versions were analysed with which dictionary: "no skills found" differs from "not analysed".
create table vacancy_text_analysis (
    source       text   not null,
    external_id  text   not null,
    content_hash text   not null,
    dict_version text   not null references skill_dictionary_versions(dict_version),
    text_source  text   not null,   -- detail (full page/API text) | feed | snippet (truncated search snippet)
    text_chars   integer not null,
    skills_found integer not null,
    analyzed_at  timestamptz not null default now(),
    primary key (source, external_id, content_hash, dict_version),
    foreign key (source, external_id) references listings(source, external_id)
);

create view vacancy_skills_current as
select vs.* from vacancy_skills vs
 where vs.dict_version = (select dict_version from skill_dictionary_versions order by loaded_at desc limit 1);

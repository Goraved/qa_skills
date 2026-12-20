-- A login for the public site that can only read. Run once as the database owner (Neon SQL editor), with your own
-- long random password, then put this role's pooled connection string into Vercel as DATABASE_URL.
-- The collector keeps using the owner's string (GitHub secret).
create role qa_skills_ro login password 'REPLACE_WITH_A_LONG_RANDOM_PASSWORD';
grant usage on schema public to qa_skills_ro;
grant select on all tables in schema public to qa_skills_ro;
-- tables that later migrations create (run by the same owner) are readable too
alter default privileges in schema public grant select on tables to qa_skills_ro;
alter role qa_skills_ro set default_transaction_read_only = on;
alter role qa_skills_ro set statement_timeout = '30s';

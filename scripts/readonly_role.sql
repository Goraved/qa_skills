-- A login for the public site that can only read. Run once as the database owner. The role has no password, so nobody
-- can log in with it until you set one: in the Neon console use Roles -> "Reset password" (it generates a strong one).
-- Never write it into this file, and avoid the SQL editor for it, which keeps a query history.
-- Then put this role's pooled connection string into Vercel as DATABASE_URL and redeploy.
-- The collector keeps using the owner's string (GitHub secret).
create role qa_skills_ro login;
grant usage on schema public to qa_skills_ro;
grant select on all tables in schema public to qa_skills_ro;
-- tables that later migrations create (run by the same owner) are readable too
alter default privileges in schema public grant select on tables to qa_skills_ro;
alter role qa_skills_ro set default_transaction_read_only = on;
alter role qa_skills_ro set statement_timeout = '30s';

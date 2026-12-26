-- Figures the job sites publish about the whole market (DOU Trends, Djinni salaries), by category and slice.
-- Their pages show a rolling window (36 and 12 months), so a month that left it survives only here.

create table market_series (
    source      text not null references source_registry(source),
    category    text not null,             -- the site's own name of the category; '' = the whole market
    slice       text not null default '',  -- '' = all, otherwise the filter used: exp=0-1, company_type=deftech
    metric      text not null,             -- names in collector/market.py; the *_now metrics are a daily snapshot
    period      date not null,             -- first day of the month, or the day of a *_now snapshot (UTC)
    value       numeric not null,
    observed_at timestamptz not null default now(),
    primary key (source, category, slice, metric, period)
);

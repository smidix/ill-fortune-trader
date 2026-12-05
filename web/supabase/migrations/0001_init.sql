-- Trading journal schema. Only the Next.js server talks to these tables (with the service role key),
-- so RLS is enabled with NO policies: anon/authenticated keys get no access at all.

create table if not exists accounts (
  login        bigint primary key,
  server       text not null,
  currency     text not null default 'USD',
  is_demo      boolean not null,
  updated_at   timestamptz not null default now()
);

create table if not exists trades (
  account_login bigint not null references accounts(login) on delete cascade,
  position_id   bigint not null,
  symbol        text not null,
  side          text not null check (side in ('buy','sell')),
  volume        numeric(12,2) not null,
  open_time     timestamptz not null,
  close_time    timestamptz not null,
  open_price    numeric(18,5) not null,
  close_price   numeric(18,5) not null,
  gross_profit  numeric(14,2) not null,
  costs         numeric(14,2) not null default 0,
  net_profit    numeric(14,2) not null,
  synced_at     timestamptz not null default now(),
  primary key (account_login, position_id)
);
create index if not exists trades_close_time on trades(account_login, close_time desc);

create table if not exists journal_entries (
  account_login bigint not null references accounts(login) on delete cascade,
  position_id   bigint not null,
  setup         text not null default '',
  emotion       smallint check (emotion between 1 and 5),
  rule_breaks   text[] not null default '{}',
  notes         text not null default '',
  updated_at    timestamptz not null default now(),
  primary key (account_login, position_id)
);

create table if not exists daily_stats (
  account_login  bigint not null references accounts(login) on delete cascade,
  day            date not null,
  start_equity   numeric(14,2) not null,
  min_pnl        numeric(14,2) not null default 0,
  max_pnl        numeric(14,2) not null default 0,
  locked         boolean not null default false,
  lock_reason    text,
  target_reached boolean not null default false,
  primary key (account_login, day)
);

create table if not exists rule_events (
  account_login bigint not null references accounts(login) on delete cascade,
  bridge_id     bigint not null,
  ts            timestamptz not null,
  day           date not null,
  kind          text not null,
  code          text not null,
  message       text not null,
  payload       jsonb,
  primary key (account_login, bridge_id)
);
create index if not exists rule_events_ts on rule_events(account_login, ts desc);

alter table accounts        enable row level security;
alter table trades          enable row level security;
alter table journal_entries enable row level security;
alter table daily_stats     enable row level security;
alter table rule_events     enable row level security;

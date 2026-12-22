import os, psycopg

SCHEMA = """
create table if not exists signals (
  id bigserial primary key,
  created_at timestamptz default now(),
  symbol text not null, timeframe text not null, code text not null, side text not null,
  boring_high double precision, boring_low double precision,
  limit_price double precision, sl double precision, tp double precision,
  base_ts bigint not null, status text not null default 'detected',
  order_id text, note text,
  unique (symbol, timeframe, base_ts)
);
create table if not exists rejections (
  id bigserial primary key,
  created_at timestamptz default now(),
  symbol text not null, timeframe text not null,
  legin_ts bigint not null, end_ts bigint not null,
  boring_count int, legout_count int,
  tr_legin double precision, atr_legin double precision, reason text not null,
  unique (symbol, timeframe, legin_ts)
);
alter table signals add column if not exists position_id text;
alter table signals add column if not exists fill_price double precision;
alter table signals add column if not exists filled_at timestamptz;
alter table signals add column if not exists exit_price double precision;
alter table signals add column if not exists exit_at timestamptz;
alter table signals add column if not exists exit_reason text;
alter table signals add column if not exists pnl double precision;
alter table signals add column if not exists exit_deals text not null default '';
create index if not exists signals_created_at on signals (created_at desc);
create index if not exists rejections_created_at on rejections (created_at desc);
create table if not exists positions (
  position_id text primary key, symbol text not null, side text not null, lots double precision,
  entry double precision, sl double precision, tp double precision,
  current_price double precision, pnl double precision, swap double precision, commission double precision,
  label text, comment text, opened_at timestamptz, updated_at timestamptz default now()
);
create table if not exists heartbeat (
  id int primary key default 1, updated_at timestamptz default now(),
  connected boolean, env text, account_id text, detail text
);
"""

def conn():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)

HISTORY_DAYS = 30   # shown in the dashboard
PRUNE_DAYS = 35     # failed setups older than this are deleted; trades (signals) are never deleted

def init():
    with conn() as c:
        c.execute("select pg_advisory_lock(7411)")  # api and engine start together
        try:
            c.execute(SCHEMA)
        finally:
            c.execute("select pg_advisory_unlock(7411)")

def prune():
    with conn() as c:
        return c.execute("delete from rejections where created_at < now() - make_interval(days => %s)", (PRUNE_DAYS,)).rowcount

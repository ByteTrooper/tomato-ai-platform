
create extension if not exists vector;

create table if not exists teams (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  rpm int not null default 120,
  budget_inr numeric(12,2) not null default 500,
  monthly_tokens int not null default 5000000,
  blocked_topics text[] not null default '{}',
  policy text not null default 'cheapest',
  created_at timestamptz not null default now()
);

create table if not exists api_keys (
  id uuid primary key default gen_random_uuid(),
  team_id uuid not null references teams(id) on delete cascade,
  key_hash text not null unique,
  key_prefix text not null,
  label text not null default 'default',
  revoked bool not null default false,
  created_at timestamptz not null default now()
);
create index if not exists api_keys_team_idx on api_keys(team_id);

create table if not exists spend_ledger (
  id bigserial primary key,
  team_id uuid not null references teams(id) on delete cascade,
  key_id uuid references api_keys(id) on delete set null,
  request_id text not null,
  provider text not null,
  model text not null,
  prompt_tokens int not null default 0,
  completion_tokens int not null default 0,
  cost_inr numeric(12,6) not null default 0,
  usage_estimated bool not null default false,
  cache_hit bool not null default false,
  created_at timestamptz not null default now()
);
create index if not exists spend_team_time_idx on spend_ledger(team_id, created_at desc);

create table if not exists traces (
  id bigserial primary key,
  request_id text not null,
  team_id uuid not null references teams(id) on delete cascade,
  route_policy text,
  provider text,
  model text,
  attempts int not null default 0,
  fallback_used bool not null default false,
  cache_hit bool not null default false,
  status text not null,
  http_status int,
  latency_ms int,
  upstream_ms int,
  prompt_tokens int default 0,
  completion_tokens int default 0,
  cost_inr numeric(12,6) default 0,
  guardrails jsonb not null default '{}'::jsonb,
  error text,
  created_at timestamptz not null default now()
);
create index if not exists traces_team_time_idx on traces(team_id, created_at desc);
create index if not exists traces_time_idx on traces(created_at desc);

create table if not exists prompts (
  id uuid primary key default gen_random_uuid(),
  team_id uuid references teams(id) on delete cascade,
  name text not null,
  description text default '',
  created_at timestamptz not null default now(),
  unique (team_id, name)
);

create table if not exists prompt_versions (
  id uuid primary key default gen_random_uuid(),
  prompt_id uuid not null references prompts(id) on delete cascade,
  version int not null,
  template text not null,
  variables text[] not null default '{}',
  status text not null default 'draft',
  created_at timestamptz not null default now(),
  unique (prompt_id, version)
);

create table if not exists eval_datasets (
  id uuid primary key default gen_random_uuid(),
  name text not null unique,
  created_at timestamptz not null default now()
);

create table if not exists eval_cases (
  id uuid primary key default gen_random_uuid(),
  dataset_id uuid not null references eval_datasets(id) on delete cascade,
  input text not null,
  expected text not null default '',
  created_at timestamptz not null default now()
);

create table if not exists eval_runs (
  id uuid primary key default gen_random_uuid(),
  dataset_id uuid not null references eval_datasets(id) on delete cascade,
  prompt_id uuid references prompts(id) on delete set null,
  version_a int,
  version_b int,
  models text[] not null default '{}',
  status text not null default 'queued',
  summary jsonb not null default '{}'::jsonb,
  error text,
  created_at timestamptz not null default now(),
  finished_at timestamptz
);

create table if not exists eval_results (
  id bigserial primary key,
  run_id uuid not null references eval_runs(id) on delete cascade,
  variant text not null,
  model text not null,
  case_id uuid,
  output text,
  score numeric(5,3),
  latency_ms int,
  cost_inr numeric(12,6),
  created_at timestamptz not null default now()
);

create table if not exists cache_entries (
  id bigserial primary key,
  team_id uuid not null references teams(id) on delete cascade,
  prompt_key text not null,
  query_text text not null,
  embedding vector(768) not null,
  response jsonb not null,
  provider text,
  model text,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null
);
create index if not exists cache_team_idx on cache_entries(team_id, expires_at);

create table if not exists eval_metrics (
  id bigserial primary key,
  run_id uuid not null references eval_runs(id) on delete cascade,
  variant text not null,
  model text not null,
  metric text not null,
  value numeric(14,4) not null,
  source_path text not null,
  computed_at timestamptz not null default now()
);
create index if not exists eval_metrics_run_idx on eval_metrics(run_id);

-- Per-phase timings for the hot path, milliseconds. The point is that gateway
-- overhead can be explained (auth, budget, cache, spend write) instead of guessed
-- at: the README quotes these numbers.
alter table traces add column if not exists timings jsonb not null default '{}'::jsonb;

-- Shadow traffic: a copy of a live request sent to a candidate model, with the
-- comparison kept so a decision to switch models can be argued with numbers.
create table if not exists shadow_results (
  id bigserial primary key,
  request_id text not null,
  team_id uuid not null references teams(id) on delete cascade,
  primary_provider text,
  primary_model text,
  primary_text text,
  primary_ms int,
  shadow_provider text,
  shadow_model text,
  shadow_text text,
  shadow_ms int,
  similarity numeric(5,3),
  status text not null default 'ok',
  error text,
  created_at timestamptz not null default now()
);
create index if not exists shadow_team_time_idx on shadow_results(team_id, created_at desc);

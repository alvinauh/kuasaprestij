-- Admin-assigned zone (e.g. Pantai Barat, Kudat) per school name, for the de-identified KSTI zone view.
create table if not exists public.school_zones (
  school     text primary key,
  zone       text not null,
  updated_at timestamptz not null default now()
);
alter table public.school_zones enable row level security;  -- backend (service key) only

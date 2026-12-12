-- When a student was first flagged for a topic (acted-on time is derived from assigned_tasks).
create table if not exists public.triage_alerts (
  student_id       uuid not null,
  topic            text not null,
  first_flagged_at timestamptz not null default now(),
  primary key (student_id, topic)
);
-- Champions certified by a master trainer (admin sets it; the badge in the app is volume-only).
create table if not exists public.champion_certifications (
  user_id      uuid primary key,
  certified_by uuid not null,
  certified_at timestamptz not null default now(),
  agreement_pct int check (agreement_pct between 0 and 100)
);
alter table public.triage_alerts enable row level security;
alter table public.champion_certifications enable row level security;

-- Defence in depth: these tables are backend-only. RLS already denies; also drop the default grants.
revoke all on public.question_reviews, public.school_zones, public.triage_alerts, public.champion_certifications
  from anon, authenticated;

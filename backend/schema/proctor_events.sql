-- 2026-10-31 — SPM Exam mode proctoring log (browser-side integrity signals).
-- Written only by the FastAPI backend (service_role); RLS on, no anon/authenticated access.
create table if not exists public.proctor_events (
  id          bigint generated always as identity primary key,
  student_id  uuid        not null,
  attempt_id  text        not null,           -- one per entry into proctored SPM Exam mode
  event       text        not null,
  subject     text,
  detail      jsonb,
  client_ts   timestamptz,
  created_at  timestamptz not null default now()
);
create index if not exists proctor_events_student_idx on public.proctor_events (student_id, created_at desc);
create index if not exists proctor_events_attempt_idx on public.proctor_events (attempt_id);
alter table public.proctor_events enable row level security;
revoke all on public.proctor_events from anon, authenticated;

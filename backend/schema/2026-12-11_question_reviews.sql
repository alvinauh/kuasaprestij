-- Teacher review queue: append-only log of approve / fix / reject on cached bank questions.
-- Written only by the backend (service key); no client policies.
create table if not exists public.question_reviews (
  id          uuid primary key default gen_random_uuid(),
  anchor_id   uuid not null references public.topic_anchors(id) on delete cascade,
  q_hash      text not null,            -- hash of question text + correct answer, before the edit
  reviewer_id uuid not null,
  action      text not null check (action in ('approve','fix','reject')),
  reason      text,
  before      jsonb,
  after       jsonb,
  created_at  timestamptz not null default now()
);
create index if not exists question_reviews_reviewer_idx on public.question_reviews (reviewer_id, created_at desc);
create index if not exists question_reviews_anchor_idx on public.question_reviews (anchor_id);
alter table public.question_reviews enable row level security;

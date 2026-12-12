# Supabase → self-hosted on GCE (migration log)

Goal: move the primary DB (Supabase project `opavfcpsxnntjylipbwl`) to self-hosted Supabase on a GCE VM,
then pause (later delete) the Supabase project. Reason: Supabase quota exceeded; no real users yet.
Log is updated and committed after every stage.

## Decisions
- Self-hosted Supabase (docker-compose), not Cloud SQL: app needs Auth + Realtime (arena/classroom), not just Postgres.
- VPS rejected as host: disk 98% full, RAM tight, shared with thesissifu.
- DB is small (298 MB; `syllabus_embeddings` 263 MB), 78 auth users (test accounts), Storage 53 MB / 475 objects.
- Source for restore = `pg_dump` from live Supabase (the Cloud SQL mirror has rows only: stub auth, no RLS/Realtime).
- Likely cause of overage: nightly Supabase→Cloud SQL syncs (~300 MB/night). Schedulers
  `kuasaprestij-nightly-sync` and `kuasaprestij-moeagentic-sync` — **pause pending user action** (auto-mode denied it).

## Stages
### Stage 1 — VM provisioned (2026-11-12) ✅
- Project `prestij-alvin-spmexamsupport`, zone `asia-southeast1-b`.
- VM `skor-supabase`: e2-standard-2 (2 vCPU / 8 GB), 40 GB pd-ssd, Ubuntu 24.04, subnet `kuasaprestij-vpc`, internal 10.148.0.2.
- Static IP `skor-supabase-ip` = 34.124.255.181.
- Firewall (tag `skor-supabase`): `skor-allow-web` tcp 80/443 from anywhere; `skor-allow-iap-ssh` tcp 22 from IAP range only.
- Startup script installs docker, docker compose, postgresql-client (not yet verified).
- Next: verify docker installed (SSH via `gcloud compute ssh --tunnel-through-iap`), deploy Supabase compose.

### Stage 2 — self-hosted Supabase up (2026-11-12) ✅
- Source project is Postgres **17.6** (ext: vector 0.8.0, pgcrypto, uuid-ossp, supabase_vault, pg_stat_statements) -> same-major restore into stack default `supabase/postgres:17.6.1.136`.
- Stack = current official self-host layout (`github.com/supabase/supabase/docker`, gateway = **envoy** on :8000), at `~/supabase/project` on the VM.
- 11 containers healthy: db, auth, rest, realtime, storage, studio, meta, pooler(supavisor), imgproxy, edge-functions, envoy.
- Secrets (POSTGRES_PASSWORD, JWT_SECRET, legacy symmetric ANON_KEY/SERVICE_ROLE_KEY) generated on the VM into `~/supabase/project/.env` (chmod 600). **Never committed / never printed.**
- URLs are TEMPORARY: `SUPABASE_PUBLIC_URL`/`API_EXTERNAL_URL` = `http://34.124.255.181:8000`, `SITE_URL` = `https://skor.space`. Port 8000 is NOT open in the firewall yet.
- Smoke test on VM: auth health 200, realtime ping 200, storage 200, rest root 403 (expected for anon on root).
- Scheduler state: `kuasaprestij-nightly-sync` and `kuasaprestij-moeagentic-sync` both PAUSED (moeagentic paused 2026-11-13; it had still been running nightly).
- TODO before cutover: pick public hostname + TLS (needs DNS control), then set the three URLs and `docker compose up -d`.
- Next: Stage 3 — dump from Supabase, restore into this db.
### Stage 3 — dump/restore (2026-11-13) ✅
- Dumped with `supabase db dump --linked` (CLI + SUPABASE_ACCESS_TOKEN, temp login role) — **no DB password needed**; direct/pooler password auth was never required.
- `schema.sql` (49 tables, Realtime publication incl.) and `data_public.sql` (360 MB; also contains auth + storage rows) copied to the VM over IAP and restored with psql inside `supabase-db`.
- Errors: 53 × `role "fiza" does not exist` (ownership/grants, harmless), 2 × permission denied on internal storage vector tables (unused).
- Verified row counts source == target: auth.users 78, storage.objects 475, syllabus_embeddings 28705, profiles 77.
- Caveat: storage.objects rows are restored but the **files are not** (Stage 4). Auth users keep old password hashes but need the new JWT secret (sessions invalidated).
- Dump files remain in the session scratchpad and `~/` on the VM — delete after cutover (contain user data).
### Stage 4 — copy Storage objects, set Auth URLs, re-sign keys (pending)
### Stage 5 — repoint VPS .env, Cloud Run secrets, rebuild frontend, verify (pending)
### Stage 6 — pause Supabase project; remove syncs/postgrest/proxy; resize or drop `kuasaprestij-dr` (pending)

## RESUME HERE (as of 2026-11-13)
Stages 1-3 done. Next is Stage 4. Blocked on one user decision:
1. **Hostname + TLS.** Proposed `db.skor.space` -> A record to 34.124.255.181 (user must add; `skor.space` DNS control unconfirmed). Then on the VM: set `SUPABASE_PUBLIC_URL` / `API_EXTERNAL_URL` / `SITE_URL` in `~/supabase/project/.env`, add TLS (Caddy or envoy cert), open the port in firewall, `docker compose up -d`.
2. **Copy Storage files** (475 objects, ~53 MB): rows already restored, files not. Download from old project (service key / Storage API) and upload to the new storage API.
3. **Auth:** restore worked (78 users); sessions invalidated by the new JWT secret. Update Auth URLs / redirect list; re-sign keys for the frontend.
4. Then Stages 5 and 6 (repoint VPS .env, Cloud Run secrets, rebuild frontend via `deploy/frontend_build.sh`; pause old project).
- Tools: `gcloud compute ssh skor-supabase --tunnel-through-iap --zone asia-southeast1-b --project prestij-alvin-spmexamsupport`; source dumps via `supabase db dump --linked` (access token in `.env`, no DB password needed).
- Dump files (contain user data) are in `~/` on the VM and the session scratchpad: delete after cutover.
- Do NOT re-enable the Cloud Scheduler syncs; both are paused deliberately.

## Open items
- Rotate Cloud SQL password (plaintext in `CLOUDSQL_MIRROR_NOTES.md`) and redact the file.
- `SUPABASE_ACCESS_TOKEN` / Management-API DDL workflow won't exist on self-hosted: DDL via psql/migration files.
- Billing plan (prepaid/credits) unverified: account has no billing-read permission. Consider a budget alert.

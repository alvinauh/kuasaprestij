# Skor / KuasaPrestij: operations, reliability and scalability audit

Date: 2026-12-10 (around 16:00 UTC). Audit only: no files edited, no services restarted, no database writes.
Scope: VPS 178.105.130.105 (Hetzner, **Nuremberg, Germany**, 4 vCPU / 7.7 GB RAM), Supabase project `opavfcpsxnntjylipbwl` (**ap-southeast-1, Singapore**), and the GCP Cloud Run mirror (checked only through public URLs; gcloud authentication has expired).

---

## 0. Executive summary

The app works and the main flows are healthy. Today it is a **single-operator demo deployment**. It is not yet a platform a state-level buyer can roll out. The most serious issues are:

1. **Both GitHub repos are public** (`alvinauh/kuasaprestij` and `alvinauh/learn-play-shine-96`). They contain the full source, 55 extracted MOE DSKP texts, and a possible hard-coded Cloud SQL proxy password. A buyer's due diligence will find this in minutes, and it undercuts any "proprietary IP" claim in the sale.
2. **The production backend has no version control on the VPS.** `/root/kuasaprestij` has no `.git`. The autosave timer is dead (last ran 2026-11-23, and it would fail anyway). Code currently running live (the classroom scoreboard: `app/main.py` and frontend commit `196b4f7` on the unpushed branch `feat/classroom-scoreboard`) **exists only on this VPS.**
3. **The rate limiting is built for individual users, but schools share one IP.** nginx `api_heavy` allows 6 r/s with a burst of 20, keyed per client IP. Supabase Auth also limits sign-ins per IP. A school behind one NAT IP is one client, so **a class of 40 pressing "Start" together gets about 19 HTTP 429s from nginx immediately.** In the 2026-10-06 load test, 9 of 40 phones already hit Supabase Auth 429s.
4. **Supabase's built-in email is used (no custom SMTP): `rate_limit_email_sent = 2` per hour, project-wide, and email confirmation is on.** Self-service sign-up for more than a handful of users per hour fails.
5. **The VPS is full and shared.** The disk is 95% used (8.3 GB free). The box uses 9.3 GB of swap on 7.7 GB RAM. About 10 other projects run on it: thesissifu, qdrant, the ministry apps, postgradtracker, code-server, Docker containers, and a **92-day-old stray Vite dev server on 0.0.0.0:3002**. Port 443 belongs to another project's Caddy.
6. **There are no monitoring or alerts.** Telegram is not configured: `TELEGRAM_*` is absent from `.env`, and the logs show "TELEGRAM_ADMIN_CHAT_ID not set — skipping alert". `/health` returns 404 publicly. No uptime monitor was found.
7. **Geography is wrong for Malaysian users.** The API server is in Germany and the database in Singapore. A trivial Supabase REST query from the VPS takes about **1.0 s** (measured 3 times). Malaysian users also cross to Germany for every request.
8. **The frontend's live dependencies have 6 critical and 16 high vulnerabilities**, including **critical in `@tanstack/react-start*` / `seroval`**, which is the live SSR server runtime.

Measured usage is demo-level: 0 `/start_session` or `/submit_answer` requests through nginx in 7 days, 31 LLM calls in 7 days, and 79 profiles. **None of the capacity claims have been tested at school scale.**

---

## 1. Is what's running the latest code? Git state

| Item | Finding |
|---|---|
| API `kuasaprestij.service` | Started 2026-12-10 06:04:36, 2 uvicorn workers, NRestarts=0. Newest backend source is `app/main.py` at 2026-12-08 03:19, so **the running API = the current source**. No `.py` file is newer than the service start. |
| Frontend `kuasaprestij-frontend.service` | Started 2026-12-10 06:04:22. `.output` built 2026-12-08 03:28. No file in `src/` is newer than the build, so **the live build = the current source**. |
| nginx `kuasaprestij-nginx.service` | Active, started 06:04:18. The system `nginx.service` is **failed** (unused, but noise for any monitoring). |
| Backend git | **`/root/kuasaprestij` is not a git repo** (only `.gitignore`). `deploy/autosave.sh` runs `git add -A` there. Its timer is inactive (last run 2026-11-23), and it would fail silently without `.git`. GitHub (the monorepo, cloned fresh by `sync_and_deploy.sh`) is the only history. Last sync: `0660c16` at 2026-12-08 00:12. **Not on GitHub:** `app/main.py` (scoreboard change, 03:19), `app/main.py.bak-2026-12-08-scoreboard`, `render-pack/*` (6 files). |
| Frontend git | On branch `feat/classroom-scoreboard` with **no upstream**. Commit `196b4f7` (scoreboard) is **live but not pushed**. 2 untracked items: `.env.bak-before-skor` and `test-results/`. `main` = `origin/main` at `1c7daa7`. `.env` is **tracked**; it holds only the publishable key, but it still gets flagged in due diligence. |
| Cloud Run mirror | Frontend 200 (1.5 s). Offline app 200. API `/health` 200 but **took 25 s (cold start)**, data source `cloud_sql_via_proxy`. WORKSPACE.md lists many "⚠️ Cloud Run API not redeployed" items, so **Cloud Run is behind the VPS**. gcloud auth has expired (`alvin@ipgm.edu.my`), so revisions could not be checked. |

**Undeployed / unsynced:** nothing is waiting to deploy on the VPS. The gap is the reverse: VPS-only code is not in GitHub, and GitHub/Cloud Run lag the VPS. WORKSPACE.md also lists the `offline-signup` and `offline-slm` branches as "not deployed".

## 2. Health

- **Resources:** disk `/` is **95% (136/150 GB, 8.3 GB free)**. RAM is 7.7 GB with 244 MB free and 3.0 GB available. **Swap is 9.3 GB used of 16 GB.** Load average is under 2. The journal uses 1.0 GB.
- **Processes on the box:** besides Skor there are qdrant (525 MB), dockerd plus 9 containers, the thesissifu Caddy, kuasa-ministry (:8010), skor-ministry (:8012), postgradtracker (:3011 on 0.0.0.0), code-server, a Next.js server, client_dashboard (:8000 on 0.0.0.0), and a **stray `vite dev` from the frontend dir, up 92 days, on 0.0.0.0:3002 (565 MB RSS)**. From the host, `http://178.105.130.105:3002/src/services/api.ts` returns 200: it serves raw frontend source. External reachability depends on whether a Hetzner Cloud Firewall exists, because `ufw` is inactive and iptables INPUT is ACCEPT.
- **API:** 2 workers, about 250–265 MB RSS each plus a 163 MB parent. NRestarts=0. 5 manual stop/start cycles in 7 days.
- **API port 8001 is bound to 0.0.0.0.** `http://178.105.130.105:8001/openapi.json` returns 200 from the host. This bypasses nginx rate limits and the `/docs` block.
- **Errors, last 7 days (journal, 1,655 lines only):**
  - 113 × `Invalid HTTP request received` (scanners hitting :8001 directly)
  - 10 × `[teacher_insights] intervention JSON unrecoverable` (truncated LLM JSON)
  - 8 × `[LiveArena] round sweep failed: Server disconnected`
  - 7 × `[Telegram] TELEGRAM_ADMIN_CHAT_ID not set`
  - 4 × `Draft guard unusable short_answer draft`
  - 1 × Mistral cooling
- **nginx (7 days, 25,319 lines):**

  | Status | Count |
  |---|---|
  | 404 | 13,913 |
  | 200 | 5,840 |
  | 400 | 4,591 |
  | 307 | 694 |
  | **500** | **240** |
  | 401 | 26 |
  | 499 | 11 |
  | 429 | 0 |

  859 distinct IPs. **Almost all 500s come from scanner paths** (`/mcp`, `/sse`, `/redfish`, `/graphql`, `/wp-json`, …): the Nitro SSR server returns **500 instead of 404 for unknown routes and methods**. 27 × `GET /` returned 500, roughly once a day. These are probably malformed scanner requests, but they still count against any 5xx alert. **Real-user 5xx in this window is approximately 0.** **Zero `/start_session` or `/submit_answer` requests in 7 days.**
- **The access log has no `$request_time` / `$upstream_response_time`**, so latency can't be measured from nginx.
- **Slowest endpoints (agent_traces, 7 days):**

  | Endpoint | p95 | max | avg | notes |
  |---|---|---|---|---|
  | `/teacher_insights` | 10.6 s | 27.4 s | — | — |
  | `/start_diagnostic_session` | 3.4 s | — | — | — |
  | `/student_coach` | about 3 s | — | — | — |
  | `/teacher/ai_profile` | 2.9 s | — | — | 4 non-ok |
  | `/diagnostic_status` | 2.8 s | — | — | — |
  | `/teacher/insight_classes` | 2.3 s | — | — | — |
  | `/leaderboard` | 1.8 s | — | — | 9 of 54 non-ok |
  | `/subjects` | 1.3 s | — | 595 ms | — |

  Plain DB reads take 0.5–1 s because of the Germany→Singapore hop. **A trivial `topic_anchors?limit=1` REST call from the VPS takes 1.03–1.11 s.**
- **Deploy causes downtime:** `frontend_build.sh` rebuilds `.output` in place under the running server (4 GB Node heap on a box that is already swapping) and then hard-restarts it. There is no rollback, and a failed build leaves a half-written `.output`. The API restarts with `systemctl restart` (no graceful reload). Startup takes about 5 s.

## 3. LLM chain

- **Keys present in `.env`:** DeepSeek, Mistral, Groq, Gemini (+ a Gemini test key), OpenRouter, Cerebras, SambaNova, ElevenLabs, LlamaCloud, Pexels. Also an `IDEASIFU_GEMINI_API_KEY`, which belongs to another project and sits in this app's env.
- **Effective chain:** DeepSeek (paid) → Mistral (free) → Groq (free) → Gemini (paid; WORKSPACE says this key returns **402**) → OpenRouter free model (never returns JSON).
- **`llm_call_logs`, last 30 days:**

  | Provider | Successful calls | Avg latency | Other |
  |---|---|---|---|
  | DeepSeek | 1,034 | 3.3 s | 0 errors logged |
  | Mistral | 13 | — | 2 rate-limited |
  | Groq | 2 | — | — |
  | Gemini | 0 | — | — |
  | OpenRouter | 0 | — | — |

  Last 7 days: only 31 calls. DeepSeek p95 9.7 s. **Gemini and OpenRouter are unproven. In practice the product depends on DeepSeek alone.**
- **Cost exposure:**
  - There is **no spend cap, no per-user or per-school quota, and no budget alarm** in code.
  - Observed: about 1.1k tokens in and 1.15k out per call, roughly US$0.0015/call at DeepSeek list prices (estimate).
  - At 50,000 students × 10 fresh generations/day that is about US$750/day. Real cost depends on the anchor cache hit rate.
  - The chat, lesson and teacher-agent endpoints are open-ended and multiply this.
  - The `api_heavy` rate limit is per IP, so it does not cap spend.
- **What happens when everything fails:**
  - On 429s, the provider is marked cooling **per worker process**, since state is in memory.
  - If all providers are cooling, `_wait_for_any` calls `time.sleep` in a worker thread **with no overall deadline**. Requests hang until nginx's 300 s `proxy_read_timeout`, and each hung request holds one of 48 executor threads per worker.
  - Non-rate-limit failures on all providers raise `RuntimeError` → 500.
  - A 402 (billing) cools the provider for 24 h. If the DeepSeek balance runs out, the app silently drops to Mistral/Groq free tiers. Their limits are far too low for a school.
  - No alert fires in either case, because Telegram is not configured.
- `PRESENTATION_MODE` (canned responses) exists. It's useful for the pitch, but it should be clearly off in production.

## 4. Data safety

- **Supabase:** org plan **Pro**. Daily **physical backups** completed (latest 2026-12-09 21:42; Pro keeps 7 days). **PITR is disabled.** Worst-case data loss (RPO) is up to 24 h. **Storage bucket objects (audio, slides, images) are not covered by DB backups.**
- **Local backups:** `/root/backups/backup.sh` (cron 03:30 daily) backs up only **other projects' SQLite DBs**. **Nothing for Skor**, and it is "local only". No off-site copy. `backups/topic_anchors_2026-10-01_*.json` is a one-off. `supabase_public.dump` is a **0-byte file** that is still in the public repo.
- **The VPS is not backed up for Skor.** `.env`, `google-credentials.json`, nginx and systemd units, `data/offline_models` (834 MB), `models/kokoro`, and the unsynced code are not backed up. Hetzner snapshots are unknown (check the Hetzner console).
- **No written DR runbook.** Rebuilding the VPS from GitHub would lose the VPS-only code and need manual re-creation of every secret.
- **Single points of failure:**
  1. One VPS: no redundancy, and it is shared with about 10 other apps.
  2. Port 443 is **another project's Caddy** (`/root/thesissifu_project/Caddyfile` → `172.18.0.1:8445`). A Caddy or thesissifu outage or config mistake takes Skor down. Skor can't be sold or transferred with its own TLS front door as-is.
  3. One LLM provider (DeepSeek).
  4. One Supabase project at Micro-class compute (`max_connections` = 60).
  5. One person: deploys are manual scripts, gcloud auth has expired, and GitHub is a personal account.
- **TLS:** skor.space, www and api use Let's Encrypt (Caddy auto-renews) and expire **2027-01-17**. The :8443 Cloudflare Origin cert (`api.kuasa.tech`) runs to 2041 but is only valid behind Cloudflare, for a **domain that has expired**. Domain expiry for `skor.space` could not be checked: `whois` is not installed and RDAP was blocked. **Check the registrar and turn on auto-renew. kuasa.tech already lapsed once.**
- **Leftover references to the expired kuasa.tech:**
  - **CORS** regex `.*\.kuasa\.tech.*`
  - **Supabase redirect allow-list** `https://api.kuasa.tech/**`
  - `FRONTEND_URL=https://api.kuasa.tech:8443/teacher`, so the Google Classroom OAuth callback redirects to a dead domain
  - `QUICK_JOIN_EMAIL_DOMAIN = guest.kuasa.tech`
  - nginx `server_name`

  If someone registers kuasa.tech, the CORS and auth-redirect entries become a token-theft risk.

## 5. Capacity

Evidence: LOAD_TEST_FINDINGS.md, the current config, and measured latency.

**Current ceilings, in the order they break:**

| # | Ceiling | Limit | What breaks |
|---|---|---|---|
| 1 | nginx per-IP limit, LLM endpoints (`start_session`, `submit_answer`, chat, …) | 6 r/s, burst 20 | One school = one NAT IP = **about 20 simultaneous starts, then immediate 429s**. Sustained, a whole school gets about 6 answers/s, roughly 360 students answering once a minute. |
| 2 | Supabase Auth per-IP limits | `rate_limit_verify` 30, `rate_limit_token_refresh` 150 per 5 min per IP; Auth pool 10 connections | Load test: 9 of 40 phones on one IP got 429 at sign-in. |
| 3 | Supabase email | **2 per hour** | Sign-up with confirmation is effectively closed beyond a handful per hour. |
| 4 | nginx connections | `worker_processes 1`, `worker_connections 512` | About 250 concurrent proxied requests. Long LLM calls (3–60 s) and `proxy_read_timeout 86400` websockets/SSE eat these quickly. |
| 5 | API CPU | 2 uvicorn workers; one worker was 96–146% CPU at 40 arena players (Oct test) | About 80 live-arena players or about 150–300 practising students, if everything is cached. |
| 6 | Supabase compute | Micro-class (60 connections); REST round trip about 1 s from Germany | Every request pays the cross-continent hop. |
| 7 | LLM throughput | DeepSeek only, 3–10 s per call, no queue | Fresh generations are limited by its rate limits and the 96 executor threads in total. |

**1 school (1,000 students), likely as a few classes at a time:** works only after ceilings 1–3 are fixed. Raise and re-key nginx limits per user instead of per IP, configure custom SMTP or provision accounts, and raise Auth limits. Then it is about adequate if most questions come from cached anchors. Expect 1–3 s responses from Malaysia (Germany hop).

**State (50,000 students, peaks of thousands at once, such as exam week or a 9am class start):** not feasible on this architecture. Needed:
- the API moved to Asia (Cloud Run asia-southeast1 already exists, but with cold starts and a CPU quota of 20 vCPU)
- horizontal scaling with shared state (cooldowns, caches and the arena sweeper are per process)
- larger Supabase compute plus the pooler
- an LLM queue with multiple paid providers and a budget cap
- a CDN for static assets
- a load test of `/start_session` and `/submit_answer` with LLM generation. **This has never been done.**

## 6. Monitoring / alerting

- **Telegram: not working.** `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ADMIN_CHAT_ID` are absent from `.env`. The journal shows 7 "skipping alert" lines in 7 days. Mastery-drop alerts and the daily digest are silently off.
- **Uptime monitoring: none found.** No UptimeRobot, healthchecks.io or Kuma. `/health` exists but is **not routed publicly** (404 via api.skor.space). The system `nginx.service` sits in the failed state.
- **Telemetry:** `agent_traces` is populated (1,338 rows in 7 days, last write minutes ago). `llm_call_logs` too (last write today). `app_errors` has 0 rows. `event_logs` last written 2026-11-23, which matches zero answers submitted.
- **Access logs lack timing.** There are no metrics, dashboards or SLOs. Logs are local only (journal 1 GB, nginx rotated about 14 days).

## 7. Repo hygiene (what due diligence will flag)

- **Public GitHub repos.** The API reports `private: false`, `visibility: public`, 29 MB. They contain:
  - all source code
  - 55 `debug_*DSKP*.md` files (extracted MOE DSKP text, MOE copyright)
  - `supabase_public.dump`
  - `scripts/seed_students*.py`
  - a public anon JWT in `cloudbuild-frontend.yaml` (acceptable)
  - **a literal `postgresql://postgres:<password>@127.0.0.1:5433` string in `backend/deploy/mirror_supabase_to_cloudsql.sh` (lines 77 and 93).** It looks like the Cloud SQL proxy password. I did not print its value; please check it and rotate if real.
  - Memory notes say an exposed Google key in git history still needs rotating.
- **Backend root clutter:** 186 entries, including 55 `debug_*.md` files, 31 PNG screenshots, 96 `.md` notes (AUDIT, HANDOFF, LOVABLE prompts, CHAPTER_4_5…), `cloudflared-linux-amd64.deb`, `GIT_HISTORY_ARCHIVE.txt`, `*.log` files, `*.bak*` files (5), `test_gemini.py`, and about 15 one-off `seed_*`/`backfill_*` scripts at the top level. `google-credentials.json` (a GCP service-account key, mode 644) sits in the repo root; it is gitignored and excluded from sync.
- **venv:** 5.7 GB in `/root/kuasaprestij/venv`. Gitignored, so not in the repo. **No lock file:** `requirements.txt` only.
- **Large binaries:** `models/kokoro/*` and `data/offline_models/*.onnx` (834 MB), not in git.
- **Tests:** **none.** No `tests/` directory. The only test-like file is `test_gemini.py`. Frontend has Playwright `test-results/` but no test suite in CI.
- **CI:** no GitHub Actions. Cloud Build deploys on push to orphan branches **without running tests**. VPS deploys are manual scripts.
- **README/LICENSE:** the backend dir has none (the monorepo has a README). **No LICENSE in either repo.** Third-party content has no licence or attribution record: DSKP PDFs (MOE), textbook-derived content, Pexels media (licence allows it, but attribution policy is unclear), edge-tts / Microsoft neural voices (**edge-tts uses an unofficial endpoint that isn't licensed for commercial use**), kokoro model, and ElevenLabs.
- **Dependencies:**
  - Frontend `npm audit --omit=dev`: **6 critical, 16 high, 3 moderate, 1 low**. Critical: `@tanstack/react-start`, `react-start-server`, `start-server-core`, `start-plugin-core`, `react-start-rsc`, `seroval` (the live SSR runtime). High: `vite`, `undici`, `ws`, `dompurify`, `zod`, `postcss`, `sharp`, `wrangler`, `miniflare`, …
  - Backend (pip outdated, key packages): fastapi 0.136→0.166, starlette 1.1→1.10, uvicorn 0.48→0.56, openai 2.38→3.66, cryptography 48→51, PyJWT 2.13→2.15, python-multipart 0.0.32→0.0.34, aiohttp 3.14.1→3.14.5, supabase 2.30→2.34, torch, transformers. No `pip-audit` installed, so CVE status is unverified.
  - `bun.lock` is stale next to `package-lock.json` (see the memory note).
- **Other security items seen in passing:**
  - CORS `allow_origin_regex` with `allow_credentials=True` trusts **any `*.lovable.app`, `*.lovableproject.com`, `*.run.app`** (anyone can host there) and the expired `*.kuasa.tech`.
  - `SUBMIT_ANSWER_AUTH` defaults to `warn`, so **unauthenticated `/submit_answer` for any `student_id` is accepted**.
  - The :8443 server block has no rate limits and still serves `/docs`.
  - Everything runs as root.
  - Supabase advisors: 148 `multiple_permissive_policies`, 48 `auth_rls_initplan` (RLS re-evaluated per row, which slows down at scale), 24 unindexed foreign keys, 31 unused indexes, Auth pool fixed at 10 connections.

---

## Ranked findings

### A. Must fix before the pitch (cheap, and visible to due diligence)

| # | Sev | Finding | Evidence | Fix |
|---|---|---|---|---|
| A1 | Critical | Source + MOE DSKP text + possible DB password in **public** GitHub repos | GitHub API `visibility: public` for both repos; 55 `debug_*DSKP*.md`; `mirror_supabase_to_cloudsql.sh:77,93` | Make both repos private now. Rotate the Cloud SQL password and the old Google key. Plan a history rewrite (git filter-repo) or a fresh clean repo before handover. |
| A2 | Critical | Live code exists only on the VPS. The backend has no git, and autosave is dead. | No `/root/kuasaprestij/.git`; `main.py` 12-08 03:19 is newer than the last sync 00:12; frontend `196b4f7` unpushed; autosave timer last ran 11-23 | Run `sync_and_deploy.sh` and push `feat/classroom-scoreboard`. Remove the dead autosave timer or restore a real git checkout. |
| A3 | High | No alerting or uptime monitoring. If it goes down during a demo, nobody knows. | No `TELEGRAM_*` in `.env`; "skipping alert" logs; `/health` returns 404 publicly | Set the Telegram env vars. Expose `/health` through nginx. Add an external uptime check (UptimeRobot or healthchecks, free) on skor.space and api.skor.space/health. |
| A4 | High | Stray public dev server and exposed internal API port | `vite dev` on 0.0.0.0:3002 for 92 days serves `/src/*`; uvicorn on 0.0.0.0:8001 serves `openapi.json` | Kill the Vite process. Bind uvicorn to 127.0.0.1. Enable ufw or a Hetzner firewall allowing only 22/80/443 (plus 8443/8445 if needed). Confirm from an outside host. |
| A5 | High | Disk at 95% on a shared box | `df`: 8.3 GB free; swap 9.3 GB used | Clean Docker images, the journal (`journalctl --vacuum-size`) and old builds. Move other projects off before the demo, or at least budget headroom. |
| A6 | Medium | Repo clutter and no README/LICENSE/tests | 186 root entries, 31 PNGs, `.deb`, `.bak`, logs, 0 tests | Move notes and screenshots to `docs/` or an archive. Delete the `.deb`, `.bak` and logs. Add a README, a LICENSE and a THIRD_PARTY_CONTENT.md (DSKP, Pexels, TTS, models). Add a minimal pytest smoke suite. |
| A7 | Medium | Expired kuasa.tech still trusted | CORS regex, Supabase `uri_allow_list`, `FRONTEND_URL`, `guest.kuasa.tech` | Remove it everywhere. Point `FRONTEND_URL` and the Google OAuth redirect at skor.space. Drop `localhost:3000` from the redirect list. |

### B. Must fix before paid rollout

| # | Sev | Finding | Evidence | Fix |
|---|---|---|---|---|
| B1 | Critical | Per-IP limits block whole schools behind one NAT | nginx `api_heavy` 6 r/s burst 20; Auth limits per IP; load test 9/40 sign-in 429 | Key nginx limits on the user (JWT `sub` or `student_id`), not the IP, or raise them a lot. Raise Supabase Auth per-IP limits. Load-test 40 and 400 users on one IP. |
| B2 | Critical | Sign-up email capped at 2/hour | Auth config: `smtp_host: None`, `rate_limit_email_sent: 2`, `mailer_autoconfirm: false` | Configure custom SMTP (SES, Postmark, Resend) and raise the limit, or provision accounts by bulk import/roster (MoEIS or Google) with no email step. |
| B3 | Critical | Frontend runtime has critical CVEs | `npm audit --omit=dev`: 6 critical (TanStack Start server, seroval), 16 high | Upgrade TanStack Start/Router, Vite, undici and ws, rebuild, and run a regression check. Add `npm audit` and `pip-audit` to CI. |
| B4 | High | Single shared VPS in Germany, with port 443 owned by another project's Caddy | ipinfo Nuremberg DE; Supabase in ap-southeast-1; 1.0 s per trivial REST call; Caddyfile `skor.space → 172.18.0.1:8445` | Move Skor to its own host in Singapore or Malaysia (or Cloud Run asia-southeast1 with min-instances ≥1 against the 25 s cold start), with its own TLS front door, the API near the DB, and a CDN for static assets. |
| B5 | High | No real DR | Supabase PITR off (Pro, 7 days of daily backups); Storage not backed up; VPS-only secrets and models; no runbook | Turn on PITR, or take nightly `pg_dump` off-site. Back up Storage buckets. Put secrets in a manager (GCP Secret Manager already exists). Write and test a restore and rebuild runbook. |
| B6 | High | LLM: DeepSeek is a de-facto single provider, with no budget cap and unbounded waits | `llm_call_logs` 30 days: DeepSeek 1,034 ok, Gemini/OpenRouter 0; Gemini key 402; `time.sleep` wait with no deadline | Add a second paid provider that is verified working. Add an overall timeout to `call_llm` (for example 30 s, then a degraded or cached answer). Add a per-school/day token quota and a provider spend alert. Store cooldowns in a shared store if you scale out. |
| B7 | High | Capacity not proven for the LLM path | LOAD_TEST covers only cached and arena paths; 0 real `start_session` traffic in 7 days | Load-test `start_session` and `submit_answer` (with and without the anchor cache) at 100 / 500 / 1,000 virtual students. Raise nginx `worker_connections`; add `$request_time` to the log format. |
| B8 | High | Unauthenticated `submit_answer` and wide CORS | `SUBMIT_ANSWER_AUTH` defaults to warn; `allow_origin_regex` includes `.*\.run\.app`, `lovable.app`, `lovableproject.com` | Set `SUBMIT_ANSWER_AUTH=enforce`. Narrow CORS to the exact skor.space and Cloud Run origins. Put rate limits on the :8443 block, or drop it. |
| B9 | Medium | Deploys cause downtime and have no rollback | `frontend_build.sh` builds in place then restarts; API hard restart | Build into a new directory and swap a symlink, keeping the previous release. Restart uvicorn gracefully. Run tests in Cloud Build before deploying. |
| B10 | Medium | Supabase scale hygiene | Advisors: 48 `auth_rls_initplan`, 148 `multiple_permissive_policies`, 24 unindexed foreign keys; `max_connections` 60; Auth pool 10 | Wrap `auth.uid()` in `(select …)`, merge overlapping policies, add foreign-key indexes, and size compute up before a state rollout. |
| B11 | Medium | Content licensing | DSKP extracts; edge-tts (unofficial Microsoft endpoint); textbook-derived questions | Get written MOE/KSTI permission or a licence for DSKP-derived content. Move TTS to a licensed API, or disclose it. Document provenance for every content source. |

### C. Later

| # | Sev | Finding | Fix |
|---|---|---|---|
| C1 | Medium | Cloud Run mirror lags the VPS; gcloud auth expired; Cloud SQL nightly mirror unverified | Decide one production target. Re-auth and add CI to keep the other in sync, or retire it. |
| C2 | Medium | Nitro returns 500 for unknown or scanner routes (240 per week), which pollutes 5xx metrics | Return 404 or 405 for unmatched routes. Block common scanner paths at nginx. |
| C3 | Low | `teacher_insights` p95 10.6 s, and truncated JSON from the LLM | Raise `max_tokens` or use JSON-repair. Pre-compute asynchronously. |
| C4 | Low | Backend dependencies several minor versions behind (fastapi, starlette, uvicorn, openai, cryptography); no lock file | Pin with pip-tools or uv lock and upgrade on a schedule. |
| C5 | Low | Services run as root; unrelated keys (`IDEASIFU_GEMINI_API_KEY`) in this app's `.env`; `google-credentials.json` is mode 644 | Use a dedicated service user, a minimal env and chmod 600. |
| C6 | Low | Domain expiry for skor.space unverified | Confirm at the registrar and enable auto-renew plus a calendar reminder. |

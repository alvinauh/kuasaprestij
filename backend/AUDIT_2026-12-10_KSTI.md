# Pre-pitch audit for KSTI Sabah — 2026-12-10

Audience: Kementerian Pendidikan, Sains, Teknologi dan Inovasi Sabah (KSTI), working paper
`docs/KERTAS_KERJA_SKOR_KSTI_v2.docx` (RM50k Phase 1 / RM100k full, 12 months).
Method: four parallel audits (security/PDPA, live click-through as student + teacher, content quality,
ops/scale), then fixes. Full agent reports were saved alongside this file under `qa_audit/2026-12-10/`.

## Verdict

The product is demo-ready for a **pilot** pitch once the deploy steps in §3 are run, but not yet ready to be
sold as a finished state-wide system. Pitch it as what the paper already says: a working prototype asking
for a funded, teacher-reviewed pilot. Three things would sink the pitch if a KSTI technical reviewer found them
first, and all three are now fixed or have a one-step fix below: anyone could sign up as admin (fixed),
student data was readable without a login (fix built, needs deploy), and both GitHub repos are public with a
database password inside (you must make them private).

Real usage today: 79 accounts, 488 graded answers, 1,073 quiz sessions since May 2026, 1 teacher,
1 classroom, no school pilot yet. Do not imply traction; the ask is the pilot.

## 1. Fixed in this session

| # | Area | What was wrong | What changed | Live? |
|---|---|---|---|---|
| 1 | Security (Critical) | Signup copied `role` from user-sent metadata, so `signUp({data:{role:'admin'}})` gave full admin | `handle_new_user` accepts only student/teacher; profile insert policy checks role. Tested in a rolled-back block: admin request → student, teacher → teacher | **Yes** (DB) |
| 2 | Security (High) | Any teacher could read every student's answers, mastery and tasks via Supabase REST; any teacher could write any student's remediation plan | Teacher policies on `event_logs`, `dskp_mastery`, `assigned_tasks`, `remediation_plans`, `game_scores` now `is_my_student(student_id) OR is_admin()` | **Yes** (DB) |
| 3 | Security (Medium) | Students could set their own mastery, mint coins, write plans and attempt logs; `increment_mastery` callable by anyone, even logged out | Those tables are read-only for students; `increment_mastery` executable only by the backend (service_role) | **Yes** (DB) |
| 4 | Security (High) | ~20 student routes took `student_id` from the URL/body with no login check (coach report, tasks, coins, perks, chat, question history, start session…) | `StudentAccessGuard` middleware (`app/main.py`): caller must be the student, their teacher, or an admin. A wrong token → 403. No token → logged, refused once `STUDENT_API_AUTH=enforce` | After restart |
| 5 | Security | The web app sent no login token on most API calls, so the backend could never enforce #4 | `src/lib/apiAuth.ts`: one fetch interceptor adds the Supabase token to every call to the API | After rebuild |
| 6 | Cost abuse | `/generate_quiz` (free LLM proxy), `/process_feedback`, `/generate_lesson` needed no login | `/generate_quiz` teacher-only, `/process_feedback` admin-only, `/generate_lesson` signed-in | After restart |
| 7 | Data leak | Telegram webhook answered anyone with class reports, flagged students, mastery | Requires `TELEGRAM_WEBHOOK_SECRET` header and only answers `TELEGRAM_ADMIN_CHAT_ID`; does nothing if either is unset | After restart |
| 8 | Security | CORS trusted the expired `kuasa.tech` (anyone can register it → token theft), any `*.lovable.app`, any `*.run.app` | Exact origin list: skor.space hosts + the 3 Cloud Run hosts + localhost | After restart |
| 9 | Exposure | API on `0.0.0.0:8001` and nginx `8445/8443` reachable directly on the public IP, bypassing Caddy TLS and rate limits | uvicorn `--host 127.0.0.1` (unit file); nginx servers `allow 127.0.0.1, 172.16.0.0/12; deny all`; `server_tokens off` | After restart/reload |
| 10 | PDPA | Privacy policy said names are never sent to AI; teacher notes, essays, chat and learning-support summaries can contain them. Data locations unstated | Policy text now says what is sent, and where (Singapore DB, Germany/Singapore servers, US/France/China AI); date bumped | After rebuild |
| 11 | Content (Wrong) | Probability anchor had two correct options (12/90 = 2/15); Biology anchor keyed **jejunum** as main absorption site (KSSM: **ileum**) | Both rewritten (options, key, explanation, student-facing rationales) | **Yes** (DB) |
| 12 | Content | 2 more wrong + 10 doubtful bank questions (Physics g "inside the Earth", Add Maths key undefined at x=2, Sejarah KMM "banned by the British", Negeri Sembilan "inland"/"Sultanate", off-topic items) | Removed from `question_bank`, matched by exact text. Backup: `backups/topic_anchors_audit_2026-12-10.json`. Script: `scripts/fix_audit_2026_12_10_questions.py` | **Yes** (DB) |
| 13 | Content | Topic map was partly the old KBSM syllabus (Sejarah F5 = Tamadun Awal Dunia…, Maths F5 = KBSM chapters, Physics/Chemistry chapters in the wrong form, Add Maths missing chapters) | Physics, Chemistry, Add Maths, Mathematics, Sejarah F4/F5 now follow the KSSM chapter lists; diagnostic pools and Sejarah prerequisite chain aligned; 31 cached rows re-tagged F4→F5 so ~70 existing questions appear under the right form | Map after restart; re-tag **yes** |
| 14 | Content | 21% of wrong-answer feedback shown to students was teacher-voice ("Students may…", "This distractor tests…") | Teacher-voice rationales stay teacher-side; student sees the plain message + explanation. Generator prompts now ask for "you" rationales | After restart |
| 15 | Bug | `event_logs.correct_answer` cut to 20 chars, so teacher wrong-answer view showed "They act as a crucia" | Now 500 chars | After restart |
| 16 | Config | `GOOGLE_REDIRECT_URI` / `FRONTEND_URL` pointed at dead `api.kuasa.tech:8443` | Now `https://api.skor.space/google/callback` and `https://skor.space/teacher` | After restart (+ Google Console, §3) |

DB migration: `schema/2026-12-10_security_hardening.sql`.

## 2. Live click-through (student, teacher, Live Arena)

Walked live on skor.space at 390 px and 1366 px, dark and light, as the test student plus temporary
`zz-audit-*` teacher/student accounts (deleted afterwards, with every row they created). Full report and
148 screenshots: `qa_audit/2026-12-10/audit_e2e.md`.

| Sev | Finding | Status |
|---|---|---|
| Blocker | Correct essays/short answers auto-advanced, so the band, score and model answer were never shown; the "marking" game overlay held until the student lost | **Fixed (needs rebuild):** only MCQ/listening auto-advance; written answers keep the marked sheet; "See my result" button on the overlay once marking is done |
| Blocker | SPM exam timer worked only on Q1 (deadline keyed per session) → Q2+ at 0:00, unlimited time | **Fixed (needs rebuild):** keyed per question |
| Blocker | AI tutor, concept diagram, mnemonic card and "Challenge your class" visible in the proctored exam; the tutor coached toward the answer | **Fixed (needs rebuild):** hidden while exam mode is on |
| Blocker | Anyone could sign up as admin | **Fixed, live** (§1 #1). Teacher self-signup remains by design → add teacher approval in Phase 1 |
| High | nginx didn't route `classroom/`, `perks/`, `writing_game_challenge`, `derive_accommodations`, `question_history` → classroom scoreboard/awards, Perk Shop, essay Writing Game, accommodations, question history broken in prod | **Fixed (needs nginx reload);** writing game now signed-in only, the rest already had auth / the new guard |
| High | Every AI-generated assigned quiz had answer A (5/5 by tapping A) | **Fixed (needs restart):** quiz options shuffled with the existing `shuffle_options` |
| High | "Level Up" celebration shown while every answer was wrong | **Fixed (needs rebuild):** only after a correct answer |
| High | Every teacher dashboard said "SMK Bukit Jelutong" | **Fixed (needs rebuild):** shows the teacher's own school |
| High | Same question repeated after a correct answer (Add Maths Q3 = Q5) | Open |
| High | Language switching inconsistent (no 中文 on the quiz screen; ZH leaves dashboard/settings in English; mixed BM/EN banners) | Open — pitch BM/EN only |
| High | Leaving fullscreen in the exam not detected (`useProctor.ts:73`) | Open (tab-switch strikes + 3-strike lock work) |
| High | Raw formatting (`**undefined**`, `f^{-1}(x)`, LaTeX in tutor), "graph below" with no graph, 6-mark question marked "4/4", timeout feedback invents an answer | Open (content/rendering) |
| Medium | Refresh mid-quiz loses typed answer; Back leaves the site; Arena "End round now" skipped a question; add-student-by-name RPC `search_students_by_name` missing; Command button covers AI Controller Send; AI Controller quiz 45 s with duplicate cards; light theme leaks into dark Arena lobby; long-press counts as exam strike; model answers sent to the browser during the exam; signed-out `/admin` render loop | Open |
| Slow | teacher insights 12.4 s, magic-link sign-in 6.2 s, Arena join 5.4 s, live polling 3–4.7 s, new question up to 7.5 s | Open (hosting far from DB, §4) |

**Five moments that demo best:** (1) Live Arena: QR + PIN, live lobby, answer tiles on the projector,
"Correct! +887 · Fastest in class" on phones within 2 s; (2) AI Controller: plain-language request → quiz →
confirm card → appears on the student's home (after the shuffle fix is live); (3) wrong-answer feedback in
~2 s with the why, the working, "Play to recover" and "Ask tutor"; (4) SPM exam paper styling, countdown,
strike counter and tab-switch lock; (5) essay marking: band, /50 score, strengths and model answer in ~6 s
(after the rebuild). Use a seeded teacher account: an empty Insights page looks bleak.

## 3. You need to do these (I was blocked or they need your accounts)

In order. Items marked **before pitch** matter if anyone from KSTI looks at the system or the code.

1. **Before pitch — make both GitHub repos private** (`alvinauh/kuasaprestij`, `alvinauh/learn-play-shine-96`).
   They are public and contain all source, 55 extracted DSKP files (MOE copyright) and a literal Postgres
   password in `backend/deploy/mirror_supabase_to_cloudsql.sh` (lines 77, 93).
   `gh repo edit alvinauh/kuasaprestij --visibility private --accept-visibility-change-consequences` (same for the other).
2. **Before pitch — rotate secrets:** Supabase DB password (also printed once in an audit agent's own tool
   output, and in plaintext in `.claude/settings.local.json` lines ~464-536), the old Gemini key `AQ.Ab8RN6…`,
   the Supabase service_role key used by the Cloud Run job `kuasaprestij-migrate`. Delete
   `google-credentials.json` (unused, TTS is off; revoke its key in GCP) and `.env.bak*`.
3. **Deploy what I built** (restart/reload/rebuild were not run, a live test was in progress):
   ```bash
   cp /root/kuasaprestij/deploy/kuasaprestij.service /etc/systemd/system/ && systemctl daemon-reload
   systemctl restart kuasaprestij
   nginx -t -c /root/kuasaprestij/deploy/nginx-standalone.conf && systemctl reload kuasaprestij-nginx
   bash /root/kuasaprestij/deploy/frontend_build.sh
   ```
   Then check: `curl -s -o /dev/null -w '%{http_code}\n' https://api.skor.space/student/coins/00000000-0000-0000-0000-000000000001 -H 'Authorization: Bearer x'` → `401`.
4. **Stop the stray Vite dev server on :3002** (92 days old, serves raw `/src` files, not routed anywhere):
   `kill $(ss -ltnp | grep ':3002 ' | grep -o 'pid=[0-9]*' | cut -d= -f2)`. Stopping it was blocked for me.
5. **Turn on full enforcement** after the offline app is rebuilt with the token interceptor
   (`! gcloud auth login`, then the offline build in WORKSPACE.md): add
   `STUDENT_API_AUTH=enforce` and `SUBMIT_ANSWER_AUTH=enforce` to `.env`, restart. Until then anonymous calls
   are logged (`journalctl -u kuasaprestij | grep "without a token"`), not refused, so the offline app keeps working.
6. **Telegram:** set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID`, `TELEGRAM_WEBHOOK_SECRET` in `.env` and
   re-register: `curl "https://api.telegram.org/bot$TOKEN/setWebhook?url=https://api.skor.space/webhook/telegram&secret_token=$SECRET"`.
   Alerts are currently off (7 "TELEGRAM_ADMIN_CHAT_ID not set" log lines).
7. **Google Classroom:** add `https://api.skor.space/google/callback` to the OAuth client's redirect URIs.
8. **Supabase dashboard:** remove `https://api.kuasa.tech/**` from Auth redirect URLs; turn on leaked-password
   protection; add custom SMTP (the built-in mailer allows ~2 signup emails/hour for the whole project, so a
   class can't self-register) or create pilot accounts by roster import.
9. **Back up the VPS-only code:** `/root/kuasaprestij` has no `.git`; `app/main.py` (12-08) and this session's
   changes exist only on the VPS. Run `deploy/sync_and_deploy.sh`, and push frontend branch
   `feat/classroom-scoreboard` (+ this session's frontend changes).

## 4. Before the paid pilot (not blockers for the pitch, but put them in the Phase 1 plan)

| Priority | Item | Why |
|---|---|---|
| Critical | Rate limits per user, not per IP | A school is one IP: 40 phones pressing Start get ~19 instant 429s (nginx 6 r/s burst 20); Supabase sign-in also per IP (9/40 blocked in Oct test) |
| Critical | Frontend dependency vulnerabilities | `npm audit --omit=dev`: 6 critical, 16 high, critical ones in the server runtime (`@tanstack/react-start*`, `seroval`) |
| High | Host near the data | VPS in Nuremberg, DB in Singapore: ~1 s per trivial DB round trip. Move API to Singapore/Malaysia (or Cloud Run min-instances 1) |
| High | Second working paid LLM + spend cap | 30 days: DeepSeek did 1,034/1,034 successful calls; Gemini 402, others idle. No timeout when all providers cool; no per-school quota |
| High | Backups/DR | Supabase Pro 7-day daily backups, PITR off; Storage not backed up; no restore runbook |
| High | Load test the generation path | Never tested above one class. Test 100/500/1,000 simulated students |
| High | PDPA for minors | No age gate / guardian consent; no self-service deletion or retention job; no named DPO (2024 amendment). In the KSTI model, KSTI/schools are the data controller and collect consent; Skor is the processor — put that in the data agreement |
| High | Sensitive data to AI | `/derive_accommodations` sends learning-support/health notes to the LLM chain (DeepSeek first, China). Route student-derived prompts to one contracted provider, or make accommodations rule-based |
| Medium | Google Classroom OAuth `state` is the raw teacher id | Attacker can attach their Google account to a victim teacher; sign it (HMAC + expiry) |
| Medium | `/session_challenge/{id}` returns the MCQ answer without login; `rph_documents` share policy lists all shared plans | Small leaks |
| Medium | Monitoring | No uptime monitor; `/health` not routed through nginx; telemetry fine |
| Medium | Repo hygiene for due diligence | 186 entries in backend root (31 PNGs, a `.deb`, `.bak`, logs, 55 DSKP extracts), no README/LICENSE, no tests/CI |
| Medium | Licensing | DSKP extracts need MOE permission; `edge-tts` uses an unofficial Microsoft endpoint (not licensed for commercial use) |

**Capacity today:** about one class at a time. One school (1,000 students) is reachable after the rate-limit,
SMTP and hosting items, if most questions come from the cache. A whole state (50,000) is not feasible on this
setup and needs the full table above plus bigger Supabase compute and a queued multi-provider LLM layer.

## 5. Content — what's still open

- **Defect rate.** Before today's fixes, 25% of a 60-question stratified sample was wrong (6.7%) or doubtful (18%). I fixed/removed every flagged item, but the rest of the bank (~977 questions) has not been read by a teacher. **Do not claim "teacher-reviewed"** until it is. The champion programme (§7) is designed to fix this.
- **Coverage.** Form 4 STEM is mostly cached; Form 5 is thin (new KSSM chapters in Maths F5, Add Maths F5, Sejarah have no cached questions yet, so the first student gets a live-generated one that passed only the automated quality gate). Forms 1–3 are not offered. Missing subjects: Pendidikan Islam, Ekonomi, Perniagaan, Sains Komputer. Bahasa Cina has 9 Chinese questions.
- **Exam format.** Add Maths is 100% MCQ but SPM 3472 has no MCQ; the correct option is the longest one 63% of the time in BM, 52% in BI, ~49% in Sejarah/Moral (chance 25%); KBAT labels have 121 spellings and only ~22% of "C4+" items are genuinely higher-order.
- **Demo safely:** use Form 4 Biology, Chemistry, Physics, Add Maths (Functions, Systems of Equations, Progressions) in English or BM. Avoid Form 5 Maths/Sejarah and Bahasa Cina live. Don't demo the `/api/v1/questions` export (it crashes on list options).

## 6. Pitch: claims to keep, soften or drop

| Paper claim | Reality | Say instead |
|---|---|---|
| "Telah dibangunkan dan berfungsi pada skala prototaip" | True | Keep. Show it live. |
| Adaptive BM/EN/ZH questions by KBAT | Works; ZH content thin, KBAT labels noisy | "BM and EN today; ZH in Phase 2" |
| Offline PWA, syncs later | Built and deployed (Cloud Run); old build | Keep; redeploy before demo (§3.5) |
| On-device model "100% valid JSON after training" | First training run was still pending per project notes | Drop the number unless you have the run log |
| Teacher approves before anything reaches students | True for AI Controller tasks (confirm-before-assign) | Keep |
| Teacher-reviewed content | Not yet; ~25% defect rate in sample | "Every question reviewed by Sabah subject teachers in Phase 1" — that's what budget line 4 + champions pay for |
| District/zone dashboards for KSTI | Not built (class/teacher level exists) | Already listed as Phase 1 build; keep it there |
| Data sovereignty, Malaysia preferred | Today: Singapore DB, German server, US/FR/CN AI | "Month 1: move to KSTI-approved hosting; until then pilot uses de-identified accounts". Don't say data is in Sabah today |
| Guardian consent, audit logs | Not built | Phase 1 deliverable (already in tentatif month 1–2) |
| PDPA audit | Not done; today's fixes are a first pass | Keep the RM3k line; an external review is credible |

**Five things that demo well:** see §2.

## 7. Champions, training courses and communities

The weak point in the product (content review) and the adoption risk in the paper ("penggunaan rendah oleh
guru") have the same fix: make teachers co-owners. Proposed structure:

### Tiers
| Tier | Who | Commitment | Gets |
|---|---|---|---|
| **Guru Perintis** (Pioneer) | 1–2 STEM teachers per pilot school | Use Skor with 1 class for 8 weeks; 1 feedback form per fortnight | Certificate, early access, named in pilot report |
| **Juara Skor** (Champion) | Best pioneers, ~1 per school | Course Modules 1–4; reviews 50 questions/month in their subject; runs 1 Live Arena demo for colleagues | Champion badge in app, CPD hours (seek JPN/KSTI recognition), priority support, invited to design sprints |
| **Jurulatih Utama** (Master Trainer) | ~1 per zone (Pantai Barat, Pedalaman, Kudat, Sandakan, Tawau) | Trains new schools; leads zone community; reviews champions' review quality | Trainer certificate, paid per workshop from budget line 5, co-author on impact report |

### Training course (maps to budget line 5)
1. **Mula Guna Skor** (2 h, all teachers): classes, roster, assigning practice, reading the class dashboard.
2. **Data ke Tindakan** (3 h): reading error categories, the triage alerts and intervention scripts; planning a reteach from data.
3. **Arena & Gamifikasi** (2 h): running a Live Arena, games, motivation without losing rigour.
4. **Semakan Soalan AI** (3 h, champions): how to check an AI question (key correct, one answer only, DSKP-aligned, distractors plausible, no longest-answer cue, right language); approve/fix/reject in the app. This is the content QA engine.
5. **Juara certification**: review 50 questions at ≥90% agreement with a master trainer + run one colleague session.

Delivery: zone workshops (in person, Phase 1 pilot districts), recorded short videos for pedalaman schools,
one WhatsApp/Telegram community per zone + one state-wide champions group.

### Community rhythm
- **Monthly "Sprint Semak Soalan"**: champions review the next subject's question bank together; leaderboard of reviewers.
- **Termly showcase**: each zone presents one data-driven intervention and its before/after mastery.
- **Arena Antara Sekolah**: inter-school Live Arena matches (student engagement + visibility for KSTI).

### What to build in the product to support it (Phase 1, small)
1. Teacher "review queue": approve / fix / reject a cached question, with reason; rejected items leave the bank. (Turns Module 4 into real QA data, and into the "% approved without major correction" KPI the paper already promises.)
2. Champion badge + reviewer counts on the teacher profile.
3. Zone/district aggregate view for KSTI (de-identified), already in the paper.

### KPIs to add to the paper's §14
Champions certified per zone; questions reviewed per month; % of bank teacher-approved; teacher weekly active
rate; median time from triage alert to teacher action.

### Commercial path
Phase 1 (KSTI-funded) builds the Sabah champion network. Later revenue: per-school licence after the pilot,
paid training for other states/private schools delivered by certified master trainers, and the reviewed
question bank as a product. Keep the training fees out of the KSTI paper itself.

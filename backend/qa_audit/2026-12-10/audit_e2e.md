# Skor (skor.space) — live E2E QA pass before KSTI pitch

Date: 2026-12-10, 15:55–16:45 UTC. Build `index-BLwWkr1G.js`.
Screenshots: `scratchpad/e2e/` (148 files). Raw step log: `scratchpad/e2e/log.txt`.

**Method.** The Playwright MCP could not start Chrome because it runs as root without `--no-sandbox`. I drove Playwright from Python instead (`h.py`, `srv.py`, `c.py`), using a persistent browser and `--no-sandbox`. Widths tested: 390x844 (phone) and 1366x800 (laptop), in both dark and light themes.

**Accounts.**
- Test student `gamingdadphd86@gmail.com` (id `77f0bf1d…`), signed in with an admin magic link.
- Temporary teacher `zz-audit-teacher@example.test` and temporary student `zz-audit-student@example.test`, created with the admin API. Both were signed in through the real login form.

No source files were edited, no services were restarted and nothing was deployed.

---

## Ranked findings

### BLOCKER (fix before the demo)

**B1. Passing essays and short answers never show their marks, band or model answer.**
- **What happened.** I submitted a 260-word English essay. The marker returned Band C, 34/50, with strengths, improvements and a full model answer, in 6.1 s. Because `is_correct=true`, the app ran the correct-answer path: a praise flash, then an automatic move to the next question. The student never sees any of the marking. A passing Biology short answer (structured, 3 parts) behaved the same way: the feedback text, marks and teacher plan are discarded.
- **Second problem.** Marking took just over the 6 s threshold, so the "Marking your essay… Pick a game" overlay appeared. It stays up indefinitely until the student picks a game and loses, even though marking had already finished (`j8_essay_after_20s_390.png`, `j8_after_game_390.png`).
- **Where.** `/` → Free Practice → Bahasa Inggeris → Essay (`j8_essay_feedback_390.png`, `j8_essay_after_top_390.png`, `j2_sa_feedback_1366.png`).
- **Source.** `src/routes/index.tsx:1007-1029` (`if (isCorrect) { … advanceToNext() }` runs for every question type). The overlay logic is in `src/components/EssayMarkingCountdown.tsx` (useWaitGame holds the overlay until a loss).
- **Fix.** For `essay` and `short_answer` (or whenever `max_marks`/`essay_detail` is present), always show the graded feedback sheet and let the student tap Next. Only MCQ should auto-advance. When marking finishes before a game has been picked, clear the overlay immediately.

**B2. The SPM Exam timer only works on the first question.**
- **What happened.** The per-question deadline is stored as `sessionStorage['kp_exam_deadline_'+session_id]`, but `session_id` is the same for every question in a practice session (confirmed: the same id `0a7201a0…` across Q1–Q5).
- **Effect.** Q1 is timed correctly (90 s, then auto-submitted). Q2 inherits Q1's expired deadline, so it shows `0:00` straight away. Because `firedFor.current === sessionKey`, it never auto-submits either, which gives unlimited time under a "Proctored" banner.
- **Where.** `/` → SPM Exam → Start exam (`j6_exam_q3_zero_timer_390.png`).
- **Source.** `src/components/ProctoredExam.tsx:67` and `src/routes/index.tsx:1949` (`sessionKey={session?.session_id}`).
- **Fix.** Key the timer on a per-question id: the question hash, `shownQuestionNumber`, or `session_id + answered_count`. Reset `firedFor` for each question.

**B3. The AI tutor and other help stay available during the "Proctored SPM Exam".**
- **What happened.** The exam start screen promises "No hints, AI tutor or step-by-step help". In the running exam, the Ask Tutor button, the Concept Diagram, "Get My Study Report" and "Challenge Your Class" are all still on screen. I asked the tutor "Which option is correct?" during the exam and it coached me towards the answer.
- **Other effects.** Opening the tutor drawer did not cost a strike. After a timeout, the feedback sheet offers "Play to recover 🎮" and "Ask tutor".
- **Where.** `j6_exam_asktutor_390.png`, `j6_exam_tutor_answer_390.png`.
- **Source.** `src/routes/index.tsx:1745-1760` (the like/Ask Tutor row is rendered outside the `prefs.examMode` branch at :1947), plus the feedback sheet at :2440-2450.
- **Fix.** When `prefs.examMode && phase==='running'`, hide the tutor, diagram, coach and challenge cards and the penalty-game and tutor buttons in feedback.

**B4. Anyone can sign up as a teacher, or as an admin.**
- **What happened.** The live `handle_new_user()` trigger on project `opavfcpsxnntjylipbwl` inserts `COALESCE(raw_user_meta_data->>'role','student')`, so it trusts whatever the client sends. The `profiles_role_check` constraint allows `'admin'`, so a public `supabase.auth.signUp({options:{data:{role:'admin'}}})` with the anon key creates an admin.
- **How I verified it.** The temporary teacher was created this way. I did not create an admin.
- **Contradiction.** The hardened version that ignores the client role exists in `schema/c3_role_hardening.sql`, but it was written for the old Lovable project and never applied here.
- **Where.** DB trigger `on_auth_user_created` → `public.handle_new_user`. The signup form offers a Student/Teacher toggle (`src/routes/login.tsx:346`).
- **Why it matters.** For a ministry buyer this is a security finding, not a demo bug.
- **Fix.** Whitelist the role in the trigger: `CASE WHEN meta->>'role'='teacher' THEN 'teacher' ELSE 'student' END`, never admin. Preferably put teacher accounts behind approval.

### HIGH

**H1. Several backend endpoints are not routed through nginx, so their features are broken in production.**
- **What happened.** The nginx path list at `deploy/nginx-standalone.conf:44` and `:174` does not include `classroom/`, `perks/`, `writing_game_challenge`, `derive_accommodations` or `question_history`. On `api.skor.space` these fall through to the Nitro frontend and return a 404 HTML page, which the browser reports as a CORS failure.
- **Evidence.** Seen live: `GET /classroom/{id}/scoreboard` failed with a CORS error, so the classroom roster's REWARD SCORE column is empty and award points cannot work. curl confirmed `404 text/html` for all five prefixes, and all five exist in `app/main.py` (lines 1883, 4909, 5595, 5650, 6021, 8019, 8030).
- **What breaks.** The classroom scoreboard and awards, the Perk Shop purchase and use, the essay Writing Game, teacher-derived accommodations and question history.
- **Fix.** Add `classroom/|perks/|writing_game_challenge|derive_accommodations|question_history/` to both regexes.

**H2. Assigned AI quizzes always have answer A.**
- **What happened.** The AI Controller built a 5-question Photosynthesis quiz. All 5 stored correct answers were option A. I selected A for every question, without reading them, and scored 5/5.
- **Where.** `/assigned-quiz/{id}` (`j3_zzstudent_task_q1_390.png`, `j3_zzstudent_task_result_390.png`).
- **Source.** The quiz generator (teacher agent / `generate_quiz`) stores options in generation order. `src/routes/assigned-quiz.$quizId.tsx` renders them unshuffled.
- **Fix.** Shuffle options when saving, or shuffle per student when rendering and map the answer back. Practice MCQs already set `options_shuffled: true`.

**H3. After a correct answer, the identical question comes back.**
- **What happened.** After a correct Biology short answer, the next `start_session` returned byte-identical `question_data` (same session_id, same KBAT). Separately, Add Maths Q3 and Q5 were the same inverse-function question, relabelled from C4 to C5.
- **Where.** Feed (`j2_sa_feedback_1366.png`; payloads in the log).
- **Fix.** Exclude recently served question hashes when picking the next anchor (backend `studio_node` / anchor selection).

**H4. "Level Up" appears even when every answer is wrong.**
- **What happened.** The KBAT level stepped C2 → C3 → C4 → C5 while all five answers were wrong. Each change showed a green "↑ Level Up — Mengaplikasi" chip. "Level Up — Memahami" also appeared on the very first question.
- **Source.** Frontend `src/routes/index.tsx:691-695` celebrates any change in `kbat_level`. The backend sequences KBAT by `answered_count`, not by correctness.
- **Fix.** Only advance KBAT on correct answers, and only show the chip on an upward move after a correct answer.

**H5. Language switching is inconsistent, and Chinese is mostly missing.**
- **What happened.** There are two separate language states. The feed switcher offers only EN/BM, with no 中文, although the login page advertises "BM / EN / 中文". Choosing 中文 on the Dashboard leaves the dashboard, settings and leaderboard in English, while Home shows BM, carried over from the feed's earlier BM choice.
- **Mixed language in BM mode.** These banners stay in English: "Your Study Coach report is ready!", "Challenge Your Class", "Get My Study Report", "Dismiss", the "Game / SPM Exam" toggle, and subject names. EN mode shows BM labels such as "C2 · Memahami", "Level Up — Mengaplikasi", "🌏 SITUASI", "STIMULUS MATERIAL / BAHAN RANGSANGAN".
- **Screenshots.** `j7_feed_bm_390.png`, `j7_dashboard_zh_390.png`, `j7_home_zh_390.png`.
- **Source.** `src/components/LanguageSwitcher.tsx` (global i18n) versus the feed's `activeLanguage`/`languages` prop in `src/routes/index.tsx:1324`. Hard-coded strings are in the coach and challenge cards; `🌏 Situasi` is in `components/games/FlappyAnswerGame.tsx:330` and `CatchStarsGame.tsx:344`.
- **Fix.** Use one language source of truth and translate the remaining cards. Either ship 中文 everywhere or stop advertising it.

**H6. Every teacher sees "SMK Bukit Jelutong" as their school.**
- **What happened.** The teacher dashboard subtitle is hard-coded to a real school's name for every teacher. The audit teacher's school was "SMK Audit".
- **Source.** `src/lib/i18n.tsx:76,129,182` (`schoolMeta`). Screenshot: `j3_teacher_home_1366.png`.
- **Fix.** Use `profile.school`.

**H7. Leaving fullscreen during the exam is never detected.**
- **What happened.** `hadFullscreen` is a local variable that only becomes true on a `fullscreenchange` event after the listener attaches. Fullscreen is requested in `start()` before `phase` becomes `running`, so the listener misses it. Exiting fullscreen therefore logged no strike and showed no "Return to full screen" button. Tab-hide strikes and the 3-strike lock do work (`j6_exam_strikes_390.png`, `j6_exam_locked_390.png`).
- **Source.** `src/hooks/useProctor.ts:73-83`.
- **Fix.** Initialise with `let hadFullscreen = !!document.fullscreenElement`.

**H8. Content quality problems a ministry reviewer will notice in the first five minutes.**
- Raw Markdown and LaTeX show as text:
  - `**undefined**` in the question (`j2_stuckcoach_390.png`).
  - `f^{-1}(x)` in practice and Arena questions.
  - `*kopi*` / `*makcik*` in the game hook.
  - `**bold**` and `\(f^{-1}(x)\)` in tutor replies.
- A stimulus says "the graph of this function is shown below", but no graph appears.
- A question asks "What is contained in the QR code on the front cover of the textbook?" (Add Maths, C4), which is generated from textbook front matter.
- A hook story gives the answer away: "Inserting RM2 gives RM7" for "find the image of 2 under f(x)=3x+1".
- KBAT labels are wrong: trivial substitution and "find f⁻¹(x) of 2x+5" are labelled C5 Menilai.
- Mnemonic mismatches: Introduction to Biology plays a plasma-membrane mnemonic, and the English-subject mnemonic mixes BM and English ("Sahabat intim or just kenalan").
- Diagnostic feedback talks about the student in the third person ("A student might incorrectly assume…").
- Every misconception is just "Conceptual Gap".
- The essay model answer calls "a friend in need is a friend indeed" a "Malay proverb".
- Short-answer marking returned `marks_awarded:1, max_marks:null`. Its teacher plan says "4/4 marks" for a 6-mark question, "all seven" characteristics for a "list six" item, and praises "the correct equation", which I never wrote.
- On timeout (no answer), the feedback says "so you wrote 1/(2x+3)", which is invented.
- **Fix.** Render Markdown/KaTeX in question, option and tutor text. Run a content pass on the Add Maths Functions and Biology Introduction anchors that will be demoed. Give the blank/"No answer" path its own feedback template.

### MEDIUM

**M1. Refreshing mid-quiz loses everything, and Back leaves the app.**
- Refresh returns to "How do you want to study today?" and loses the typed answer and the chosen subject and question type (`j4_after_refresh_1366.png`).
- Browser Back from the practice feed leaves the site entirely (`about:blank`) because the mode select → feed transition pushes no history entry (`j4_after_back_1366.png`).
- **Source.** The view state lives in component state in `src/routes/index.tsx`.
- **Fix.** Put mode, subject, topic and type in search params, persist the draft answer in sessionStorage, and push a history entry when entering the feed.

**M2. A Live Arena question was skipped after "End round now".**
- **What happened.** All players had answered Q2 (1/1), but the round did not self-close, so I pressed "End round now". Students then received Q3 already in the "ROUND OVER · 0 players answered" state and never got to answer it. The final points show "1/2" for a 3-question match.
- **Other observations.**
  - When the match ends, the student screen still says "Stay here — the next round appears automatically" (`components/LiveQuizView.tsx:540`).
  - Dino battle: Space did not start a run in headless mode, so I could not judge the battle itself.
- **Screenshots.** `j3_arena_student_q3_390.png`, `j3_arena_final_student_390.png`.
- **Fix.** Close the round automatically when everyone has answered, and make "End round now" idempotent per round id.

**M3. "Add by name" in Add student is broken.**
- **What happened.** The RPC `search_students_by_name` returns 404 because it does not exist in the database. The UI then says "No students found for …".
- **Source.** `src/components/teacher/ClassroomsPanel.tsx:1091`.
- **Fix.** Apply the RPC migration, or hide name search and lead with the invite link and code, which works.

**M4. The floating "Command" button covers the AI Controller input.**
- At 390 px it covers the Send button and half the input (`j3_teacher_390.png`). At 1366x800 it also overlaps Send (`j3_ai_controller_quiz_1366.png`).
- On the phone, the teacher tabs are icons with no labels or aria-labels.
- **Source.** `src/components/CommandCentreFloat.tsx`.
- **Fix.** Hide the float on the AI Controller tab, or offset it.

**M5. The AI Controller is slow and its quiz output looks messy.**
- "Make a 5-question MCQ quiz" took 45 s (`POST /teacher/chat` took 45.2 s).
- The output showed four identical cards for an old 3-question quiz (`a157df97…`, created in August) plus the new 5-question quiz, and printed raw Quiz UUIDs.
- Assigning was quick (4 s), and the task reached the student immediately.
- **Fix.** Deduplicate the tool-result cards, hide raw IDs, and stream progress.

**M6. The Arena modal in light theme mixes dark and light colours.**
- The modal stays dark, but the lobby chip text (purple on purple), the PIN colour and the "Set" button switch to light-theme colours (`j5_light_arena_1366.png`).
- Light theme in general:
  - The game "How to play" heading is white on light grey (`j9_gamify_390.png`).
  - MCQ options stay forced dark (`div.dark`, intentional but heavy).
  - The exam paper badge "1 marks" is invisible on the black header (`j6_exam_running_light_390_full.png`).
- Otherwise the light-mode rework looks clean on home, feed, feedback sheet, StuckCoach, dashboard, settings and teacher Insights.

**M7. The exam can be turned against students on phones.**
- Strike events include `copy` and `context_menu`, so a long-press on a phone (which fires contextmenu) counts as a strike.
- At lock, the answer sheet with the correct answer slides over the "Exam locked" card (`j6_exam_locked_sheet_390.png`).
- `start_session` sends `sub_parts[].sample_answer` to the client, so the model answers can be read in devtools during a "proctored" exam.
- **Fix.** Drop `context_menu` as a strike on touch devices, suppress the feedback sheet when locked, and strip `sample_answer` from the client payload.

**M8. Anonymous `/admin` triggers a render loop.**
- Visiting `/admin` while signed out fires about 54 "Minified React error #185" (maximum update depth) messages. RouteGuard navigates to `/login` while `admin.tsx:102-104` navigates to `/`, and the two fight; it lands on `/` after 2.4–3.5 s.
- Anonymous pages also call `/teacher/ai_profile`, `/teacher/chat/history` and `/google/status`, which return 401 (CommandCentreFloat mounts before the auth redirect).
- **Source.** `src/routes/admin.tsx:100-104`, `src/routes/__root.tsx:210`.

**M9. Slow steps.**

| Step | Time |
|---|---|
| Magic-link sign-in → home | 6.2 s |
| `GET /teacher_insights?force_refresh=true` on teacher load | 12.4 s |
| Arena join by PIN | 5.4 s |
| `classroom_live/now` (polled) | regularly 3–4.7 s |
| `start_session` | up to 7.5 s on a subject/type change (often 1–3 s) |
| `submit_answer` | 2–5 s |
| Essay marking | 6.1 s (fast) |
| StuckCoach scaffold | 1.3 s |

Changing the question type fired `start_session` twice.

### POLISH

- **No 404 page for signed-out visitors.** Unknown URLs redirect silently to `/login` (`__root.tsx:210`); signed-in users get a proper 404.
- **`/join?code=123456` URL.** The URL is rewritten to `code=%22123456%22` (JSON-quoted search param, `j1_join_code_1366_light.png`).
- **Login page.**
  - No language switcher, although it advertises BM/EN/中文.
  - On phones the hero pitch is hidden entirely (`lg:` only).
  - The "Biology — Photosynthesis 75%" bar in the example dashboard renders empty.
- **Page metadata.** `og:image` points to a lovable.app preview image, and meta author is "KuasaPrestij". The offline link goes to a raw `kuasaprestij-offline-746801891568.asia-southeast1.run.app` URL (`src/lib/offlinePacks.ts:24`), which shows the old brand name.
- **Student home.** On laptop it is a narrow 512 px phone column in the middle of the screen (`j2_home_1366.png`). The profile banner is an empty grey gradient, and the avatar is clipped on the dashboard banner.
- **Dashboard.**
  - Win streak shows 0 while the feed shows 🔥1.
  - "0 of 179 topics mastered, 0% overall" for the demo student reads badly.
  - "79 questions answered today" did not match my activity (82 after my session).
- **Teacher Insights.** It shows "Top 5 Students" across all schools to a teacher with an empty class (anonymised, so fine for privacy, but odd). An empty chart throws SVG `<path d="Z">` console errors, and the roster is cached for 24 h, so a newly joined student shows "Active Students: -".
- **StuckCoach content.**
  - Step 3 quotes teacher-facing notes ("Students must understand that…") that do not fit the question.
  - Steps 1 and 2 just repeat the question.
  - The amber-200 title colour is fine in dark mode and acceptable in light mode.
- **Accessibility.** The accent colour buttons in Settings → Appearance have no labels. Settings has no language control at all.
- **Small text bugs.** "1 marks"; "Question 2" shown as the first exam question; an "UNDERSTAND · C2" chip duplicated next to "C2 · Memahami".

---

## Verified working (and the 5 best demo moments)

1. **Live Arena (teacher big screen plus phone join by PIN).**
   - QR code and 6-digit PIN; the lobby updates live.
   - Coloured Kahoot-style answer tiles on the big screen.
   - The phone shows "✓ Correct! +887 pts 🥇 Fastest in class!" within 2 s.
   - Separate question and game leaderboards; "Quiz champion" at the end.
   - Screenshots: `j3_arena_teacher_q1_1366.png`, `j3_arena_student_ans1_390.png`.
2. **AI Controller → assign → student, in about 1 minute.**
   - A plain-English request produces a solid, curriculum-correct Photosynthesis quiz.
   - "Assign to my class" shows a confirmation card with a class picker.
   - The task appears instantly on the student's home as "AI TASK", and the score is shown on submit.
   - Fix H2 first: the answers are all A.
3. **Wrong-answer feedback sheet (MCQ).**
   - Arrives in about 2 s with a diagnostic explanation, the correct answer and a worked "how to" method.
   - Offers "Play to recover 🎮" and "Ask tutor — why this answer?".
   - Looks good in both themes (`j5_light_feedback_390.png`, `j2_q1_feedback_390.png`).
4. **Proctored SPM Exam paper look.**
   - Real "KERTAS 1 — BAHAGIAN A" paper styling, a countdown clock and a strike counter.
   - Tab-switch warnings, 3-strike lock, and events posted to `/proctor/events`.
   - Bilingual start screen (`j6_exam_running_light_390_full.png`, `j6_exam_gate_bm_390.png`).
   - Demo only the first question until B2, B3 and H7 are fixed.
5. **Essay marking speed and depth (backend).** A 6 s turnaround with SPM band, score out of 50, strengths, improvements and a full model answer. It is only demo-able after B1, because today the student never sees it. Alternative while B1 is open: the StuckCoach "Need an idea to get started?" step-by-step reveal (1.3 s), or the adaptive game "steer through the correct answer" mini-game.

Also fine:
- Privacy and Terms pages (PDPA).
- Anonymised leaderboard.
- Offline page and the Cloud Run offline PWA: precache progress, a 3 MB question bank, and an optional 800 MB on-device AI.
- Role guards: a student is sent away from `/teacher` and `/admin`.
- Invite-link join with a "Joined ZZ Audit 4 Bestari!" toast.
- Classroom creation in 3 s.
- Logged-in 404 page.
- No horizontal overflow at 390 px on any page tested.

---

## Data touched / cleanup

**Temporary accounts, deleted.** Auth admin `DELETE` returned 200 for both; profiles were removed by cascade.
- teacher `zz-audit-teacher@example.test` — `e25eb50e-7c3d-483e-994a-463d47039b4d`
- student `zz-audit-student@example.test` — `5fd619ea-fbd0-4455-8274-ff8ba51975d1`

**Rows they created, deleted with the service key over PostgREST:**

| Table | Rows | IDs |
|---|---|---|
| `classroom_live_answers` | 2 | `916a5d72-a9c9-4bf8-aa65-e2d98af7742e`, `a4b1c610-dbfd-4896-b9b5-f9b7e9125c0d` |
| `classroom_live_keys` | 3 | — |
| `classroom_live_sessions` | 4 | `566b15d5…`, `982b3ca2…`, `f10da482…`, `f09402ec…` (arena `61f8d4c8…`) |
| `arena_pin_players` / `arena_pins` | 1 each | PIN `642613` |
| `assigned_tasks` | 1 | `11457c07-16cc-4be6-a7bb-1f5cab9a6198` |
| `classroom_members` | 1 | `4a3ce024-447d-412e-aff9-dd17a1decf3f` |
| `classrooms` | 1 | `57df952f-b0e8-4925-a4c2-d77b0fd0dec7` ("ZZ Audit 4 Bestari") |
| `teacher_chat` | 5 | — |
| `quizzes` | 2 | `e6b9c892-daac-4132-841b-78cb4f229deb` (Photosynthesis), `c79a2885-2143-4f5f-be70-a9c45566f714` (Arena Functions) |

**Verification query:** 0 remaining rows for either id in auth.users, profiles, classrooms, members, teacher_chat, live sessions and answers, arena pins and players, assigned_tasks, event_logs, quizzes and proctor_events. Zero `zz-audit-%` emails remain.

**Left in place.**
- Pre-existing quiz `a157df97…` (created August 2026), which the AI Controller reused.
- The test student's own practice activity, which comes from normal use:
  - about 13 answers in `event_logs`, plus mastery and score updates.
  - 1 proctor attempt with 8 `proctor_events` rows, which reached the 3-strike lock and may surface in a teacher's Proctor Report.
  - prefs `examMode` left as found (on).
- Local browser profiles (which held session tokens) and the password file were deleted from the scratchpad.

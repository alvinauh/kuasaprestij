# Skor / KuasaPrestij — Educational Content Audit (pre-KSTI pitch)

Date: 2026-12-10 · Read-only audit · Supabase project `opavfcpsxnntjylipbwl` (live; the self-hosted GCE migration is still at Stage 3, so the VPS still points here).
Method: read-only SQL via the Supabase MCP (`supabase_read_only_user`), plus one read-only REST export of `topic_anchors` (480 rows) analysed locally with Python. Nothing was written to the DB or the repo.

Scratchpad artefacts: `anchors.json` (raw export), `flat.json` (977 flattened questions), `issues.json`, `sample.txt` (the 60-question sample as reviewed), `near_dups.json`, `pattern_flags.json`.

---

## 0. Headline findings (pitch impact)

1. **The topic map is partly the wrong syllabus.** `KSSM_TOPICS_BY_FORM` (agents/orchestrator.py:1311) is what students pick from, and several subjects list old KBSM or wrong-form chapters:
   - **Sejarah Form 5** = Tamadun Awal Dunia, Tamadun Islam, Kesultanan Melayu Melaka, Perkembangan di Eropah. These are old KBSM Form 4 / KSSM Form 1–2 content. KSSM Sejarah T5 is about Malaysia: Kedaulatan Negara, Perlembagaan Persekutuan, Raja Berperlembagaan & Demokrasi Berparlimen, Pembentukan Malaysia, Dasar Luar, and so on. **A Sejarah teacher will spot this immediately.** Sejarah T4 lists only 5 topics and is missing most of Bab 3–10 (Pendudukan Jepun, Malayan Union/PTM 1948, Darurat, Pilihan Raya, Perlembagaan 1957, ...).
   - **Mathematics F5** = Gradient & Area under a Graph, Probability, Angles of Elevation, Lines & Planes in 3D, Plans & Elevations. All of these are KBSM/lower-form topics. KSSM Maths T5 is Variation, Matrices, Insurance, Taxation, Congruency/Enlargement, Trig graphs, Dispersion (grouped), Mathematical Modelling. **Mathematics F4** includes "Patterns and Sequences" (Form 2) but is missing Quadratic Functions, Network/Graph Theory, Dispersion, Probability of Combined Events and Financial Management. The DSKP in `syllabus_embeddings` (Mathematics form 4) *does* contain Graph Theory, which confirms the drift.
   - **Physics F4** contains "Force and Motion II", which is the F5 chapter 1. **Chemistry F5** contains Rate of Reaction and Manufactured Substances, which are F4 chapters. **Add Maths** F4 is missing Solution of Triangles and Index Numbers, and F5 is missing Circular Measure, Linear Programming and Kinematics.
   - Science F4 lists Cell as a Unit of Life, Matter, Biodiversity and Microorganisms. These look like lower-secondary chapters and need checking against the Sains T4 DSKP.
2. **Form 5 has almost no reviewed content.** 124 of about 150 F5 subject×language slots have **zero cached questions**, so the first student in each gets a live LLM question that only the automated gate checks. Much existing F5 content is **tagged `form_level=4`** (Nuclear Physics, Electrochemistry, Thermochemistry, Carbon Compound, Variation, Transport in Plants, Photosynthesis, ...). It exists, but it is invisible to F5 students.
3. **Forms 1–3 are not supported at all.** `KSSM_TOPICS_BY_FORM` only has keys 4 and 5. DSKP embeddings exist for F1–3, but there are 0 topics and 0 questions. This is fine if the product is pitched as SPM (F4–5) only, but say so explicitly.
4. **About 1 in 4 sampled served questions is wrong or doubtful.** In 60 stratified questions: 4 have a wrong or invalid key (6.7%) and 11 are doubtful (18%). Examples are in §3.
5. **Student-facing feedback is often teacher-voice.** About 21% (31/148) of MCQ feedback shown to students starts "Students may… / A student might… / This distractor tests…". This is the stored `distractor_rationale` echoed back to the student. Some feedback is in the wrong language or incoherent (§4).
6. **The SPM format does not match for Add Maths.** 100% of the 58 Add Maths questions are MCQ, but SPM 3472 has **no** objective items (SPM_FORMAT_GUIDE.md:17 and :187 say so themselves).

The good news: the rate-limit placeholder junk is gone, structural validity is near 100%, and dead-domain media is cleaned up.

---

## 1. Coverage matrix

### 1a. Cached question inventory (all `topic_anchors` rows, by the row's `subject` label)

977 questions in 480 rows (480 anchor slots + 648 bank items, minus null anchors). The SQL is below. The labels are messy: there are 23 distinct subject strings, including duplicates such as `Biologi`/`Biology`, `Kimia`/`Chemistry`, `Matematik`/`Mathematics`, `History`/`Sejarah`, a pseudo-subject `KSSM`, and the language codes `ms`/`en` besides `Bahasa Melayu`/`English`.

| subject | F | lang | topics | questions | MCQ | MCQ usable (4 opts + key∈opts) | short/essay |
|---|---|---|---|---|---|---|---|
| Biology | 4 | BM | 29 | 120 | 97 | 97 | 23 |
| Biology | 4 | EN | 29 | 126 | 102 | 102 | 24 |
| Physics | 4 | BM | 16 | 70 | 57 | 57 | 13 |
| Physics | 4 | EN | 16 | 70 | 55 | 54 | 15 |
| Chemistry | 4 | BM / EN | 14 / 15 | 32 / 35 | 29 / 32 | 29 / 32 | 3 / 3 |
| Chemistry | 5 | BM / EN | 1 / 1 | 1 / 3 | | all | 0 |
| Additional Mathematics | 4 | BM / EN | 13 / 10 | 31 / 26 | all | all | **0** |
| Mathematics | 4 | BM / EN | 12 / 15 | 15 / 31 | all | all | 0 |
| Mathematics | 5 | EN | 5 | 5 | 5 | 5 | 0 |
| Bahasa Melayu | 4 | BM | 21 | 51 | 44 | 44 | 7 |
| Bahasa Melayu | 5 | BM | 10 | 21 | 21 | 21 | 0 |
| Bahasa Melayu | 4 | EN (!) | 5 | 5 | 0 | 0 | 5 (2 empty) |
| Bahasa Inggeris | 4 | EN / BM | 22 / 11 | 45 / 12 | 39 / 12 | all | 6 / 0 |
| Bahasa Inggeris | 5 | EN / BM | 20 / 6 | 22 / 6 | all | all | 0 |
| Bahasa Cina | 4 | ZH / BM / EN | 6 / 12 / 11 | 11 / 12 / 11 | all | all | 0 |
| Sejarah | 4 | BM / EN | 10 / 9 | 20 / 15 | all | all | 0 |
| Sejarah | 5 | BM / EN | 2 / 2 | 5 / 3 | all | all | 0 |
| History | 4 | BM / EN | 2 / 2 | 4 / 2 | all | all | 0 |
| Science | 4 | BM / EN | 10 / 10 | 15 / 17 | all | all | 0 |
| Sains | 4 / 5 | BM (+2 EN) | 7 / 8 | 8+2 / 8 | all | all | 0 |
| Geografi | 4 | BM / EN | 7 / 7 | 8 / 15 | all | all | 0 |
| Pendidikan Moral | 4 | BM / EN | 7 / 7 | 8 / 12 | all | all | 0 |
| Prinsip Perakaunan | 4 | BM / EN | 6 / 6 | 8 / 10 | all | all | 0 |
| Pendidikan Muzik | 4 | BM / EN | 6 / 6 | 6 / 9 | all | all | 0 |
| Pendidikan Seni Visual | 4 | BM / EN | 6 / 6 | 7 / 8 | all | all | 0 |
| KSSM (pseudo) | 4 | EN | 5 | 13 | 11 | 11 | 2 |
| Biologi/Kimia/Matematik (dup labels) | 4–5 | BM/ms/EN | 1 each | 12 | | all | 0 |

### 1b. What a student can actually reach (offered topic list × language), cached usable MCQs

Serving looks up `topic_anchors` by `(topic, language, form_level)` (app/main.py:371). Only 541 of the 977 questions sit on a topic/form that appears in the student topic picker. The other 436 (237 rows) are "orphans": they are reachable only through free-text topics, teacher tasks, the feed or the export. Form 5 content is mostly in these orphans because it is mis-tagged as form 4.

| Subject | Form | Topics offered | EN topics w/ ≥1 MCQ | EN MCQs | BM topics w/ ≥1 MCQ | BM MCQs | ZH MCQs |
|---|---|---|---|---|---|---|---|
| Physics | 4 | 7 | 7/7 | 25 | 7/7 | 29 | – |
| Biology | 4 | 15 | 15/15 | 54 | 15/15 | 58 | – |
| Chemistry | 4 | 6 | 6/6 | 17 | 6/6 | 18 | – |
| Science | 4 | 6 | 6/6 | 12 | 6/6 | 9 | – |
| Additional Mathematics | 4 | 8 | 8/8 | 28 | 8/8 | 19 | – |
| Bahasa Melayu | 4 | 14 | (n/a) | – | 14/14 | 26 | – |
| Bahasa Inggeris | 4 | 15 | 15/15 | 30 | (n/a) | – | – |
| Bahasa Cina | 4 | 7 | – | – | – | – | 9 (5/7 topics) |
| Sejarah | 4 | 5 | 5/5 | 11 | 5/5 | 11 | – |
| Geografi | 4 | 4 | 4/4 | 12 | 4/4 | 4 | – |
| Pendidikan Moral | 4 | 4 | 4/4 | 7 | 4/4 | 5 | – |
| Mathematics | 4 | 6 | 5/6 | 9 | 6/6 | 8 | – |
| Prinsip Perakaunan | 4 | 3 | 3/3 | 7 | 3/3 | 4 | – |
| Pend. Muzik / PSV | 4 | 3 / 3 | 3/3 | 6 / 5 | 3/3 | 3 / 3 | – |
| **Physics** | **5** | 6 | **0/6** | 0 | **0/6** | 0 | – |
| **Biology** | **5** | 11 | **0/11** | 0 | **0/11** | 0 | – |
| **Chemistry** | **5** | 7 | **0/7** | 0 | **0/7** | 0 | – |
| **Science** | **5** | 6 | 0/6 | 0 | 0/6 | 0 | – |
| Additional Mathematics | 5 | 5 | 3/5 | 3 | 0/5 | 0 | – |
| Bahasa Melayu | 5 | 14 | (n/a) | – | 5/14 | 10 | – |
| Bahasa Inggeris | 5 | 8 | 8/8 | 10 | (n/a) | – | – |
| Bahasa Cina | 5 | 6 | – | – | – | – | 0 |
| Sejarah | 5 | 5 | 1/5 | 2 | 1/5 | 2 | – |
| Geografi / Moral / Maths / PP / Muzik / PSV | 5 | 3/3/6/3/3/3 | 0 (Maths 2/6) | 0 (Maths 2) | 0 | 0 | – |

Totals over the offered map: 195 topics. Cached MCQs reachable: EN 247, BM 229, ZH 9. **Median is about 2 questions per topic per language**, which is thin for "adaptive practice". Anything uncached is generated live: there is latency, and only the automated gate (`agents/question_validator.py`) reviews it.

### 1c. Gaps vs the full upper-secondary KSSM subject list

| Subject | Status |
|---|---|
| BM, BI, Sejarah, Matematik, Sains, Add Maths, Fizik, Kimia, Biologi, Geografi, Pend. Moral, Prinsip Perakaunan, Bahasa Cina, Pend. Muzik, PSV | Offered for F4/F5. F4 is mostly cached; F5 is mostly empty or wrong-syllabus (see above) |
| **Pendidikan Islam** | **Absent.** It is a core SPM subject for Muslim students, about 2/3 of candidates. Biggest subject gap for a Malaysian institution |
| **Ekonomi, Perniagaan, Asas Sains Komputer / Sains Komputer** | Absent |
| Sains Tambahan, Kesusasteraan Cina, "General Elective" | Hidden as "Core Material" placeholders (A3b). The old question sessions still show `Core Material` topics served 9× each |
| Kesusasteraan Melayu Komunikatif, Literature in English, Bahasa Arab, Bahasa Tamil, Pendidikan Syariah Islamiah, GKT, Reka Cipta, Pertanian, Sains Sukan | Absent |
| Forms 1–3 (PT3/PBD subjects) | Absent entirely |
| Bahasa Cina | Only 9 Chinese-language MCQs across 5 F4 topics, and 0 for F5. "Bahasa Cina" rows exist in BM/EN with odd mixes (see §2) |

---

## 2. Junk

| Check | Count (of 977 q / 480 rows) | Reachable via picker | Notes |
|---|---|---|---|
| Rate-limit / "System error fallback" / "try again" text | **0** | 0 | The ~1,145 placeholders noted in memory are **gone**. The bank now holds 977 questions in total. The Oct-23 purge (A3) removed 265 more |
| Options exactly `A/B/C/D` or letter-only | **0** | 0 | |
| Template text ("option A text") | 0 | 0 | |
| Empty question text | 2 | 0 | `744fade1…:bank:0` (question/options `null`), plus one more. Both in "Bahasa Melayu / English" rows |
| MCQ without exactly 4 options | 1 | 0 | |
| Empty option | 0 | | |
| Duplicate options within a question | 0 | | |
| Answer key not among options | 1 (Physics EN F4) | 0 | Structurally almost clean: the A3 gate works |
| Key stored as a bare letter | 0 | | |
| "All/none of the above" | 0 | | |
| Exact-duplicate question in the same topic | 5 | 4 | |
| Near-duplicate (≥75% token overlap, same key) in one bank | 9 pairs | | e.g. "basic building block of all matter" ×3 in `e5c40f0b…` (EN) and ×2 in `135f6213…` (BM); "nukleus dalam sel pundi embrio" ×3 in `dd55e689…` |
| CJK text in a BM/EN non-Chinese row | 0 | | |
| BM row with English terms ("Diagram 1", "Potential difference", "Mitochondria", "Which/What") | 12 | | e.g. `f3da86e7…:bank:1`: a BM physics question with the option "Potential difference V (V) merentasi konduktor" |
| EN row with BM terms / topic names | 2 + many topic names | | Sessions run "Fizik - Daya dan Gerakan" and "Sel dan Struktur Sel" in **English** |
| Non-standard language codes (`ms`, `en`) | 4 rows | 0 | Duplicates of the BM/EN rows |
| Rows with no questions at all | 39 rows | | Fall through to live generation |
| `diagram_svg` fails a strict XML parse | 19 rows | | Browsers may still render them partially; needs a visual check. 430/480 rows have a diagram |
| Diagram is topic-level, not question-level | systemic | | 106 questions say "Diagram/Rajah/graph below…" and 28 cite a specific textbook figure ("Rajah 6.13") that the app does not have. They show the generic topic SVG instead. For example, S1 says "the graph below shows a piecewise function…" but the SVG is an unrelated graph labelled A(0,1) |
| Dead media (cdn.kuasaprestij.tech / kuasa.tech) in rows or question JSON | **0** | | Cleaned in A4 |
| Questions about the syllabus document itself ("which topic is NOT in Learning Area 25.0") | 7 | | Pointless for students and looks auto-generated to teachers |

**Served to students:** placeholders reached `quiz_sessions.current_draft` 7 times (+5 with A/B/C/D options) and `prefetched_draft` 78 times historically. The last one was **2026-07-10**, and there have been **0 since the 2026-10-23 gate**. `event_logs` contains 0 placeholder questions.

**Subject/language mislabelling (pitch-visible):**
- "Bahasa Cina" rows in BM hold **BM grammar** questions (`d60c2f94…:anchor:0` and `70a3d212…:anchor:0` on BM passive voice). "Bahasa Cina" rows in EN mix English stems with Chinese options (`bc910606…`, `d0bec3a8…`). `5ed42d79…:anchor:0` puts spaces between Chinese words in its options ("Lina 已经 把 昨天的作业 完成了"). Kesusasteraan Cina content (`f58b339b…`) is filed under Bahasa Cina.
- The `topic_anchors` key has no `subject` column, so one topic row can be shared across subjects (known limit A3b). The `KSSM` pseudo-subject row `f904728d…` (Kinematics) includes a question asking which KSSM topic covers kinematics.

**Answer-length bias.** This is the rate at which the correct option is the unique longest. Chance is about 25%.

| Subject | Correct = longest |
|---|---|
| **Bahasa Melayu** | **63%** (41/65) |
| **Bahasa Inggeris** | **52%** (41/79) |
| **Pendidikan Moral** | **50%** (10/20) |
| **Sejarah** | **49%** (21/43) (History label: 4/6) |
| Pendidikan Seni Visual | 40% |
| Science | 38% |
| Geografi | 30% |
| Sains | 28% |
| Bahasa Cina | 26% |
| Biology, Chemistry, Prinsip Perakaunan | 22% |
| Physics | 13% |
| Mathematics | 12% |
| Pend. Muzik | 7% |
| Add Maths | 5% |
| **Overall** | **28%** (247/874) |

The humanities and languages are strongly biased: a test-wise student scores about 50–60% by always picking the longest option. STEM is fine.

**Other data/code bugs found along the way:**
- `agents/orchestrator.py:2993` truncates `correct_answer` to 20 chars when logging (`[:20]`). In `event_logs`, 70 rows have a 20-char key, and 67 rows have `correct_answer ∉ options_json`. As a result, the teacher "Wrong answers" dropdown shows keys like "They act as a crucia" or "Jabatan Kebajikan Ma" and cannot highlight the right option. This is still active: the latest such row is 2026-11-23.
- `/api/v1/questions` (app/main.py around line 6735) treats `options` as a dict (`opts.get("A")`) and reads `correct_letter`. Bank options are **lists** and there is no `correct_letter`, so the export would raise or return empty options. **Do not demo the question-export API to KSTI before fixing this.**
- KBAT labels: there are **121 distinct `kbat_level` strings** (Menganalisis / Analyzing / Analysis / Analisis / C4 / 分析 / "2 - Understand" / "Apply (Performance Level 3)" ...). Any KBAT analytics built on them is unreliable.

---

## 3. Correctness — stratified sample of 60 served MCQs

The sample was drawn with a fixed seed (20261210) from cached MCQs with 4 options: Add Maths 8, Maths 7, Physics 7, Chemistry 6, Biology 7, Science 4 + Sains 2, Sejarah 8, Geografi 2, PP 2, BM 3, BI 3, Moral 1. Full text is in `sample.txt`. I solved every item myself.

**Result: 4 wrong/invalid key (6.7%) + 11 doubtful (18.3%), so 25% are defective. 8 more have cosmetic issues.** This matches the Oct-23 QA audit's "~1 in 4", so the gate has not reduced the defect rate of what is already cached.

### Wrong (must fix or purge)
| # | id | Subject | Problem |
|---|---|---|---|
| S14 | `6980073d-2da7-4a2c-bc37-d757435d9383:anchor:0` | Maths F5 Probability | **Two correct options.** The key is 2/15, and the distractor "12/90" is also 2/15 (it is the unsimplified (4×3)/(10×9)). |
| S33 | `6dfafbb6-68ea-4c6a-b50f-3d344cfba16c:anchor:0` | Biology F4 Digestion | Key is **Jejunum** for the main absorption site. The KSSM/SPM answer is **ileum**, and that is listed as a distractor. Any Biology teacher will mark this wrong. |
| S18 | `3dc3aaa8-ba73-47a3-a692-999c7f7f5735:bank:2` | Physics F4 Gravitation | The object is moved to r = R/2, which is **inside the Earth**. The key "g quadruples" applies GM/r² outside its validity; for uniform density, g halves. The premise is physically wrong. |
| S1 | `4feb4f4f-95e8-4f3e-9eac-7ece87144db5:bank:0` | Add Maths F4 Functions | The key `g(x) = 1/(x−2) if x ≤ 2` is **undefined at x = 2**, so the key is not a valid function. The stem says "graph below" but the diagram shown is unrelated. Students have answered this question (event 97f287f2). |

### Doubtful (needs teacher review)
| # | id | Problem |
|---|---|---|
| S15 | `fe885484-ad48-410f-b061-57e042635db4:bank:1` | "compressed by a factor of 1/4" vs a distractor "stretched by a factor of 1/4". The difference is a terminology trap, not maths. |
| S20 | `b3bfeebb-8ec3-4843-b7d3-8ab381ad29f7:bank:4` | Cites "Rajah 6.13" (a textbook figure) that the app does not show. |
| S21 | `33409222-0f45-403c-9484-99b61f5b4f52:bank:3` | Ripple tank: "frequency constant, wavelength varied → speed doubles". In one medium, speed is fixed by depth and λ cannot be varied independently. The premise is confused. |
| S22 | `f3da86e7-3fb9-4dfc-be37-bc0c1dd82934:bank:1` | BM question with an English option ("Potential difference V…"). The keyed option is visibly the "odd one out" by language. V also affects F indirectly through I, so the key is arguable. |
| S25 | `e085c040-b050-424b-9b8d-910acd16ca9e:bank:0` | Topic is "Mole Concept" (F4) but the question is heat of neutralisation (F5 Thermochemistry). Off-topic. |
| S42 | `ca965593-ac9c-4e5d-ab8d-eafebea1a46f:bank:2` | Topic "Malaysia Merdeka" (F5) but the content is about traditional Malay kingdoms. The keyed "effect" is speculative. |
| S44 | `4e36c284-c7a1-4714-9282-8af2dacf1053:bank:0` | "KMM diharamkan oleh British". KMM was banned by the Japanese (1942); the British arrested its leaders in 1940. Also, "API dan PKMM" is defensible since API was PKMM's youth wing that carried Melayu Raya. |
| S45 | `b7d1b682-b89d-405a-8ffd-1d0e821ee95d:bank:1` | The rationale says "Negeri Sembilan terletak di pedalaman, jadi bukan di pesisir pantai", but NS has a coastline (Port Dickson). Off-topic for "Malaysia Merdeka". |
| S48 | `78feb610-73d1-49a7-984e-0611a1a20df0:bank:0` | Calls Negeri Sembilan a "Malay Sultanate" (its ruler is the Yang di-Pertuan Besar). Kedah and Kelantan were Melaka vassals, so the premise is muddled. |
| S49 | `53ea3506-0534-44f5-bf53-3c10f15c30a0:bank:0` | Stalingrad: the key "menamatkan penguasaan Jerman ke atas Caucasus" is weak (the textbook reason is the loss of initiative on the Eastern Front). The distractors are absurd ("Kemenangan Jepun di Stalingrad"). Also an old-KBSM topic. |
| S54 | `de7c5e15-ec6c-4d4b-9e76-261d77f72b92:anchor:0` | "KOMSAS: Cerpen", but the question uses a 2-sentence invented passage, not a KOMSAS text. The keyed "theme" is a guess. Teachers expect the actual anthology texts. |

### Cosmetic or minor
- S23/S24/S28 `e5c40f0b-4369-47fe-beaa-3b22fffae53f:bank:1/2/3`: the same question three times in one bank.
- S30 `3eaf1a11-0513-4790-a8f6-325e0cb6dede:bank:2`: a syllabus-structure trivia question.
- S31 `5c308793-5592-4c8e-8463-e29734a3e14e:bank:1`: says "Antara tiga molekul" but has four options, and one distractor is "tidak berkutub, bercas ion", which is self-contradictory.
- S34 `c3ac3db7-6322-4a48-acda-2817e1b66e4b:bank:1`: the key is the English word "Mitochondria" in a BM question.
- S35 `380e4965-0743-4d3e-ab5a-5aa235bfd978:bank:3`: typo "ber terusan".
- S37 `6d7a775f-cf7b-48ce-bf69-07306d84ef9d:anchor:0`: the explanation says "matches the first option", but after the shuffle the key is the 2nd. This is systemic: `why_correct` text referring to positions breaks under `options_shuffled`.
- S56 `fd7429fc-2d51-46d0-81ec-7fa1c3ac344b:bank:1`: the rationale claims "seloka berima a-a-a-a" (seloka has no fixed rhyme).
- S16 / S50: topic names in BM on English rows.

Clean items included S2–S13, S17, S19, S26, S27, S29, S36, S38–S41, S43, S46, S47, S51–S53, S55, S57–S60. Maths and Add Maths arithmetic was right in every case except S1 and S14. **Sejarah is the weakest subject (5 of 8 sampled are doubtful)**, followed by Physics (3 of 7).

---

## 4. Evaluator quality (event_logs)

Real usage is small: there are 488 events in total, 485 MCQ, **only 1 short answer and 2 essays ever**, and 148 have feedback. I reviewed all 3 open-ended events and 29 recent wrong-MCQ feedbacks. The SQL is below.

**Correct/incorrect judgement:** this is deterministic for MCQ, so it is correct as long as the key is correct. However, S1's flawed key has been served and marked. For the 3 open-ended answers (a 3-word "I don't know" essay, an "I don't know" Sejarah essay, and gibberish short answer "(a) 64/2/ (b) 5tg"), all were correctly marked incorrect.

**Problems:**
1. **Teacher-voice feedback shown to students.** 31/148 (21%) begin "Students may… / A student might… / Some students… / Learners might… / This distractor tests whether students…". The `feedback` field is rendered to the student (frontend `routes/index.tsx:2395`). Examples: `1d7aec66…` "While this value is valid… This distractor tests whether students correctly identify…" and `fb406b7c…` "Students may misclassify JKM as an NGO…". The newer feedback ("You chose molecules because…", e.g. `00fd4e23…`, `97f287f2…`) is student-facing and good, so this is a legacy issue that is still present in the cached `distractor_rationale` objects.
2. **Wrong language.** The Sejarah BM essay (`2a83050e…`) was marked with English feedback that mixes in BM marking terms ("You did not provide any isi… write at least five isi with a fakta, huraian and a named contoh"). For `3f2c1bd8…`, the feedback is English while the root cause/intervention is BM. BI questions cite BM textbook terms ('Sahabat Karib', 'Sahabat Intim') in English feedback (`eb627cdb…`, `a2013c6e…`).
3. **Incoherent or wrong feedback.**
   - `eeb5a45a…` (BM, f(x)=2x−5=9, student chose 5): "menambah pemalar 5… mendapat 14 dan tersilap membahagi 2 untuk mendapat 7, atau terus memilih 5". This describes the correct method as the error.
   - `54f3b234…` root cause: "persamaan asal sepatutnya 2x + 5 = 9 memberi… x = 2, jadi jawapan betul x = 7". The function is misstated (it is 2x − 5) and the sentence is self-contradictory. A teacher reading the insight panel would lose trust.
4. **Teacher-jargon in teacher fields is fine:** root_cause and intervention ("Run a 'Denominator Detective' activity…") only appear in teacher views (FlaggedStudentCard, WrongAnswersDropdown). The essay feedback is in good shape: it is short, names the gap and gives a next step.
5. **Short-answer prompt quality:** `3d434437…` uses "bentuk vertex" and "grafik". These are Indonesian-flavoured terms; KSSM uses "bentuk verteks" and "graf".
6. **Truncated keys in event_logs** (see §2) make the teacher's wrong-answer view look broken.

The open-ended sample (n=3) is too small to judge essay-marking accuracy on real answers. Before the pitch, run 5–10 genuine mid-quality SPM essays (BM, BI, Sejarah) through `/submit_answer` and have a teacher rate the marks.

---

## 5. KBAT / HOTS

- **Label distribution** (normalised from 121 raw strings): C1 93, C2 134, C3 364, C4 309, **C5 22 (2.3%)**, **C6 8 (0.8%)**, unparseable 47 (some in Chinese: 分析, 理解, 应用). The SPM KBAT target is about 20–30% at C4–C6 in many papers. The labels claim 34% C4+, but see below.
- **Manual check of the 23 sampled items labelled C4+ (Menganalisis/Analyzing/Menilai):**
  - **5 are genuinely higher-order** (22%): S8 comparing quadratic coefficients via a shared vertex, S13 collinearity from vectors, S37 data-to-conclusion, S53 current vs quick ratio inference, S57 evaluate tourism outcome.
  - **9 are procedural application** (C3): S7 log₄8, S11 solving sin θ = −0.5, S12 completing the square, S14 a basic probability product, S51, S52 a basic journal entry, S54, S58, S59.
  - **9 are recall or understanding mislabelled as analysis** (39%): S27, S29, S35, S40, S43, S44 "which two organisations continued Melayu Raya", S46, S49, S60 "which value should Ali show".
- **Conclusion:** most "KBAT" items are C2–C3 with a scenario wrapper. The scenario stimulus is often decoration: S24's oxygen-molecule stimulus has nothing to do with "what is the basic building block". Real C4–C6 items, meaning multi-step data interpretation, evaluating claims, or designing an experiment, are rare, and almost absent in Sejarah, Moral and BM, where SPM KBAT matters most. The `KbatProgressBar` will therefore overstate how far a student has progressed up Bloom's levels.

---

## 6. Top recommended fixes, ranked by pitch impact

1. **Fix the syllabus map before anyone from KSTI clicks Sejarah or Maths F5.** Rewrite `KSSM_TOPICS_BY_FORM` from the DSKP: Sejarah T4 (10 chapters) and T5 (10 chapters), Maths T4/T5, Physics F4/F5 (move "Force and Motion II"), Chemistry F4/F5 (move Rate of Reaction and Manufactured Substances), Add Maths (add the missing chapters), and check Science/Geografi T4–T5. Then **re-tag the orphan F5 rows** from form_level 4 to 5 (Nuclear Physics, Electricity, Electrochemistry, Thermochemistry, Carbon Compound, Variation, Transport in Plants, Photosynthesis, ...) so that existing content fills the F5 gaps.
2. **Purge or fix the 4 wrong items and pre-review the demo path.** S14 (`6980073d…:anchor:0`), S33 (`6dfafbb6…:anchor:0`), S18 (`3dc3aaa8…:bank:2`), S1 (`4feb4f4f…:bank:0`), plus the 11 doubtful. Then have a subject teacher (or Claude with a strict rubric) read **every** cached question for the subjects that will be demoed. At about 2 per topic, that is only around 500 items. Prioritise Sejarah (the worst sample) and Biology (the most items).
3. **Make student feedback student-facing and in the session language.** Rewrite the 31+ "Students may…" distractor rationales into second person. Force the feedback language to equal the session language, including for essay marking. Fix the `[:20]` truncation at orchestrator.py:2993 so the teacher wrong-answer view shows full keys.
4. **Fill Form 5 and Pendidikan Islam, or scope the pitch explicitly.** Either pre-generate and review about 5 questions per F5 topic per language (gated) and add Pendidikan Islam / Ekonomi / Sains Komputer, or pitch as "F4 SPM core subjects, F5 rolling out". Do not let a live demo hit an empty F5 slot: that gives an unreviewed live generation with several seconds of latency.
5. **Remove test-wise cues and real-KBAT drift.** Rebalance option lengths in BM/BI/Sejarah/Moral (50–63% longest-correct), for example by adding a gate rule that rejects an item when the key is ≥1.3× the longest distractor. Normalise the 121 KBAT labels to C1–C6. Re-label or regenerate the C4+ items that are actually recall. For Add Maths, add the no-options short-answer type that SPM 3472 actually uses. Secondary: dedupe the 9 near-duplicate pairs, delete the 7 syllabus-trivia items, drop "Rajah x.y" textbook-figure references (28), clean the Bahasa Cina rows that hold BM grammar, and fix `/api/v1/questions` before showing the integration API.

---

## SQL used

```sql
-- inventory / coverage by stored subject (§1a)
with q as (
 select a.id, a.subject, a.topic, a.form_level, a.language, 'anchor' src, 0 idx, a.anchor_question qj
 from topic_anchors a where a.anchor_question is not null and jsonb_typeof(a.anchor_question)='object'
 union all
 select a.id, a.subject, a.topic, a.form_level, a.language, 'bank', e.i, e.v
 from topic_anchors a, jsonb_array_elements(case when jsonb_typeof(a.question_bank)='array' then a.question_bank else '[]' end) with ordinality e(v,i)
), f as (
 select *, coalesce(qj->>'question_type','mcq') qt,
 case when jsonb_typeof(qj->'options')='array' then jsonb_array_length(qj->'options') else 0 end nopt,
 case when jsonb_typeof(qj->'options')='array' then (qj->'options') ? (qj->>'correct_answer') else false end key_in
 from q)
select subject, form_level, language, count(distinct topic) topics, count(*) total_q,
 count(*) filter (where qt='mcq') mcq, count(*) filter (where qt='mcq' and nopt=4 and key_in) mcq_ok,
 count(*) filter (where qt<>'mcq') non_mcq
from f group by 1,2,3 order by 1,2,3;

-- placeholders ever served (§2)
select count(*) total,
 count(*) filter (where current_draft::text ilike '%rate limit%' or current_draft::text ilike '%System error fallback%' or current_draft::text ilike '%try again in 1 minute%') cur_fallback,
 count(*) filter (where current_draft->'options' = '["A","B","C","D"]'::jsonb) cur_abcd,
 count(*) filter (where (current_draft::text ilike '%rate limit%' or current_draft->'options' = '["A","B","C","D"]'::jsonb) and created_at > '2026-10-23') after_gate,
 max(created_at) filter (where current_draft::text ilike '%rate limit%') last_fallback,
 count(*) filter (where prefetched_draft::text ilike '%rate limit%') pre_fallback
from quiz_sessions;

select count(*) n,
 count(*) filter (where question_text ilike '%rate limit%' or options_json = '["A","B","C","D"]'::jsonb) junk,
 count(*) filter (where options_json is not null and correct_answer is not null and not (options_json ? correct_answer)) key_not_in_opts
from event_logs;

-- evaluator sample (§4)
select id, subject, topic, question_type, is_correct, left(question_text,220) q, correct_answer, left(student_answer,300) sa,
 left(feedback_text,700) fb, error_category, left(root_cause,200) rc, left(intervention,200) iv, source, created_at::date
from event_logs where feedback_text is not null and feedback_text<>''
order by (question_type<>'mcq') desc, is_correct, created_at desc limit 32;

select count(*) filter (where e.feedback_text is not null) fb_rows,
 count(*) filter (where length(e.correct_answer)=20) ca_len20,
 count(*) filter (where e.feedback_text ~* '^(students|some students|a student|learners|this distractor|the student)'
                   or e.feedback_text ~* '^(sesetengah pelajar|pelajar mungkin|pelajar melakukan)') third_person_fb
from event_logs e left join quiz_sessions s on s.id=e.session_id where e.feedback_text is not null and e.feedback_text<>'';

-- DSKP cross-check (§0)
select metadata->>'subject' s, metadata->>'form' f, count(*) n,
 bool_or(content ilike '%graph theory%' or content ilike '%teori graf%') graph_theory,
 bool_or(content ilike '%dispersion%' or content ilike '%serakan%') dispersion,
 bool_or(content ilike '%patterns and sequences%' or content ilike '%pola dan jujukan%') patterns
from syllabus_embeddings where metadata->>'subject' ilike any(array['%math%','%sejarah%']) group by 1,2;

-- recent sessions by topic (orphan-topic usage)
select topic, subject, language, question_type, count(*) n, max(created_at) last
from quiz_sessions where created_at > now() - interval '90 days' group by 1,2,3,4 order by n desc limit 40;
```

The per-question checks (offered-topic reachability, junk patterns, language heuristics, answer-length bias, near-duplicates, KBAT normalisation, SVG XML parse) were done in Python on the REST export. The scripts are `an.py`, `cov.py` and `samp.py` in the scratchpad.

## Appendix A — Machine-detected bad ids (topic_anchors)
Question id format: `<topic_anchors.id>:<anchor|bank>:<index>` (bank index is 0-based position in question_bank). Row-level issues list topic_anchors.id only.

### empty_question (2)
`e720bfa1-d46d-4076-9906-3bb492ef54a8:anchor:0`, `744fade1-d66b-482c-8b13-ad31711c7dc7:bank:0`

### mcq_not_4_options (1)
`e720bfa1-d46d-4076-9906-3bb492ef54a8:anchor:0`

### duplicate_question_same_topic (5)
`3618c427-defe-4215-b49d-5c743d4651d9:bank:3`, `e5c40f0b-4369-47fe-beaa-3b22fffae53f:bank:2`, `c8417346-9eec-40ad-86eb-14518e2c87dd:bank:1`, `356104ec-834e-4696-963e-e08b98356ad1:bank:3`, `dc1dc8c8-092c-43f2-96e3-68745e355195:bank:2`

### duplicate_question_any_row (2)
`744fade1-d66b-482c-8b13-ad31711c7dc7:bank:0`, `c8417346-9eec-40ad-86eb-14518e2c87dd:bank:1`

### en_text_in_bm_row (1)
`f0941503-5e62-48eb-9e28-0e80f6f2347a:anchor:0`

### bm_text_in_english_row (2)
`66fa29c6-bdb2-487d-b69b-a93d99dd9ef4:bank:1`, `66fa29c6-bdb2-487d-b69b-a93d99dd9ef4:bank:2`

### diagram_svg_unparseable (19)
`f1ca8026-61a2-4f81-9c23-e028a6054067`, `2ecf1efe-c4e3-41d5-bfa9-ffd663a8afe0`, `14d0f33a-8680-490e-9696-b132bb112d7c`, `135a72b9-218a-443f-b995-d3f96a9116be`, `7b86e47a-395c-4d6e-b1ed-4f99ccacc17e`, `8caa098d-09f1-46cb-8e1c-81ec8474ef7c`, `9021d869-0ac7-4568-98bf-31072136294e`, `d9437a8c-7a3b-4089-b446-8ac08837bcec`, `356104ec-834e-4696-963e-e08b98356ad1`, `d60246ad-c93c-47cf-ba96-57a51aa0635b`, `9fd6e888-324e-4fe7-82e5-8df07ba6e0a9`, `bf8dd354-920e-470e-bc52-6e8170e11907`, `ccbbafda-6119-4da5-ba36-aab84b8f2404`, `61f04b32-5360-4579-aa85-d3db351ce634`, `549a79b0-11a2-4127-a3bc-5f66d6af276c`, `d0bec3a8-ed34-4fd7-9bfa-bc2a37ee8f25`, `2a341885-526b-4fab-a426-2a4ab26ed9a7`, `59b2ca93-c274-4c54-8e9d-d4c810485c92`, `ed94deb9-e3ba-40e2-b7b1-ded47217476b`

### row_nonstandard_language_code (4)
`a34172aa-0d77-4f08-88e9-1cf92e9240f9`, `1bdb101d-f905-4591-afa2-966b3a311eaa`, `2993e4f7-32cf-4642-bce3-c7307b30cb87`, `43a5df20-df0b-4f4c-80ec-ad26f6305b7c`

### row_no_questions (39)
`89c21ad1-1bb3-4b2d-bdc2-f0355188965c`, `4a57c717-c4bd-47e6-851d-555d7380d2ca`, `63875431-a29d-4ec0-afcb-d81c2c18f2cb`, `a5603f95-9f33-47c1-893b-71ff03dc9d04`, `dd08d978-42b6-4d9f-a6d3-7b2a476d0e67`, `f92d345f-9ecf-4d67-a0ac-3efc894a98ed`, `3faaff05-3ac4-4031-b319-0a33fad721e9`, `7086975e-9e63-4ec7-b26a-b166a9bbc251`, `3ca01996-551e-4e41-8384-e55c64646ceb`, `8caa098d-09f1-46cb-8e1c-81ec8474ef7c`, `4a986d02-4770-477a-b399-852f50d16daf`, `0dd1e2d5-620b-477c-953f-b56736b5bf74`, `c96acc69-4764-451f-8503-ebde85bb07c6`, `a8cbb183-d41d-4e62-be7a-93f0f2ef2f86`, `1677a68b-6f23-46b6-bc3d-022e5a00d393`, `53758008-3d13-4730-8e6e-3d1811cb5a03`, `30fad52b-533e-4606-8d80-5ed55702cefc`, `4556ffe4-1a69-464a-8a68-b5bff85dfcae`, `37c94449-6ce2-45df-9ac1-8a7b366c6bd4`, `715f2476-f7d3-4e10-bc8a-32685135ccbd`, `9326f020-5a62-4211-8be3-5abd2dc61b57`, `f8909c96-0cbe-478b-97a9-bf13764e102e`, `8c060e0a-daf9-4edc-a8c3-093f43fe57d6`, `b9e19728-6c8a-4d5f-8e65-04f700b20716`, `5c0a0822-8751-4416-8332-10f658248cce`, `6a3d7126-9239-4cbf-b85c-eb1981d78507`, `9268e798-9dba-4cb4-869b-0607a3e6cb93`, `96d271d1-6ad6-4004-b911-cc3b25b28622`, `37a33278-a5be-4396-8e9a-8f3914ebd468`, `bff9c756-df92-4341-96a3-915c3c5a790f`, `21cf3b53-63b6-4ffb-b576-8ffbe2675c57`, `e15dd56b-c952-4bb3-b1fd-d94c8eab7052`, `c714d45f-3e63-4a51-8e1c-fbcf3aa6c4e0`, `03de9c3e-9a18-4317-b369-6d768fe2d121`, `953a8dc1-fabc-4eb8-8ea6-419261efd561`, `759652c9-1a14-4c2b-b224-29b9da1caf78`, `089b66c6-327b-409a-a886-713ca851abb0`, `632c9ada-b06d-45d5-a6d0-a41b8abd0eea`, `bc224cbf-fdd8-46ad-a083-dc62cc1f2024`

### near_duplicate_pairs_same_row (9)
- `c2110ce7-f43a-4b83-a96e-58c1748b664e:bank:1` ≈ `c2110ce7-f43a-4b83-a96e-58c1748b664e:bank:2` — Berdasarkan pemerhatian tersebut, kekurangan unsur makronutrien manakah yang pal
- `3618c427-defe-4215-b49d-5c743d4651d9:anchor:0` ≈ `3618c427-defe-4215-b49d-5c743d4651d9:bank:1` — What is the angle of refraction of the light inside the glass?
- `e5c40f0b-4369-47fe-beaa-3b22fffae53f:bank:1` ≈ `e5c40f0b-4369-47fe-beaa-3b22fffae53f:bank:2` — What is the basic building block of all matter?
- `d6f67953-7bf2-4a84-a8a9-4830af9c6253:bank:1` ≈ `d6f67953-7bf2-4a84-a8a9-4830af9c6253:bank:2` — Apakah peribahasa yang paling sesuai menggambarkan situasi keluarga Encik Rahim 
- `f0a57b54-592a-4aba-843f-5e04111be684:bank:1` ≈ `f0a57b54-592a-4aba-843f-5e04111be684:bank:3` — Which of the following topics is NOT included in the "Environmental Sustainabili
- `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:1` ≈ `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:2` — Berapa banyak nukleus yang terdapat dalam sel pundi embrio yang matang?
- `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:1` ≈ `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:3` — Berapa banyak nukleus terdapat dalam sel pundi embrio yang matang?
- `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:2` ≈ `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:3` — Berapa banyak nukleus terdapat dalam sel pundi embrio yang matang?
- `135f6213-acae-469b-a462-4ac15c763aa0:bank:3` ≈ `135f6213-acae-469b-a462-4ac15c763aa0:bank:4` — Apa yang merupakan komponen asas semua jirim?

### curriculum_trivia (questions about the syllabus document itself) (7)
`37bd8892-e5c9-4344-b32f-0b3374b18981:bank:2`, `e879ee20-49d4-44fa-9a22-9520cee79f26:bank:3`, `3eaf1a11-0513-4790-a8f6-325e0cb6dede:bank:1`, `3eaf1a11-0513-4790-a8f6-325e0cb6dede:bank:2`, `f0a57b54-592a-4aba-843f-5e04111be684:bank:1`, `f0a57b54-592a-4aba-843f-5e04111be684:bank:2`, `f0a57b54-592a-4aba-843f-5e04111be684:bank:3`

### textbook_figure_reference ("Rajah 6.13", "Diagram 1.2" etc. — figure not in app; only a generic topic diagram) (28)
`aeaf1365-d32d-43f2-ab56-dc2573c7760b:bank:1`, `b3bfeebb-8ec3-4843-b7d3-8ab381ad29f7:bank:1`, `b3bfeebb-8ec3-4843-b7d3-8ab381ad29f7:bank:2`, `b3bfeebb-8ec3-4843-b7d3-8ab381ad29f7:bank:3`, `b3bfeebb-8ec3-4843-b7d3-8ab381ad29f7:bank:4`, `281c730d-3ce4-4f23-a2e5-db94c4ab79af:bank:1`, `a34172aa-0d77-4f08-88e9-1cf92e9240f9:bank:0`, `60551ec9-ac4e-43d8-9c4d-0654d121b3df:bank:0`, `60551ec9-ac4e-43d8-9c4d-0654d121b3df:bank:1`, `60551ec9-ac4e-43d8-9c4d-0654d121b3df:bank:2`, `baa8ed7e-ba38-4102-b830-b05cc2dd848f:bank:3`, `6dfafbb6-68ea-4c6a-b50f-3d344cfba16c:bank:1`, `4db7c3fd-3811-48aa-af45-286b137c4384:bank:3`, `4db7c3fd-3811-48aa-af45-286b137c4384:bank:4`, `c3ac3db7-6322-4a48-acda-2817e1b66e4b:bank:2`, `50d897c8-a2e4-43cf-b283-5220d5762811:bank:1`, `50d897c8-a2e4-43cf-b283-5220d5762811:bank:3`, `1c3a235f-2973-4a2c-b363-67946ce1e8f0:bank:2`, `55c3f1b3-39fc-4a2b-b4fb-93cd5d739d3f:bank:1`, `55c3f1b3-39fc-4a2b-b4fb-93cd5d739d3f:bank:2`, `d60246ad-c93c-47cf-ba96-57a51aa0635b:bank:3`, `bae78430-3ff5-4067-92b9-db4ce390cc63:bank:3`, `dc1dc8c8-092c-43f2-96e3-68745e355195:bank:1`, `dc1dc8c8-092c-43f2-96e3-68745e355195:bank:2`, `dc1dc8c8-092c-43f2-96e3-68745e355195:bank:3`, `59cd69a0-1502-45a5-a851-fc9e60ced2db:anchor:0`, `85151a4b-621d-4bf4-b0e7-c2b01a81d27a:bank:1`, `c033f1e3-0296-4b6d-8068-c90f4ec9c241:bank:0`

### BM row containing English terms (Diagram / Potential difference / Mitochondria / Which / What) (12)
`95db158c-0c7c-4372-81e6-ffa7402d9b74:anchor:0`, `d4e3a682-fee0-489d-af1d-85b4449da760:anchor:0`, `5a07212f-0155-4498-91c7-dc2307f3112f:bank:1`, `5a07212f-0155-4498-91c7-dc2307f3112f:bank:2`, `5dc6dbd2-4c5f-478c-815a-9933300d8f3a:bank:3`, `f3da86e7-3fb9-4dfc-be37-bc0c1dd82934:bank:1`, `c3ac3db7-6322-4a48-acda-2817e1b66e4b:bank:1`, `c3ac3db7-6322-4a48-acda-2817e1b66e4b:bank:3`, `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:1`, `dd55e689-1410-46e1-a6d2-3b877d87df37:bank:3`, `59b2ca93-c274-4c54-8e9d-d4c810485c92:bank:3`, `135f6213-acae-469b-a462-4ac15c763aa0:bank:4`

### EN row containing BM terms (2)
`66fa29c6-bdb2-487d-b69b-a93d99dd9ef4:bank:1`, `66fa29c6-bdb2-487d-b69b-a93d99dd9ef4:bank:2`

### topic_anchors rows whose topic is not in KSSM_TOPICS_BY_FORM for their form (237) — ids in issues.json in the scratchpad

# Skor Quest World: Sejarah Tingkatan 5 (Plan v0.2)

Status: PLAN ONLY. Nothing built. v0.1 (Form 4) written 2026-12-02; **v0.2 rewritten 2026-12-02 after owner decisions: Form 5 only.**
Goal: a logged-in Skor feature where a student plays through the Sejarah Form 5 syllabus as a story-driven RPG quest, and where the same world map later opens to other subjects.

## 0. Owner decisions (2026-12-02)

| Decision | Detail |
|---|---|
| Scope | **Form 5 only** (replaces the earlier Form 4 plan) |
| Language | **BM with optional English translation** per beat. BM is the source of truth; same answer key |
| RPG layer | Approved: 5 stats, 4 gear slots, enemies = misconceptions, **coins never buy power** |
| Syllabus fidelity | **Stick to the syllabus and book. Anything in the DSKP/book can be tested.** No content outside it |
| Sensitive-topic teacher review | **Not required.** Replaced by automated source-tracing (§6). Tone rules in §6 remain as design guardrails, not a review gate |
| Session length | **15–25 min per Wilayah** (approved) |
| Image tool and budget | Researched in §10; needs your pick |

## 1. What the data actually contains (checked 2026-12-02)

| Item | Finding | Consequence |
|---|---|---|
| Official DSKP (KSSM Sejarah Tingkatan 4 & 5) | The file on disk is a 209-byte stub, **but the full DSKP is in `syllabus_embeddings`, tagged as "Form 4"** (162 chunks, pages 1–~100). It includes the full Form 5 section (DSKP pages 45–62): 4 Tajuk, 11 Standard Kandungan, every Standard Pembelajaran and the 6-level Standard Prestasi | **The Form 5 syllabus is available now.** Source of truth for this plan |
| Form 5 textbook | **Not in the database and no PDF on the server.** Only the Form 4 textbook is there | Required before build: the DSKP gives standards but not the book's exact facts and wording. "If it's in the book it's tested" means the Form 5 textbook must be ingested. **You need to supply the PDF** (or tell me where it is) |
| Mislabelling | Form 5 DSKP chunks are tagged `form: 4` | Re-tag before retrieval, or Form 5 questions will pull Form 4 context |
| `topic_anchors` Sejarah | 24 rows, chapter-level, form levels unreliable (e.g. "Malaysia Merdeka" and "Pembangunan Negara Bangsa" under F5, but neither is one of the 4 DSKP Tajuk) | Treat as unusable for Form 5. Generate from the DSKP and textbook instead |
| Known risk (STATE_OF_APP.md §475) | Some mnemonics contain misconceptions; no `content_review_flag` | Add the flag; don't reuse existing Sejarah mnemonics |

## 2. The Form 5 syllabus (from the DSKP)

**Tema: Malaysia dan Masa Hadapan.** 4 Tajuk, 11 Standard Kandungan.

| Tajuk | Standard Kandungan | Standard Pembelajaran |
|---|---|---|
| **12. Pengukuhan Kedaulatan Negara** | 12.1 Konsep Kedaulatan Negara | 12.1.1–12.1.4 + K12.1.5–12.1.8 |
| | 12.2 Perlembagaan Persekutuan | 12.2.1–12.2.4 + K12.2.5–12.2.8 |
| | 12.3 Raja Berperlembagaan dan Demokrasi Berparlimen | 12.3.1–12.3.5 + K12.3.6–12.3.9 |
| | 12.4 Sistem Persekutuan (Kerajaan Persekutuan dan Negeri) | 12.4.1–12.4.4 + K12.4.5–12.4.8 |
| **13. Pembentukan Malaysia** | 13.1 Gagasan Pembentukan Malaysia | 13.1.1–13.1.6 + K13.1.7–13.1.10 |
| | 13.2 Cabaran Selepas Pembentukan Malaysia | 13.2.1–13.2.5 + K13.2.6–13.2.9 |
| **14. Kemakmuran Negara** | 14.1 Membina Kesejahteraan Negara | 14.1.1–14.1.6 + K14.1.7–14.1.10 |
| | 14.2 Membina Kemakmuran Negara | 14.2.1–14.2.5 + K14.2.6–14.2.9 |
| **15. Malaysia di Persada Dunia** | 15.1 Asas Pembinaan Dasar Luar Malaysia | 15.1.1–15.1.4 + K15.1.5–15.1.8 |
| | 15.2 Pemantapan Dasar Luar Malaysia | 15.2.1–15.2.4 + K15.2.5–15.2.8 |
| | 15.3 Kecemerlangan Malaysia di Persada Dunia | 15.3.1–15.3.5 + K15.3.6–15.3.9 |

- Standards prefixed **K** are the DSKP's values/attitude standards (e.g. K12.1.5 "kebijaksanaan menghadapi cabaran").
- The DSKP also gives a **Standard Prestasi with 6 Tahap Penguasaan (TP1–TP6)** for every section, and a **Panduan Pelaksanaan Kajian Kes Tingkatan 5** (DSKP page 81 onward). Both are used directly below.

## 3. The key design insight: TP1–TP6 is already a difficulty ladder

Every Standard Kandungan has the same 6 performance levels:

| TP | DSKP wording (summary) | Game round | Stat trained |
|---|---|---|---|
| 1 | Memerihalkan / menyatakan pengetahuan | Recall | Ingatan |
| 2 | Menjelaskan pemahaman **berserta contoh** | Explain + give an example | Ingatan |
| 3 | Membuat kronologi / mengkategorikan / menyusun maklumat | Sequence or categorise | Kronologi |
| 4 | Mencerakin / menganalisis maklumat | Analyse source cards | Siasat |
| 5 | Menilai / menjustifikasikan kepentingan | Evaluate and justify | Hujah |
| 6 | Menjana idea | Propose an idea (short answer) | Hujah |

So **each section is one "Pertempuran" (battle) of 6 rounds, climbing TP1 → TP6.** A student's highest cleared round per section is their real Tahap Penguasaan, which Skor can report to teachers in the DSKP's own language. This ties the game to how the subject is assessed in school, not to an invented scale.

The K-standards become an optional **bonus round per section** ("Nilai"): explain the value or attitude, earning extra loot.

## 4. World structure

**Premise (working title *Arkib Masa*, "Archive of Time").** The student is a junior keeper of an archive whose records have scattered. Each Tajuk is a **Wilayah** (region); each Standard Kandungan is a **Pertempuran** inside it; the **Kajian Kes** (the DSKP case-study format) is the Wilayah boss. A mentor (the Archivist) frames each Wilayah. The student witnesses periods and answers problems; real people are never given invented dialogue.

```
 [Wilayah 12]  ->  [Wilayah 13]  ->  [Wilayah 14]  ->  [Wilayah 15]  ->  Gerbang (locked gates to other subjects)
 4 battles         2 battles         2 battles         3 battles
 + Kajian Kes      + Kajian Kes      + Kajian Kes      + Kajian Kes
```

Unlock rule reuses the app's mastery rule: a Wilayah opens when the previous one reaches mastery ≥ 0.9 **or** 10 questions are answered that day. Within a Wilayah, battles can be played in any order.

**Gateways to other subjects (Phase 2; built into the map now).** After Wilayah 15 the map edge shows locked Gerbang silhouettes (Geografi, Sains, Bahasa). v1 builds only the gate art and a "coming soon" state.

## 5. The RPG layer

**The hook in one line:** every Wilayah is infested with Kekeliruan (misconceptions). You fight them with questions, grow stronger by actually understanding, and the gear you wear shows how much you know.

### Core loop
1. A **Kekeliruan** blocks the path and states its "lie" (a common wrong idea about the section).
2. The student attacks by answering the round's question (TP1 → TP6). **Correct = hit; wrong = lose Fokus.**
3. Win → loot (gear, coins, XP) and a one-line "why the lie was wrong".
4. The Wilayah boss = a bigger Kekeliruan; defeating it = completing the **Kajian Kes**.

Questions are the combat. There is no second game to learn, and no way to progress without answering correctly.

### Enemies
Each enemy is a real logged misconception (`event_logs.error_category`/`root_cause`, `SEJARAH_MISCONCEPTIONS` in `scripts/simulate_personas.py`). Enemy weakness = the student's actual weak spot; the teacher dashboard can show a class **misconception map** (most-defeated and most-feared enemies). **Enemies are ideas, never people or groups** (no soldiers, communists, British, Japanese, or any real faction as monsters).

### Stats (derived from mastery, not grind)
| Stat | Means | Grows from | Effect |
|---|---|---|---|
| **Ingatan** | recall (TP1–2) | correct recall/explain rounds | extra damage vs fact-mixup enemies |
| **Kronologi** | ordering, cause→effect (TP3) | sequence rounds | extra damage vs order-mixup enemies; reveals one step |
| **Siasat** | analysis (TP4) | source rounds | removes one wrong option |
| **Hujah** | evaluate and generate (TP5–6) | justify/idea rounds, boss | extra damage vs bosses; unlocks bonus "explain why" attack |
| **Fokus** | resilience (HP) | streaks, daily return, review | more mistakes allowed |

Stats are recomputed from `dskp_mastery`/`event_logs`. Re-fighting a mastered enemy gives no gain. Reuse `src/lib/gameProgress.ts` for XP/streak/speed.

### Gear (4 slots, earned, not bought)
| Slot | Role | Progression |
|---|---|---|
| **Alat** (weapon) | sets attack style | Pena Perantis → Lensa Penyiasat → Kompas Pakar |
| **Pelindung** (armor) | reduces Fokus lost per mistake | Jubah Perantis → Jubah Penjaga Arkib |
| **Relik** (charm) | **one per Standard Kandungan (11 total)**, based on a real artefact, document or institution in that section | set bonus per Wilayah |
| **Gelaran** (title) | cosmetic | e.g. "Penjaga Kedaulatan" |

- **Earned by mastery milestones** (first clear, TP5 cleared, boss cleared, set complete). **Coins buy only cosmetics and consumables** (hint scroll, retry); the existing `coin_transactions`/`perk_system` economy stays intact.
- **Relics are real things named in the book** (a document, institution or agreement the section covers), sourced from retrieved text. We never invent legendary weapons for historical figures.
- Gear tier steps up per Wilayah, so there is a visible upgrade every 15–25 minutes.

### Retention: "Kilauan"
Gear dims if a Wilayah isn't reviewed for ~10 days. A 2-minute **Cabaran Ulang** (3 spaced-review questions) restores it.

### Social
Class leaderboard of titles and relic sets (`/leaderboard`); **Boss Raid** = Live Arena round (`classroom_live`) where the class fights a Wilayah boss together.

### Guardrails
- Failing never hard-stops: a lost fight gives a hint scroll and a retry with an easier variant.
- Stats never auto-answer; gear gives forgiveness (HP) and hints (Siasat) only.
- Power is capped so Sejarah mastery doesn't make a student unbeatable in other subjects at the Gerbang.

### First 3 minutes
Create avatar → Archivist: "The records are filled with lies." → tutorial fight vs a tiny Kekeliruan → win → first **Pena Perantis** drops and the avatar visibly changes → Wilayah 12 glows. Design test: if a student doesn't want to see the next drop, the hook has failed.

## 6. Source-tracing and tone (replaces teacher review)

Because there is no human review gate, **every beat is machine-checked against the syllabus**:
- Each question stores its **DSKP standard code** (e.g. `12.1.3`), its **TP level**, and the **chunk ids** of the DSKP/textbook text it was generated from.
- Facts, dates, names and terms must appear in the retrieved chunks. Run the existing `agents/question_validator.py`, plus a second check that every named person, date and term in a question or explanation exists in a source chunk. Fail = not published.
- No content outside the DSKP/textbook, ever. If the book doesn't say it, the quest doesn't.
- Tone (design guardrail, not a review gate): topics such as 13.1.6 konfrontasi, 13.2.3 ancaman komunis and 13.2.5 tragedi hubungan antara kaum follow the textbook's wording, with no gamified violence, no kill counts and muted visuals. Enemies stay ideas.
- English translations are generated from the BM text and carry their own `translation_review_status`; spot-check a random sample per Wilayah before release.

## 7. Quest storyboard (from the DSKP; facts to be filled from retrieved text)

Each Pertempuran = 6 rounds (TP1–6) + optional K-bonus. Each Wilayah ends with the **Kajian Kes** boss, built on the DSKP's case-study guidance (problem statement → evidence cards → conclusion), reusing 3–4 earlier sections.

Pacing (target 15–25 min per Wilayah): ~4–5 min per Pertempuran (6 rounds at ~40 s) + ~5 min boss.

### Wilayah 12: Pengukuhan Kedaulatan Negara (4 battles, ~20–25 min)
Setting: the archive's great hall; pillars that each carry a lie.
| Pertempuran | Enemy "lie" theme (from logged misconceptions; to confirm) | Relik | Round notes |
|---|---|---|---|
| 12.1 Konsep Kedaulatan Negara | confusing sovereignty with independence | from the book | TP2 example round; TP6 idea: defending sovereignty against globalisation |
| 12.2 Perlembagaan Persekutuan | mixing up the history/drafting steps and the 1963/1965 amendments | from the book | TP3 chronology is central |
| 12.3 Raja Berperlembagaan dan Demokrasi Berparlimen | confusing the roles and powers of Yang di-Pertuan Agong, Majlis Raja-Raja and Parliament | from the book | TP4 analyse separation of powers |
| 12.4 Sistem Persekutuan | mixing federal and state powers | from the book | TP3 categorise powers |
| Boss: Kajian Kes | | | "Why does the system hold together?" |

### Wilayah 13: Pembentukan Malaysia (2 battles, ~15–20 min)
Setting: a map room; borders redrawn on a table.
| Pertempuran | Notes |
|---|---|
| 13.1 Gagasan Pembentukan Malaysia | TP3 chronology of steps to 1963; covers Perjanjian Julai 1963, Pengisytiharan Malaysia, usaha menangani konfrontasi |
| 13.2 Cabaran Selepas Pembentukan Malaysia | pemisahan Singapura, ancaman komunis, isu pembangunan dan ekonomi, hubungan antara kaum; TP5 evaluate the responses |
| Boss: Kajian Kes | built from the DSKP Form 5 case-study example |

### Wilayah 14: Kemakmuran Negara (2 battles, ~15–20 min)
Setting: a workshop and a library; tools and ledgers.
| Pertempuran | Notes |
|---|---|
| 14.1 Membina Kesejahteraan Negara | perpaduan dan integrasi nasional, Dasar Pendidikan Kebangsaan, Bahasa Melayu, Dasar Kebudayaan Kebangsaan, sukan, Rukun Negara. TP3 chronology of policy formation |
| 14.2 Membina Kemakmuran Negara | DEB and DPN: formation, implementation, achievements (TP5 evaluate) |
| Boss: Kajian Kes | |

### Wilayah 15: Malaysia di Persada Dunia (3 battles, ~20–25 min)
Setting: an observatory and a hall of flags (visuals reflect the organisations covered, not decorative motifs).
| Pertempuran | Notes |
|---|---|
| 15.1 Asas Pembinaan Dasar Luar | asas penggubalan, PBB, Komanwel |
| 15.2 Pemantapan Dasar Luar | ASEAN, NAM, OIC |
| 15.3 Kecemerlangan Malaysia di Persada Dunia | isu global kontemporari, hubungan ekonomi, isu kemanusiaan, kelestarian, wawasan |
| Boss / finale: Kajian Kes | the full set of relics assembles; the Archivist points to the locked Gerbang |

Totals: **4 Wilayah, 11 Pertempuran, ~66 core rounds (+11 K-bonus rounds), 4 boss case studies, 11 relics.** Question volume needed: at least ~6 distinct questions per section at the right TP level, plus alternates for retries (~150–200 questions).

## 8. Encounter types

| Type | What the student does | TP | Existing asset |
|---|---|---|---|
| Siasat | reads 2–3 source cards and answers | 2, 4 | `question_bank` MCQ, `diagram_svg` |
| Susun | orders events or categorises | 3 | new, small |
| Putuskan | branching choice with documented outcome | 4–5 | `anchor_question`, evaluator feedback |
| Runding | matches arguments, justifies | 5 | `short_answer` question type |
| Idea (TP6) | proposes an idea in short answer, marked against DSKP wording | 6 | evaluator + essay marking |
| Bos (Kajian Kes) | evidence-based case study | 4–6 | `BossBattleIntro.tsx` |

## 9. How it plugs into Skor

- **Entry point:** new "Arkib Masa" card on the logged-in dashboard (`src/routes/dashboard.tsx`); new route `/quest/sejarah`.
- **Game layer:** KAPLAY (v3001, already a dependency) for the map and Susun; plain React for Siasat/Putuskan/Runding to reuse question components.
- **Backend:** `/start_session` and `/submit_answer` stay the source of truth. New tables: `quest_beats` (standard_code, tp_level, encounter_type, narrative_bm, narrative_en, translation_review_status, source_chunk_ids, validated_at) and `quest_progress` (student, beat, state, score, highest_tp). Mastery continues to write `dskp_mastery`.
- **Content generation:** retrieval → draft → automated validation (§6) → publish. Reuse the Claude CLI regen pattern from `scripts/regen_object_lessons.py`. LLM chain status (STATE_OF_APP.md): DeepSeek, Mistral, Groq and OpenRouter work; Gemini and Cerebras return 402, so don't depend on Gemini.
- **Teacher view:** class misconception map and per-section highest TP, in DSKP terms.

## 10. Graphics: tool and budget

### What needs making (v1, Form 5)
About 80 final assets: 4 Wilayah backgrounds (+ a dimmed "Kilauan" variant each = 8), the Archivist portrait with ~5 expressions, ~15 enemy designs (11 + 4 bosses), 11 relics, 12 gear icons (3 tiers x 4 slots), ~4 avatar bases, 3 Gerbang silhouettes, 6 encounter icons, 4 Serpihan fragments, ~10 UI extras.
**No text inside images.** Labels, names and dates are rendered by the UI. This avoids the weakness diffusion models have with legible text, and keeps the BM/EN toggle free.

### Prices (from third-party comparison sites; NOT verified on the providers' official pages)
| Option | Approx price per image | Notes |
|---|---|---|
| Google Imagen 4 Fast / Standard | ~$0.01 / ~$0.04 | GCP-native; project `prestij-alvin-spmexamsupport` |
| FLUX.2 pro / klein | ~$0.03 to ~$0.055 / ~$0.014 | has an editing mode (from ~$0.045) that helps keep a character consistent |
| Ideogram 4.0 | ~$0.03 Turbo / $0.06 Default / $0.10 Quality | strongest on in-image text, which isn't needed here |
| Flux Schnell | ~$0.003 | cheapest, lower quality |

### Budget estimate
80 final assets x ~5 attempts each = ~400 generations. At $0.04 that is **~$16**; at $0.10 it is **~$40**. With 2x contingency for style iteration and redoing a region, the total is **roughly US$30–100 in generation fees.** Storage (≈80 images, tens of MB) is negligible on Supabase Storage. Generation is one-time and cached forever (the same model as `SLIDE_IMAGE_GEN_PLAN.md`), so there is no recurring cost.
The real costs are **style consistency and your selection time**, not money.

### Recommendation
1. **Pilot 20 images on two providers** (~US$2–4): Imagen 4 Standard and FLUX.2 (or Ideogram), with one locked style prompt plus 3–5 reference images. Pick on consistency across the Archivist, enemies and gear, not on one pretty image.
2. Batch the rest on the winner, using an image-edit endpoint for expression and gear variants of the same character.
3. A human (you or a designer) approves every image for anachronisms and cultural accuracy before release.

### Blockers found
- **The Gemini key returns 402** (credits depleted), so Imagen through that key won't work today.
- **The gcloud login has expired** (`Reauthentication failed`), so I could not check whether GCP billing or Vertex AI is enabled on the project. Run `! gcloud auth login` and I can check.
- `SLIDE_IMAGE_GEN_PLAN.md` is plan-only (not built) and gated "behind funding". There is no existing generation pipeline to reuse, only a design for one (env flag `SLIDE_IMAGEGEN_ENABLED`).
- I can write the prompts, pipeline and upload code, but I can't generate images myself.

## 11. Build order

1. **Ingest the Form 5 textbook** (needs the PDF from you). Re-tag the Form 5 DSKP chunks from `form: 4` to `form: 5`.
2. Pull the 11 sections' standards and 6-level Standard Prestasi into a structured table (`quest_standards`) from the chunks above.
3. Add `content_review_flag`, `quest_beats`, `quest_progress`.
4. **Vertical slice: Wilayah 12, Pertempuran 12.1 only** (6 rounds + a mini boss): avatar and first-3-minutes flow, 3 encounter types, an enemy from logged misconceptions, first gear drops, progress, mastery write, BM + EN toggle. Placeholder art.
5. **Image pilot** (§10) in parallel; swap in final art.
6. Playtest with a few Form 5 students; tune damage, Fokus and drop rates (no numbers exist yet).
7. Build the rest of Wilayah 12, then 13, 14, 15.
8. Build the first cross-subject Gerbang (later).

## 12. Open items for the owner

1. **Form 5 textbook PDF** (blocker for the "tested in the book" fidelity).
2. **Image provider choice** for the pilot (Imagen 4 Standard vs FLUX.2; Imagen needs a working GCP login and billing).
3. Approval of the **~US$30–100 generation budget**, and who approves the images.
4. A source of 3–5 Form 5 students for playtesting.

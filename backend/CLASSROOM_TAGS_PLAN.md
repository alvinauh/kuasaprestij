# Classroom Tags — QR / NFC / BLE point-giving (PLAN ONLY, nothing built)

Status: planning, 2026-11-01. Revisit later. No code, DB or hardware touched.
Idea (owner): QR code per student in a skor.space classroom + an "AirTag"-style Bluetooth tag, so a teacher can add or deduct marks fast; plus a companion hardware device/app.

## 1. Feasibility verdict

| Idea | Possible? | Notes |
|---|---|---|
| QR code per student/class | **Yes, easy** | Pure web. No hardware. Works on every phone. |
| Apple AirTag as the tag | **No** | Closed Find My network; no API to read an AirTag's presence or press from our app. Random rotating identifiers by design. Do not plan around it. |
| Own Bluetooth (BLE) tag, "AirTag-like" | **Yes, with caveats** | Cheap BLE beacons / ESP32 / nRF52 boards. Web Bluetooth works in Chrome on Android + desktop only; **iOS Safari has no Web Bluetooth**, so iPhone teachers need a native/wrapped app (Capacitor + BLE plugin). |
| NFC cards/stickers per student | **Yes, best value** | NTAG213 stickers ~RM0.50-1 each. Web NFC works in Chrome on Android; iOS needs a native app or the tag holds a URL (tap opens link in Safari - works without an app). |
| Companion hardware "clicker" for teacher | **Yes** | ESP32 button box / wand. See section 4. |

Core point: **identification** (who is this student) and **action** (+1 / -1) are separate problems. QR/NFC solve identification with zero battery. BLE adds *proximity* (who is in the room) which is the only thing a passive tag can't do.

## 2. Recommended phased path (cheapest first)

**Phase A - QR, software only (days).**
- Each student gets a signed, non-guessable token (`student_qr_tokens`: student_id, classroom_id, token, revoked_at). QR encodes `https://skor.space/t/<token>`, NOT the raw student UUID.
- Printable class sheet / lanyard cards (PDF from the Classrooms page).
- Teacher "Quick Points" mode in the classroom: camera scan (BarcodeDetector API / `zxing` fallback) -> student card pops up -> big +1 / +2 / +5 / -1 buttons + reason chips (Participation, Helpful, Late, Disruptive, Homework) -> optional undo toast. Continuous-scan mode so a teacher can tap through 30 students.
- Reverse direction too: classroom projector shows a rotating QR; students scan to check in (attendance) - token rotates every ~30 s so a photo can't be shared.

**Phase B - NFC (1-2 weeks).**
- Same token written to NTAG stickers on student ID cards/rulers/wristbands. Tap phone -> opens the same `/t/<token>` URL. Works on iOS and Android as plain URL; Web NFC in Chrome adds in-page background-less scanning.
- Teachers can also have "action tags": a +1 card, a -1 card, a +5 card. Tap student tag, then action tag. Very fast, tactile, no screen.

**Phase C - BLE hardware (months, needs prototype + budget).**
- Teacher "wand/clicker": ESP32-C3/S3 with 3-4 buttons (+1, +5, -1, undo), pairs to phone over BLE (or WiFi to the API). Points the nearest/last-scanned student.
- Student tag: BLE beacon with rotating ID (like an AirTag but ours) giving presence/attendance when the teacher's phone/ classroom hub is in range. Battery coin cell (CR2032, ~6-12 months at 1 Hz-ish advertising) or NFC-only to avoid batteries.
- Classroom hub: a Raspberry Pi / ESP32 gateway on the wall that scans BLE and posts attendance to the API. Solves iOS (no phone BLE needed).

## 3. Backend/data design (when built)

- New tables (migration via Management API, per memory): `student_tags` (id, student_id, classroom_id, kind qr|nfc|ble, token_hash, label, active, created_at, revoked_at), `point_events` (id, classroom_id, student_id, teacher_id, delta int, reason, source qr|nfc|ble|manual|clicker, device_id, created_at, undone_at), optional `attendance_events`.
- **Verify before design:** how classroom "marks" are stored today (question points vs game points vs teacher-awarded). Memory says question and game points are kept separate (project_multiplayer) - decide whether teacher awards are a THIRD ledger ("behaviour/merit points") or feed an existing one. Recommend third ledger, clearly labelled, so it never inflates mastery scores.
- Endpoint: `POST /classroom/{id}/points` {token|student_id, delta, reason, client_event_id}. `client_event_id` makes offline-queued taps idempotent (retry-safe, `on_conflict` per repo rule 7).
- Auth: teacher bearer token, must own the classroom (same lockdown pattern as the teacher endpoints, 2026-10-05). Clamp delta (e.g. -10..+10), rate-limit, always log (audit trail + undo).
- Realtime: broadcast `point_events` to the classroom so the projector leaderboard/avatars react (reuses arena Realtime channels).
- Offline: PWA already exists (offline app) -> queue taps locally, sync on reconnect.

## 4. Companion hardware / app - what else could be built

**Teacher side**
- Clicker/wand (ESP32 + buttons + small OLED showing last student + running total).
- Smartwatch/wearable quick-award (Wear OS tile / Apple Watch via the native app): raise wrist, tap a name.
- Voice: "Add 2 marks to Aisyah for helping" via the AI Controller (already has tools) - fastest of all, no hardware.
- Seating-chart view: tap a desk to award; QR/NFC/BLE fills the chart automatically.

**Student side**
- NFC/QR student ID card that doubles as: check-in, borrow-book/lab-equipment, canteen merit redeem, exam hall attendance, quick-login to Skor on a shared classroom tablet (tap card = logged in, no typing; big win for Form 1).
- Wristband/keychain "streak" tag.

**Classroom side**
- Wall hub (BLE scanner + NFC reader) = automatic attendance, door check-in/out.
- Reward station: student taps card on a kiosk to spend points (stickers, privileges); teacher defined rewards store.
- Projector "class energy" display: live points, streaks, team race (extends Live Arena).
- Buzzer/response pods: cheap BLE/WiFi A-B-C-D clickers for students without phones in Live Arena (Kahoot-style hardware; ties into existing arena PIN flow).
- Exam-room proctor assist: tag presence + existing `proctor_events` work (schema/proctor_events.sql is already staged in git).

**Parent/school side**
- Weekly merit digest to parents via Telegram/WhatsApp (digest agent exists).
- School-wide house/team points (Rumah Sukan style) aggregated from teacher awards.

## 5. Risks / decisions for later

1. **Privacy + PDPA (Malaysia):** minors; tags must carry an opaque token only, never name/IC. Rotating BLE IDs; no location history beyond the lesson. Parental notice + school consent. Same bar as the existing /privacy draft; needs legal review.
2. **Behaviour-point fairness:** negative marks on public leaderboards can shame students. Default: deductions private to teacher/student, optional anonymised projector view. Teacher-set caps per day.
3. **Cheating/abuse:** a shared/photographed QR could be used to award points -> tokens are teacher-scan-only for awards (the QR identifies, the teacher's authenticated session acts). Students cannot award themselves.
4. **iOS gap:** Web Bluetooth/NFC limits mean BLE needs a native wrapper (Capacitor) or the wall hub. Decide target devices first (what phones do the pilot teachers have?).
5. **Hardware logistics:** cost per tag, battery replacement, loss/replacement flow (revoke + reissue token), who buys/ships, certification (SIRIM for radio devices sold in Malaysia).
6. **Scope discipline:** A -> B ship software value fast; only start C after a teacher pilot proves people actually use quick-points.

## 6. Open questions for the owner

- Merit points: separate ledger from mastery/game points? Visible to students?
- Pilot target: which school/classroom size, which phones do teachers use?
- Is a built-and-sold hardware product in scope, or DIY-able tags (stickers) only?
- Budget for a prototype run (10 ESP32 clickers + 50 NFC tags is roughly RM500-1,000)?
- Should the same card also be the student login (shared tablet quick-login)?

## 7. Suggested first build when revisited
Phase A only: `student_tags` + `point_events` migration, `/classroom/{id}/points` endpoint, printable QR sheet, Quick Points scan mode in the Classrooms page. Estimated 2-3 days, no hardware cost, and it creates the data model that NFC/BLE later plug into unchanged.

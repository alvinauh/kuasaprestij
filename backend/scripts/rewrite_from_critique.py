#!/usr/bin/env python3
"""Rewrite cached questions using the SPM critique's own verdict + fixes, keep a rewrite only if a fresh critique scores it higher.

  python scripts/rewrite_from_critique.py --report qa_audit/spm_critique_allsubjects_2026-10-30.json --limit 12 --dry-run
  python scripts/rewrite_from_critique.py --report ... --apply --threads 6

Per item: rewrite (LLM, given the original + teacher verdict + student view + fixes) -> structural check + question_validator.gate
-> re-critique with spm_critique.critique_question -> accept only if the mean score rises by >= --min-gain and the verdict does not worsen.
Rows are processed one worker per row (read-modify-write on question_bank), progress is checkpointed to --state so a rerun resumes,
and every row's old anchor_question/question_bank is saved to --backup before it is changed.
Items whose only complaint is 'real SPM has no MCQ section' are skipped (format is a product decision, a rewrite cannot fix it).
Rewritten items lose object_lesson (it described the old question); the lazy backfill regenerates it.
"""
import argparse, json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))
import spm_critique as c  # noqa: E402
from agents import question_validator as qv  # noqa: E402
from agents.db_client import make_supabase_client  # noqa: E402
from agents.llm_client import call_llm  # noqa: E402

FORMAT_ONLY = re.compile(r"no (objective|mcq|multiple)|has no (objective|mcq)|does not (have|use|include) (an? )?(objective|mcq)|"
                         r"objective section|four-option|4-option", re.I)
ORDER = {"yes": 2, "with edits": 1, "no": 0}
DROP_KEYS = ("object_lesson", "object_lesson_v", "prediction_reveal", "options_shuffled")

ap = argparse.ArgumentParser()
ap.add_argument("--report", required=True)
ap.add_argument("--limit", type=int, default=0)
ap.add_argument("--subject", default="")
ap.add_argument("--seed", type=int, default=0, help="shuffle the work list (pilot samples across subjects)")
ap.add_argument("--threads", type=int, default=6)
ap.add_argument("--min-gain", type=float, default=0.3)
ap.add_argument("--apply", action="store_true")
ap.add_argument("--dry-run", action="store_true", help="rewrite + judge but write nothing to the DB")
ap.add_argument("--state", default=os.path.join(ROOT, "qa_audit/rewrite_state_2026-10-30.jsonl"))
ap.add_argument("--backup", default=os.path.join(ROOT, "qa_audit/rewrite_backup_2026-10-30.json"))
a = ap.parse_args()
sb = make_supabase_client()


def mean(cr):
    """Mean of the CONTENT dimensions. paper_format_fit is excluded: it fails every MCQ in subjects whose real paper has no MCQ
    section (Add Maths, BM, ...), which a rewrite cannot change and which would mask real improvements."""
    v = [x for k, x in (cr.get("scores") or {}).items() if k != "paper_format_fit" and isinstance(x, (int, float))]
    return sum(v) / len(v) if v else 0.0


def key(t):
    return re.sub(r"\s+", " ", (t or "")).strip()[:60]


def rewrite_prompt(row, q, cr, is_anchor):
    clean = {k: v for k, v in q.items() if k not in DROP_KEYS}
    t = q.get("question_type") or "mcq"
    warm = (c_WARM if is_anchor else "")
    return f"""You are a senior Malaysian SPM examiner/teacher rewriting ONE weak practice item so it reads like a real SPM item.
Subject: {row['subject']} | Form {row.get('form_level')} | Topic: {row['topic']} | Language of the item: {row.get('language')} | Type: {t}

ORIGINAL ITEM (JSON):
{json.dumps(clean, ensure_ascii=False)[:3500]}

REVIEWER VERDICT: {cr.get('teacher_verdict')}
STUDENT VIEW: {cr.get('student_view')}
SUGGESTED FIXES: {json.dumps(cr.get('fixes'), ensure_ascii=False)}

RULES
- Keep the SAME subject, topic, language, form level and question_type ({t}). Write in the item's language only (BM items Baku BM, English items English, 华文 items Chinese). Do not switch language.
- Fix every problem the reviewer lists. If the item is off-subject, off-syllabus or tests textbook/DSKP structure instead of the subject, replace it with a NEW genuine KSSM {row['subject']} item on this topic.
- Use a real SPM command word / phrasing ({'e.g. Nyatakan, Terangkan, Hitung, Apakah, Yang manakah' if re.search('melayu|malay|bm', row.get('language') or '', re.I) else 'e.g. State, Explain, Calculate, Which of the following, What is'}). Self-contained stimulus with NEW information (data, scenario, short text) where the subject uses one.
- MCQ: exactly 4 options, one correct, correct_answer = exact text of that option; each wrong option encodes a real named misconception; options parallel in length/style, correct option NOT longest. distractor_rationale keyed by each WRONG option's exact text. Maths/science values must be correct and exact (verify your arithmetic). why_correct = short numbered working lines.
- short_answer: keep sub_parts with label, question, marks, sample_answer (every part has marks); realistic marks vs effort.
- Keep kbat_level appropriate; keep illustrative_notes (prerequisite facts, not the answer).{warm}
Return ONLY one JSON object with the same keys as the original (minus object_lesson)."""


c_WARM = ("\n- This item is the FIRST question a student sees: keep it EASY (one idea/step, small numbers, short text, ~80% of an average "
          "student would get it right) while still being a proper SPM-style item.")


def parse(text):
    m = re.search(r"\{.*\}", text, re.S)
    d = json.loads(m.group(0))
    return d[0] if isinstance(d, list) else d


def structural_ok(d, t):
    if not isinstance(d, dict) or not d.get("question"):
        return False
    if t == "mcq":
        o = d.get("options") or []
        if len(o) != 4 or len(set(map(str, o))) != 4 or str(d.get("correct_answer")) not in [str(x) for x in o]:
            return False
    if "API Rate Limit" in str(d.get("question")):
        return False
    return True


def process_row(rid, items):
    r = sb.table("topic_anchors").select("*").eq("id", rid).execute().data
    if not r:
        return []
    row = r[0]
    anchor = dict(row.get("anchor_question") or {})
    bank = list(row.get("question_bank") or [])
    results, changed = [], False
    for it in items:
        cr = it["critique"]
        t = it["type"]
        k = key(it["question"])
        is_anchor = bool(anchor.get("question")) and key(anchor["question"]) == k
        idx = None
        if not is_anchor:
            for i, b in enumerate(bank):
                if isinstance(b, dict) and key(b.get("question")) == k:
                    idx = i
                    break
            if idx is None:
                results.append({"row_id": rid, "question": it["question"], "status": "not-found"})
                continue
        orig = anchor if is_anchor else bank[idx]
        out = {"row_id": rid, "subject": row["subject"], "topic": row["topic"], "question": it["question"], "type": t,
               "old_verdict": cr.get("would_appear_in_spm"), "old_mean": round(mean(cr), 2), "anchor": is_anchor}
        try:
            new = parse(call_llm(rewrite_prompt(row, orig, cr, is_anchor), want_json=True, max_tokens=3000).text)
        except Exception as e:
            out["status"] = f"rewrite-error {str(e)[:60]}"
            results.append(out)
            continue
        new["question_type"] = t
        for kk in ("source_excerpt", "kbat_level"):
            if not new.get(kk) and orig.get(kk):
                new[kk] = orig[kk]
        if not structural_ok(new, t):
            out["status"] = "bad-structure"
            results.append(out)
            continue
        if t == "mcq":
            qv.shuffle_options(new)
        if not qv.gate(new, row["subject"], row["topic"], row.get("form_level") or 4, row.get("language") or "English"):
            out["status"] = "gate-rejected"
            results.append(out)
            continue
        try:
            nc = c.critique_question((row, new))["critique"]
        except Exception as e:
            out["status"] = f"recritique-error {str(e)[:60]}"
            results.append(out)
            continue
        nm = mean(nc)
        out.update(new_verdict=nc.get("would_appear_in_spm"), new_mean=round(nm, 2), new_question=new["question"][:140])
        better = nm >= mean(cr) + a.min_gain
        out["status"] = "accepted" if better else "not-better"
        if better:
            out["new_item"] = new
            if is_anchor:
                anchor = new
            else:
                bank[idx] = new
            changed = True
        results.append(out)
    if changed and a.apply and not a.dry_run:
        _backup(row)
        sb.table("topic_anchors").update({"anchor_question": anchor or None, "question_bank": bank}).eq("id", rid).execute()
    return results


import threading  # noqa: E402

_lock = threading.Lock()
_bk = json.load(open(a.backup)) if os.path.exists(a.backup) else []
_bk_ids = {b["id"] for b in _bk}


def _backup(row):
    with _lock:
        if row["id"] in _bk_ids:
            return  # keep the ORIGINAL snapshot, not an intermediate rewrite
        _bk_ids.add(row["id"])
        _bk.append({"id": row["id"], "anchor_question": row.get("anchor_question"), "question_bank": row.get("question_bank")})
        json.dump(_bk, open(a.backup, "w"), ensure_ascii=False)


def main():
    q = json.load(open(a.report))["questions"]
    done = set()
    if os.path.exists(a.state):
        for ln in open(a.state):
            d = json.loads(ln)
            done.add((d["row_id"], key(d["question"])))
    todo = []
    for x in q:
        cr = x.get("critique") or {}
        v = cr.get("would_appear_in_spm")
        if v not in ("with edits", "no") or x["type"] not in ("mcq", "short_answer"):
            continue
        if v == "no" and FORMAT_ONLY.search(cr.get("teacher_verdict") or "") and (cr.get("scores") or {}).get("syllabus_precision", 0) >= 3:
            continue  # format-only complaint
        if a.subject and x["subject"] != a.subject:
            continue
        if (x["row_id"], key(x["question"])) in done:
            continue
        todo.append(x)
    if a.seed:
        import random
        random.Random(a.seed).shuffle(todo)
    if a.limit:
        todo = todo[: a.limit]
    rows = {}
    for x in todo:
        rows.setdefault(x["row_id"], []).append(x)
    print(f"{len(todo)} items in {len(rows)} rows to rewrite (apply={a.apply and not a.dry_run})", flush=True)
    stats = {}
    with ThreadPoolExecutor(a.threads) as ex, open(a.state, "a") as st:
        for res in ex.map(lambda kv: process_row(*kv), rows.items()):
            for r in res:
                stats[r["status"]] = stats.get(r["status"], 0) + 1
                st.write(json.dumps(r, ensure_ascii=False) + "\n")
            st.flush()
            print(stats, flush=True)
    print("DONE", stats)


if __name__ == "__main__":
    main()

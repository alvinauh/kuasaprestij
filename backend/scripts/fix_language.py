#!/usr/bin/env python3
"""Fix cached questions written in the wrong language (input: scripts/language_audit.py output).

Per item: LLM translation into the required language (keys/structure kept; correct_answer must equal a translated option)
-> structural check + language re-detect + question_validator.gate -> write back. If the item only makes sense in the wrong
language (a Malay poem in an English paper) the LLM says unsuitable: bank items are dropped, anchors are left and reported.
Old anchor_question/question_bank of every touched row go to --backup first. Translated anchors get their lean
interactive_content question/options refreshed, drag step and legacy h5p_content cleared; object_lesson is dropped (backfill regenerates).
  python scripts/fix_language.py --report qa_audit/language_audit_<date>.json [--apply]
"""
import argparse, collections, json, os, re, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dotenv import load_dotenv
load_dotenv(os.path.join(ROOT, ".env"))
from agents import question_validator as qv
from agents.db_client import make_supabase_client
from agents.llm_client import call_llm
import language_audit as la

NAME = {"ms": "Bahasa Melayu", "en": "English", "zh": "Simplified Chinese (简体中文, Malaysian SPM Bahasa Cina register)"}
DROP = ("object_lesson", "object_lesson_v", "prediction_reveal", "options_shuffled")

ap = argparse.ArgumentParser()
ap.add_argument("--report", required=True)
ap.add_argument("--apply", action="store_true")
ap.add_argument("--backup", default=os.path.join(ROOT, "qa_audit/language_fix_backup_2026-11-17.json"))
a = ap.parse_args()
sb = make_supabase_client()


def parse(t):
    d = json.loads(re.search(r"\{.*\}", t, re.S).group(0))
    return d[0] if isinstance(d, list) else d


def prompt(q, target, subject):
    clean = {k: v for k, v in q.items() if k not in DROP}
    return f"""You are fixing a Malaysian KSSM {subject} exam question that is written in the wrong language. It must be written entirely in {NAME[target]}.
Translate every student-visible text field (stimulus/passage, question, options, correct_answer, why_correct/explanation, hints) into {NAME[target]}.
Keep the JSON keys, the number of options and their order, numbers, names and any quoted source text structure exactly. correct_answer must be character-identical to the translated option it refers to. Proper names (Ahmad, SMK Wawasan) stay.
If the item only works in its current language (it tests that language's own grammar, vocabulary, spelling or a poem/proverb of that language, so a translation would no longer test {subject}), return exactly {{"unsuitable": true}}.
Return ONLY the JSON object.

{json.dumps(clean, ensure_ascii=False)}"""


bad = json.load(open(a.report))
by_row = collections.defaultdict(list)
for b in bad:
    by_row[b["row_id"]].append(b)
stats = collections.Counter()
backups = []
for rid, items in by_row.items():
    row = sb.table("topic_anchors").select("*").eq("id", rid).single().execute().data
    anchor, bank = row.get("anchor_question"), list(row.get("question_bank") or [])
    upd, touched = {}, False
    keep_bank = list(bank)
    drop_idx = set()
    for it in items:
        q = anchor if it["where"] == "anchor" else bank[int(it["where"][4:])]
        t = q.get("question_type") or "mcq"
        try:
            new = parse(call_llm(prompt(q, it["expected"], row["subject"]), want_json=True, max_tokens=3000).text)
        except Exception as e:
            stats["llm-error"] += 1; print("llm-error", str(e)[:80]); continue
        if new.get("unsuitable"):
            if it["where"] == "anchor":
                stats["anchor-unsuitable(left)"] += 1; print("ANCHOR UNSUITABLE", row["subject"], row["topic"], it["question"][:70])
            else:
                drop_idx.add(int(it["where"][4:])); stats["bank-dropped"] += 1; touched = True
            continue
        new["question_type"] = q.get("question_type", "mcq")
        for k in ("kbat_level", "difficulty", "dskp_code", "marks", "max_marks"):
            if k in q and k not in new:
                new[k] = q[k]
        opts = new.get("options") or []
        if t == "mcq" and (len(opts) != 4 or str(new.get("correct_answer")) not in [str(x) for x in opts]):
            stats["bad-structure"] += 1; continue
        if la.detect(la.text_of(new)) not in (it["expected"], "unknown"):
            stats["still-wrong-language"] += 1; continue
        if not qv.gate(new, row["subject"], row["topic"], row.get("form_level") or 4, NAME[it["expected"]].split(" (")[0]):
            stats["gate-rejected"] += 1; continue
        stats["fixed"] += 1; touched = True
        if it["where"] == "anchor":
            anchor = new
            ic = dict(row.get("interactive_content") or {})
            if ic:
                ic.update(question=new["question"], options=list(opts), drag=None)
                upd["interactive_content"] = ic
            upd["h5p_content"] = None
        else:
            bank[int(it["where"][4:])] = new
    if not touched:
        continue
    bank = [q for i, q in enumerate(bank) if i not in drop_idx]
    backups.append({"id": rid, "anchor_question": row.get("anchor_question"), "question_bank": row.get("question_bank"),
                    "interactive_content": row.get("interactive_content"), "h5p_content": row.get("h5p_content")})
    upd.update(anchor_question=anchor, question_bank=bank)
    if a.apply:
        json.dump(backups, open(a.backup, "w"), ensure_ascii=False)
        sb.table("topic_anchors").update(upd).eq("id", rid).execute()
print(dict(stats), "APPLIED" if a.apply else "DRY RUN (nothing written)")

#!/usr/bin/env python3
"""Read-only audit: is each cached question (anchor + bank) written in the language its subject/row requires?

Expected language: Bahasa Melayu -> ms, Bahasa Inggeris -> en, Bahasa Cina / Kesusasteraan Cina -> zh,
every other subject -> the row's `language` label (English -> en, Bahasa Melayu/ms -> ms).
Detected from the question text (stimulus + stem + options): CJK ratio, else English vs Malay function-word ratio.
  python scripts/language_audit.py [--out qa_audit/language_audit_<date>.json]
"""
import argparse, collections, json, os, re, sys
from datetime import date
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dotenv import load_dotenv
load_dotenv(os.path.join(ROOT, ".env"))
from agents.db_client import make_supabase_client

CJK = re.compile(r"[一-鿿]")
EN = {"the", "and", "of", "to", "is", "in", "that", "which", "for", "are", "with", "as", "this", "what", "following", "best", "be", "it", "by", "an", "from", "on", "was", "can"}
MS = {"yang", "dan", "di", "untuk", "dengan", "ini", "itu", "dalam", "pada", "adalah", "apakah", "berdasarkan", "kepada", "oleh", "ke", "daripada", "atau", "tidak", "boleh", "manakah", "antara", "satu", "akan", "mereka", "kita"}


def text_of(q):
    if not isinstance(q, dict):
        return ""
    parts = [q.get("stimulus"), q.get("passage"), q.get("question")]
    o = q.get("options")
    if isinstance(o, dict):
        o = list(o.values())
    parts += [str(x) for x in (o or [])]
    return " ".join(str(p) for p in parts if p)


def detect(t):
    letters = re.findall(r"[A-Za-z一-鿿]", t)
    if not letters:
        return "unknown"
    if len(CJK.findall(t)) / len(letters) > 0.25:
        return "zh"
    w = re.findall(r"[a-zA-Z']+", t.lower())
    if len(w) < 6:
        return "unknown"
    en = sum(x in EN for x in w) / len(w)
    ms = sum(x in MS for x in w) / len(w)
    if en > 0.1 and en > 2 * ms:
        return "en"
    if ms > 0.07 and ms > 2 * en:
        return "ms"
    return "unknown"


def expected(subject, label):
    s = (subject or "").lower()
    if "melayu" in s:
        return "ms"
    if "inggeris" in s:
        return "en"
    if "cina" in s:
        return "zh"
    l = (label or "").lower()
    return "ms" if l in ("bahasa melayu", "ms", "bm", "malay") else "en"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "qa_audit", f"language_audit_{date.today()}.json"))
    a = ap.parse_args()
    sb = make_supabase_client()
    rows, o = [], 0
    while True:
        r = sb.table("topic_anchors").select("id,subject,topic,language,anchor_question,question_bank").range(o, o + 499).execute().data
        rows += r
        o += 500
        if len(r) < 500:
            break
    bad, tally = [], collections.defaultdict(lambda: collections.Counter())
    for row in rows:
        exp = expected(row["subject"], row.get("language"))
        items = [("anchor", row.get("anchor_question"))] + [(f"bank{i}", q) for i, q in enumerate(row.get("question_bank") or [])]
        for where, q in items:
            t = text_of(q)
            if not t.strip():
                continue
            d = detect(t)
            tally[row["subject"]]["ok" if d in (exp, "unknown") else "wrong"] += 1
            if d not in (exp, "unknown"):
                bad.append({"row_id": row["id"], "subject": row["subject"], "topic": row["topic"], "row_language": row.get("language"),
                            "where": where, "expected": exp, "detected": d, "question": (q.get("question") or "")[:120]})
    json.dump(bad, open(a.out, "w"), ensure_ascii=False, indent=1)
    print(f"{'subject':28} ok  wrong")
    for s, c in sorted(tally.items(), key=lambda x: -x[1]["wrong"]):
        print(f"{s:28} {c['ok']:4} {c['wrong']:4}")
    print("total wrong", len(bad), "->", a.out)

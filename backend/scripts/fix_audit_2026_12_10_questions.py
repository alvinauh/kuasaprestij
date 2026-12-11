"""One-off content fix from the 2026-12-10 pre-KSTI audit (AUDIT_2026-12-10_KSTI.md §Content).

Fixes 2 wrong anchor questions and removes 12 wrong/doubtful question_bank items.
Bank items are matched by question text (taken from the audit's flat.json), not by index alone.
Backs up every touched row to backups/topic_anchors_audit_2026-12-10.json first.
Run: venv/bin/python scripts/fix_audit_2026_12_10_questions.py [--apply]
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv()
from supabase import create_client

sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
APPLY = "--apply" in sys.argv
FLAT = sys.argv[sys.argv.index("--flat") + 1] if "--flat" in sys.argv else None

REMOVE_BANK = [  # qid from the audit sample
    "3dc3aaa8-ba73-47a3-a692-999c7f7f5735:bank:2",  # Physics: object inside the Earth, g "quadruples"
    "4feb4f4f-95e8-4f3e-9eac-7ece87144db5:bank:0",  # Add Maths: key undefined at x = 2
    "fe885484-ad48-410f-b061-57e042635db4:bank:1",
    "b3bfeebb-8ec3-4843-b7d3-8ab381ad29f7:bank:4",
    "33409222-0f45-403c-9484-99b61f5b4f52:bank:3",
    "f3da86e7-3fb9-4dfc-be37-bc0c1dd82934:bank:1",
    "e085c040-b050-424b-9b8d-910acd16ca9e:bank:0",
    "ca965593-ac9c-4e5d-ab8d-eafebea1a46f:bank:2",
    "4e36c284-c7a1-4714-9282-8af2dacf1053:bank:0",
    "b7d1b682-b89d-405a-8ffd-1d0e821ee95d:bank:1",
    "78feb610-73d1-49a7-984e-0611a1a20df0:bank:0",
    "53ea3506-0534-44f5-bf53-3c10f15c30a0:bank:0",
]

PROB_ID = "6980073d-2da7-4a2c-bc37-d757435d9383"
BIO_ID = "6dfafbb6-68ea-4c6a-b50f-3d344cfba16c"


def fix_probability(q):
    # "12/90" was equal to the key 2/15, and "16/100" equal to the distractor 4/25.
    q["options"] = ["4/15", "4/25", "2/5", "2/15"]
    q["correct_answer"] = "2/15"
    q["distractor_rationale"] = {
        "4/25": "You treated it as WITH replacement: 4/10 × 4/10 = 4/25. After one red is taken, only 3 of 9 are red.",
        "2/5": "2/5 is only the chance that the first marble is red. Both must be red: 2/5 × 1/3.",
        "4/15": "4/10 × 6/9 = 4/15 is red then blue. The question asks for both red.",
    }
    return q


def fix_biology(q):
    # KSSM Biology F4: the ileum is the main site of absorption of digested food.
    q["question"] = "Which section of the small intestine is the main site for absorption of digested food?"
    q["correct_answer"] = "Ileum"
    q["why_correct"] = (
        "The small intestine has three parts: duodenum, jejunum and ileum.\n"
        "The ileum is the longest part and its wall has many villi and microvilli, giving a very large surface area.\n"
        "So most digested food (glucose, amino acids, fatty acids and glycerol) is absorbed in the ileum.\n"
        "The colon is part of the large intestine and mainly absorbs water."
    )
    q["illustrative_notes"] = (
        "Know the three regions of the small intestine (duodenum, jejunum, ileum). "
        "Digestion is completed in the duodenum and ileum; the ileum is the main site of absorption."
    )
    q["distractor_rationale"] = {
        "Jejunum": "Some absorption happens in the jejunum, but the ileum is the main absorption site: it is the longest part and has the most villi.",
        "Duodenum": "You may be thinking of where chyme meets bile and pancreatic juice. The duodenum is mainly for digestion, not absorption.",
        "Colon": "The colon is in the large intestine and mainly absorbs water, not digested food.",
    }
    return q


def main():
    flat = {x["qid"]: x for x in json.load(open(FLAT))} if FLAT else {}
    by_row = {}
    for qid in REMOVE_BANK:
        rid, _, idx = qid.split(":")
        by_row.setdefault(rid, []).append((int(idx), qid))
    ids = sorted(set(by_row) | {PROB_ID, BIO_ID})
    rows = {r["id"]: r for r in sb.table("topic_anchors").select("id,anchor_question,question_bank").in_("id", ids).execute().data}
    os.makedirs("backups", exist_ok=True)
    with open("backups/topic_anchors_audit_2026-12-10.json", "w") as f:
        json.dump(list(rows.values()), f, ensure_ascii=False, indent=1)

    for rid, items in by_row.items():
        bank = rows[rid].get("question_bank") or []
        if isinstance(bank, str):
            bank = json.loads(bank)
        drop = set()
        for idx, qid in items:
            want = (flat.get(qid) or {}).get("q", {}).get("question")
            hit = idx if idx < len(bank) and (want is None or bank[idx].get("question") == want) else None
            if hit is None and want:
                hit = next((i for i, b in enumerate(bank) if b.get("question") == want), None)
            if hit is None:
                print(f"SKIP {qid}: question not found")
                continue
            drop.add(hit)
            print(f"drop {qid} -> index {hit}: {bank[hit].get('question','')[:70]}")
        new_bank = [b for i, b in enumerate(bank) if i not in drop]
        if APPLY and drop:
            sb.table("topic_anchors").update({"question_bank": new_bank}).eq("id", rid).execute()

    for rid, fix in ((PROB_ID, fix_probability), (BIO_ID, fix_biology)):
        q = fix(dict(rows[rid]["anchor_question"]))
        print(f"fix anchor {rid}: {q['question'][:60]} -> {q['correct_answer']}")
        if APPLY:
            sb.table("topic_anchors").update({"anchor_question": q}).eq("id", rid).execute()
    print("APPLIED" if APPLY else "dry run (pass --apply)")


if __name__ == "__main__":
    main()

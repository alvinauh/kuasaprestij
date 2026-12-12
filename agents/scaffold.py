"""Scaffolds for students who are stuck in practice mode.

No LLM call: everything comes from templates plus what is already cached in
`topic_anchors` (syllabus notes, worked examples, key terms, bank question stems).
The current question's own answer, `why_correct` and distractor rationale are never
used, and any cached item that looks like the current question is skipped, so a
scaffold shows how to start, not what to answer.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from typing import Optional

MATH = {"mathematics", "matematik", "additional mathematics", "matematik tambahan", "add maths", "add math"}
SCIENCE = {"science", "sains", "physics", "fizik", "chemistry", "kimia", "biology", "biologi",
           "additional science", "sains tambahan"}
LANGUAGE = {"bahasa inggeris", "english", "bahasa melayu", "bahasa cina", "kesusasteraan inggeris",
            "kesusasteraan cina", "bahasa cina komunikasi"}

_STOP = set("""about above after again against also among because been before being between both can could
did does doing during each from further have having here into its more most other over own same should some
such than that their them then there these they this those through under until very were what when where which
while whom will with would your yang dan atau dengan untuk dalam pada dari kepada oleh adalah ialah itu ini
akan telah juga sebagai kerana supaya apabila antara terhadap setiap bagi serta mereka kita kami anda""".split())

_CACHE: dict = {}
_CACHE_TTL = 600


def subject_family(subject: str) -> str:
    s = (subject or "").strip().lower()
    if s in MATH or "matemati" in s or "mathemati" in s:
        return "math"
    if s in LANGUAGE or s.startswith("bahasa") or "kesusasteraan" in s or "literature" in s:
        return "language"
    if s in SCIENCE or any(k in s for k in ("sains", "science", "fizik", "physics", "kimia", "chem", "biolog")):
        return "science"
    return "humanities"


def _lang(language: str, subject: str) -> str:
    s = (subject or "").lower()
    if "melayu" in s:
        return "ms"
    if "cina" in s or "chinese" in s:
        return "zh"
    if "inggeris" in s or "english" in s:
        return "en"
    l = (language or "").lower()
    if l.startswith(("ms", "bm", "malay", "bahasa")):
        return "ms"
    if l.startswith(("zh", "chin", "cn")):
        return "zh"
    return "en"


def _tokens(text: str) -> set:
    return {w for w in re.findall(r"[\w]+", (text or "").lower()) if len(w) > 2}


def _similar(a: str, b: str) -> bool:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) >= 0.45


_MS_WORDS = {"yang", "dan", "untuk", "pelajar", "dalam", "dengan", "adalah", "ialah", "pada", "kepada", "apakah",
             "berdasarkan", "bagaimana", "mengapakah", "tentang", "serta", "oleh"}


def _is_lang(text: str, lang: str) -> bool:
    """Cheap language check so an English student is not shown Malay notes (cached rows mix both)."""
    if re.search(r"[\u4e00-\u9fff]", text or ""):
        return lang == "zh"
    words = re.findall(r"[a-z]+", (text or "").lower())
    if not words:
        return True
    ms_hits = sum(1 for w in words if w in _MS_WORDS)
    is_ms = ms_hits >= 2 or ms_hits / len(words) > 0.06
    return is_ms if lang == "ms" else (not is_ms and lang == "en") or lang == "zh" and not is_ms


def _sentences(text: str, limit: int = 3, max_len: int = 220) -> list:
    out = []
    for s in re.split(r"(?<=[.!?])\s+|\n+", (text or "").strip()):
        s = s.strip()
        if 25 <= len(s) <= max_len:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _load_material(supabase, subject: str, topic: str) -> dict:
    key = (subject, topic)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    notes: list = []
    examples: list = []
    stems: list = []   # (question text, stimulus)
    rationales: list = []
    n_rows = 0
    try:
        q = supabase.table("topic_anchors").select(
            "anchor_question,question_bank,worked_example,topic"
        ).eq("subject", subject)
        rows = (q.eq("topic", topic).limit(12).execute().data) or []
        if not rows:
            rows = (q.limit(15).execute().data) or []
        n_rows = len(rows)
        for r in rows:
            if r.get("worked_example"):
                examples.append(str(r["worked_example"]).strip())
            items = []
            aq = r.get("anchor_question")
            if isinstance(aq, dict) and aq.get("question"):
                items.append(aq)
            bank = r.get("question_bank")
            if isinstance(bank, list):
                items += [b for b in bank if isinstance(b, dict)]
            for it in items:
                if it.get("illustrative_notes"):
                    notes.append(str(it["illustrative_notes"]))
                if it.get("question"):
                    stems.append((str(it["question"]), str(it.get("stimulus") or "")))
                if it.get("why_correct"):
                    rationales.append(str(it["why_correct"]))
    except Exception:
        pass
    mat = {"notes": notes, "examples": examples, "stems": stems, "rationales": rationales, "rows": n_rows}
    _CACHE[key] = (time.time(), mat)
    return mat


def _key_terms(material: dict, exclude: str, n: int = 7) -> list:
    counts: Counter = Counter()
    texts = list(material["notes"]) + [q for q, _ in material["stems"]] + material["rationales"][:6]
    ex = _tokens(exclude)
    for t in texts:
        for w in re.findall(r"[A-Za-z][A-Za-z\-]{5,}", t):
            lw = w.lower()
            if lw not in _STOP and lw not in ex:
                counts[lw] += 1
    return [w for w, c in counts.most_common(n * 2) if c >= 2][:n]


_CMD = re.compile(
    r"\b(find|calculate|solve|determine|express|simplify|show that|prove|sketch|state|explain|describe|"
    r"differentiate|integrate|evaluate|cari|hitung|selesaikan|tentukan|ungkapkan|permudahkan|tunjukkan|"
    r"buktikan|lakarkan|nyatakan|terangkan|huraikan)\b", re.I)


def _givens_and_asked(text: str) -> tuple:
    """Split the question into the data it gives and the clause that says what to find."""
    givens, asked = [], None
    for s in re.split(r"(?<=[.;?!])\s+|\n+", text or ""):
        s = s.strip()
        if not s:
            continue
        m = _CMD.search(s)
        if m and asked is None:
            asked = s[m.start():][:220]
            s = s[:m.start()].strip(" ,;:")
        if s and re.search(r"\d|=", s) and len(s) < 200:
            givens.append(s)
    return givens[:4], asked


def _marks_line(marks: Optional[int], ms: bool) -> Optional[str]:
    if not marks or marks < 2:
        return None
    return (f"Soalan ini {marks} markah: tulis sekurang-kurangnya {marks} langkah atau isi yang jelas."
            if ms else f"This is worth {marks} marks: write at least {marks} clear steps or points.")


def _math(question, stimulus, subject, ms, marks, material, qtype) -> dict:
    add = "tambahan" in subject.lower() or "additional" in subject.lower()
    text = f"{stimulus or ''}\n{question}"
    givens, asked = _givens_and_asked(text)
    notes = [s for n in material["notes"] for s in _sentences(n, 1)][:2]
    steps = []
    steps.append({
        "title": "Tulis apa yang diberi" if ms else "Write down what you are given",
        "body": ("Salin data daripada soalan ke kertas kerja anda:" if ms
                 else "Copy the data from the question onto your working paper:"),
        "items": givens or (["Senaraikan setiap nombor, simbol dan syarat yang dinyatakan."] if ms
                            else ["List every number, symbol and condition stated."]),
    })
    steps.append({
        "title": "Apa yang perlu dicari?" if ms else "What must you find?",
        "body": (asked or ("Cari perkataan arahan (cari, hitung, selesaikan…) dan tulis sasaran anda dalam satu ayat."
                           if ms else "Find the command word (find, calculate, solve…) and write your target in one sentence.")),
    })
    tool = notes or ([("Ingat semula rumus atau kaedah dalam topik ini sebelum menggantikan nombor."
                       if ms else "Recall the formula or method for this topic before substituting numbers.")])
    steps.append({
        "title": "Pilih kaedah" if ms else "Pick your method",
        "body": ("Idea daripada nota topik ini:" if ms else "From this topic's notes:") if notes else tool[0],
        "items": notes if notes else [],
    })
    steps.append({
        "title": "Mulakan langkah pertama" if ms else "Do just the first step",
        "body": (("Tulis rumus dahulu, kemudian gantikan nilai. Satu baris setiap langkah — markah kaedah diberi untuk "
                  "setiap langkah yang ditunjukkan.") if add and ms else
                 ("Write the formula first, then substitute. One line per step: method marks are given for every "
                  "step you show.") if add else
                 ("Buat satu pengiraan sahaja dahulu dan tulis hasilnya." if ms
                  else "Do one calculation only and write its result.")),
    })
    steps.append({
        "title": "Semak jawapan" if ms else "Check your answer",
        "body": ("Gantikan jawapan ke dalam soalan. Adakah tanda, unit dan saiz nombor munasabah?" if ms
                 else "Put your answer back into the question. Do the sign, units and size make sense?"),
    })
    m = _marks_line(marks, ms)
    if m:
        steps[-1]["items"] = [m]
    similar = next((e for e in material["examples"] if e and not _similar(e, text)), None)
    return {"steps": steps, "similar_example": similar[:700] if similar else None}


_STARTERS = {
    "en": ["In my opinion,", "One important point is that", "For example,", "This shows that",
           "As a result,", "On the other hand,", "In conclusion,"],
    "ms": ["Pada pendapat saya,", "Salah satu isi penting ialah", "Contohnya,", "Hal ini menunjukkan bahawa",
           "Akibatnya,", "Sebaliknya,", "Kesimpulannya,"],
    "zh": ["我认为", "首先，", "例如，", "这说明了", "因此，", "另一方面，", "总而言之，"],
}
_CONNECTORS = {
    "en": ["firstly / secondly / finally", "however", "moreover", "therefore", "for instance", "although"],
    "ms": ["pertama / kedua / akhir sekali", "namun begitu", "tambahan pula", "oleh itu", "misalnya", "walaupun"],
    "zh": ["首先 / 其次 / 最后", "然而", "此外", "因此", "比如", "虽然"],
}


def _language(question, subject, lang, marks, material, qtype, topic) -> dict:
    ms, zh = lang == "ms", lang == "zh"
    writing = qtype in ("essay", "short_answer") or any(
        k in (topic or "").lower() for k in ("writing", "karangan", "penulisan", "作文", "menulis"))
    think = [q for q, _ in material["stems"] if not _similar(q, question)][:3]
    notes = [s for n in material["notes"] for s in _sentences(n, 1)][:2]
    if writing:
        if zh:
            plan = ["开头：用一句话点出题目的中心。", "内容：写两到三个要点，每个要点配一个例子。", "结尾：呼应开头并表明看法。"]
            titles = ("先做简单的计划", "每个要点怎么写", "想一想")
        elif ms:
            plan = ["Pendahuluan: satu atau dua ayat yang memperkenalkan tajuk.",
                    "Isi 1, 2, 3: setiap isi = isi utama + huraian + contoh.",
                    "Penutup: ringkaskan dan beri pandangan anda."]
            titles = ("Rangka ringkas dahulu", "Cara menulis setiap isi", "Fikirkan")
        else:
            plan = ["Opening: one or two sentences that introduce the topic and who you are writing to.",
                    "Body: 2–3 paragraphs. In each, use PEEL: Point, Evidence/example, Explain, Link back to the title.",
                    "Ending: sum up and give your view or a call to action."]
            titles = ("Plan before you write", "How to build each paragraph", "Think about")
        steps = [
            {"title": titles[0], "body": "", "items": plan},
            {"title": titles[1], "body": ("Gunakan permulaan ayat ini:" if ms else "试试这些句子开头：" if zh
                                          else "Try these sentence starters:"),
             "items": _STARTERS[lang]},
            {"title": titles[2], "body": ("Soalan untuk mencetuskan idea anda:" if ms else "想一想这些问题：" if zh
                                          else "Questions to spark your ideas:"),
             "items": (think or notes or [("Siapa yang membaca ini dan apa tujuan anda?" if ms
                                           else "Who is reading this and why are you writing?")])},
        ]
        m = _marks_line(marks, ms)
        if m:
            steps[0]["items"] = plan + [m]
        return {"steps": steps, "connectors": _CONNECTORS[lang], "starters": _STARTERS[lang]}
    steps = [
        {"title": "Baca soalan dahulu" if ms else "Read the question first",
         "body": ("Garis bawah kata kunci dalam soalan dan petikan, kemudian baca petikan." if ms
                  else "Underline the keywords in the question, then read the passage looking for them.")},
        {"title": "Singkirkan jawapan yang salah" if ms else "Cross out what is clearly wrong",
         "body": ("Pilihan yang bercanggah dengan petikan atau terlalu melampau boleh dibuang dahulu." if ms
                  else "Options that contradict the text or go too far can be removed first.")},
    ]
    if notes:
        steps.append({"title": "Idea daripada nota topik" if ms else "Idea from the topic notes",
                      "body": "", "items": notes})
    return {"steps": steps, "connectors": _CONNECTORS[lang]}


def _science(question, stimulus, subject, ms, marks, material, qtype) -> dict:
    text = f"{stimulus or ''}\n{question}"
    notes = [s for n in material["notes"] for s in _sentences(n, 1)][:2]
    terms = _key_terms(material, text)
    steps = [
        {"title": "Apakah konsep yang diuji?" if ms else "What concept is being tested?",
         "body": ("Namakan proses, hukum atau istilah dalam satu frasa." if ms
                  else "Name the process, law or term in one phrase."),
         "items": notes},
        {"title": "Kenal pasti pemboleh ubah / bahagian" if ms else "Spot the variables or parts",
         "body": ("Apakah yang berubah, apakah yang diukur, apakah yang dimalarkan? Atau bahagian mana dalam rajah?" if ms
                  else "What changes, what is measured, what stays constant? Or which part of the diagram?")},
    ]
    if qtype == "mcq":
        steps.append({"title": "Uji setiap pilihan" if ms else "Test each option",
                      "body": ("Bagi setiap pilihan tanya: adakah ia benar tentang konsep ini? Buang yang jelas salah." if ms
                               else "For each option ask: is this true of the concept? Remove the clearly wrong ones.")})
    else:
        steps.append({"title": "Bina jawapan: sebab → akibat" if ms else "Build the answer: cause → effect",
                      "body": ("Gunakan bentuk: 'Kerana ___, maka ___.' Satu isi bagi setiap markah." if ms
                               else "Use the frame: 'Because ___, so ___.' One point for every mark."),
                      "items": [m for m in [_marks_line(marks, ms)] if m]})
    if terms:
        steps.append({"title": "Istilah penting untuk digunakan" if ms else "Key terms to use",
                      "body": "", "items": terms})
    if any(k in text.lower() for k in ("calculate", "hitung", "speed", "force", "halaju", "daya", "mol", "jisim", "mass")):
        steps.append({"title": "Pengiraan" if ms else "If it is a calculation",
                      "body": ("Tulis rumus, gantikan nilai dengan unit, kemudian beri jawapan dengan unit." if ms
                               else "Write the formula, substitute values with units, then give the answer with its unit.")})
    return {"steps": steps}


def _humanities(question, subject, ms, marks, material, qtype) -> dict:
    terms = _key_terms(material, question)
    steps = [
        {"title": "Apa yang diminta?" if ms else "What is being asked?",
         "body": ("Bulatkan kata arahan (jelaskan, bincangkan, huraikan) dan kata kunci." if ms
                  else "Circle the command word (explain, discuss, describe) and the keywords.")},
        {"title": "Rangka satu isi" if ms else "Outline one point",
         "body": ("Isi → huraian → contoh/bukti → kesan." if ms else "Point → explanation → example/evidence → effect."),
         "items": [m for m in [_marks_line(marks, ms)] if m]},
    ]
    if terms:
        steps.append({"title": "Istilah topik" if ms else "Topic vocabulary", "body": "", "items": terms})
    return {"steps": steps}


def _filter_lang(material: dict, lang: str) -> dict:
    return {
        "notes": [n for n in material["notes"] if _is_lang(n, lang)],
        "examples": [e for e in material["examples"] if _is_lang(e, lang)],
        "stems": [(q, st) for q, st in material["stems"] if _is_lang(q, lang) and q.rstrip().endswith("?") and len(q) < 140],
        "rationales": [r for r in material["rationales"] if _is_lang(r, lang)],
        "rows": material["rows"],
    }


def build_scaffold(supabase, *, subject: str, topic: str, language: str = "", question: str = "",
                   stimulus: str = "", question_type: str = "mcq", marks: Optional[int] = None) -> dict:
    fam = subject_family(subject)
    lang = _lang(language, subject)
    ms = lang == "ms"
    material = _filter_lang(_load_material(supabase, subject, topic), lang)
    if fam == "math":
        out = _math(question, stimulus, subject, ms, marks, material, question_type)
    elif fam == "language":
        out = _language(question, subject, lang, marks, material, question_type, topic)
    elif fam == "science":
        out = _science(question, stimulus, subject, ms, marks, material, question_type)
    else:
        out = _humanities(question, subject, ms, marks, material, question_type)
    out.update({"family": fam, "lang": lang, "cached_rows": material["rows"],
                "title": "Tak tahu nak mula? Ikut langkah ini" if ms else "Not sure how to start? Take it one step at a time"})
    return out

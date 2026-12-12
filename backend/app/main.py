from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, Form, Header, Depends, File, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse, Response, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import Optional, Dict, List

import asyncio
import functools
import logging

logger = logging.getLogger("kuasaprestij")
import edge_tts
import hashlib
import re
import json
import hmac
import os
import random
import secrets
import time
import uuid as _uuid
from datetime import datetime, timezone, timedelta

from app.error_logger import log_error
from app.telemetry import TraceMiddleware, log_span, set_llm_context
from app.insights import run_insights, format_digest

from agents.orchestrator import (
    retriever_node,
    studio_node,
    generator_node,
    evaluator_node,
    enrich_mcq_event,
    mastery_updater_node,
    AgentState,
    supabase,
    KSSM_TOPICS,
    KSSM_TOPICS_BY_FORM,
    essay_topics_for,
    _get_dynamic_subjects,
    _language_composition_spec,
    generate_writing_challenge,
    _llm_call,
    _generate_tts_audio,
    generate_kokoro_wav,
    _h5p_to_lean,
    _lang_config,
)
from agents.lesson_agent import get_or_create_lesson, generate_lesson, get_cached_lesson
from agents.quiz_agent import generate_quiz
from agents.feedback_loop import process_pending_batch
from agents.chat_agent import chat as lesson_chat, get_chat_history
from agents.remediation_planner import get_top_suggestion, plan_for_student
from agents.teacher_agent import run_teacher_chat, get_teacher_history, confirm_assignment, _save_turn as save_teacher_turn
from agents import teacher_memory
from agents.document_extractor import extract_document
from agents.llm_client import call_llm
from agents.object_lesson import auto_object_lessons, generate_object_lesson
from agents.feedback_quality import run_feedback_quality_audit
from schemas.assessment import _extract_json_payload
from agents.telegram_agent import send_telegram, alert_admin

app = FastAPI(title="KuasaPrestij Intelligence Core")

@app.exception_handler(Exception)
async def _global_exception_handler(request: Request, exc: Exception):
    context = f"{request.method} {request.url.path}"
    log_error(exc, context=context)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


_SUBJECT_LANGUAGE_MAP = {
    "Bahasa Cina": "Bahasa Cina",
    "Bahasa Melayu": "Bahasa Melayu",
    "Bahasa Inggeris": "English",
}

# KBAT difficulty arc: Q1=C2, Q2=C3, Q3=C4, Q4+=C5
# Q1 is always served from the anchor cache (studio_node) at Memahami.
# Q2+ are generated fresh by generator_node at escalating cognitive levels.
KBAT_SEQUENCE = ["Memahami", "Mengaplikasi", "Menganalisis", "Menilai"]
_KBAT_DIFFICULTY_RANK = {level: i for i, level in enumerate(KBAT_SEQUENCE)}

def _easiest_q1_candidates(candidates: list) -> list:
    """Q1 is a warm-up (see _Q1_WARMUP_RULE in orchestrator.py), but a non-MCQ
    question_bank accumulates items generated at every KBAT level across many
    sessions (Q2+ generator_node output gets cached there too). Narrow to the
    lowest kbat_level actually present so Q1 never hands a non-MCQ student a
    Q3/Q4-difficulty item at random. Items missing kbat_level (legacy cache)
    rank last — included only if nothing easier exists."""
    if not candidates:
        return candidates
    ranked = [(c, _KBAT_DIFFICULTY_RANK.get(c.get("kbat_level"), len(KBAT_SEQUENCE))) for c in candidates]
    min_rank = min(r for _, r in ranked)
    return [c for c, r in ranked if r == min_rank]

# ── Accommodation / pace profile (special-needs support) ──────────────────────
# A student's condition-derived profile (set by a teacher via /derive_accommodations)
# lives in profiles.preferences. The engine reads it to adapt pace + surface flags.
_DEFAULT_PACE = {
    "session_length": 10, "break_cadence": 0, "difficulty_ramp": "normal",
    "time_limits": "normal", "feedback_style": "instant",
}

def _load_accommodation_context(student_id: str) -> dict:
    """Best-effort read of a student's derived accommodation flags + pace profile."""
    try:
        res = supabase.table("profiles").select("preferences").eq("id", student_id).single().execute()
        prefs = (res.data or {}).get("preferences") or {}
    except Exception:
        prefs = {}
    return {
        "accommodations": prefs.get("accommodations") or {},
        "pace_profile": {**_DEFAULT_PACE, **(prefs.get("pace_profile") or {})},
    }

def _kbat_index(answered_count: int, ramp: str) -> int:
    """Map answered_count -> KBAT index, modulated by difficulty_ramp.
    gentle: 2 questions per level (slower climb); fast: 2 levels per question."""
    if ramp == "gentle":
        idx = answered_count // 2
    elif ramp == "fast":
        idx = answered_count * 2
    else:
        idx = answered_count
    return min(max(idx, 0), len(KBAT_SEQUENCE) - 1)

def _effective_language(subject: str, requested: str) -> str:
    """For language subjects, override the requested language to match the subject medium."""
    return _SUBJECT_LANGUAGE_MAP.get(subject, requested)

# Languages that should be auto-populated whenever content is generated for any other language.
_CROSS_POPULATE_LANGS = ["English", "Bahasa Melayu"]

def _cross_populate_content(
    background_tasks: BackgroundTasks,
    topic: str,
    subject: str,
    form_level: int,
    generated_language: str,
):
    """
    After generating content in one language, queue background tasks to ensure the
    other languages are also cached. get_or_create_lesson and _prewarm_topic_anchor
    both no-op if content already exists, so this is safe to call unconditionally.
    Language-medium subjects (Bahasa Melayu, Bahasa Inggeris, Bahasa Cina) are skipped
    because they have a fixed language that doesn't cross-populate.
    """
    if subject in _SUBJECT_LANGUAGE_MAP:
        return  # language-medium subject — don't cross-populate
    for lang in _CROSS_POPULATE_LANGS:
        if lang == generated_language:
            continue
        background_tasks.add_task(
            get_or_create_lesson, topic, subject, form_level, lang
        )
        background_tasks.add_task(
            _prewarm_topic_anchor, topic, subject, lang, form_level
        )

# Student-data routes take the student's id from the URL or JSON body. This guard checks that
# the caller is that student, one of their teachers, or an admin. A token that is sent is always
# checked; a missing token is refused only when STUDENT_API_AUTH=enforce (default: same as
# SUBMIT_ANSWER_AUTH), so app builds that don't send tokens yet (offline PWA) keep working.
_STUDENT_PATH_ROUTES = [
    re.compile(p) for p in (
        r"^/chat/history/session/[^/]+/(?P<sid>[^/]+)$",
        r"^/chat/history/[^/]+/(?P<sid>[^/]+)$",
        r"^/suggest_topic/(?P<sid>[^/]+)$",
        r"^/remediation_plan/(?P<sid>[^/]+)$",
        r"^/student/tasks/(?P<sid>[^/]+)$",
        r"^/diagnostic_status/(?P<sid>[^/]+)$",
        r"^/diagnostic_progress/(?P<sid>[^/]+)$",
        r"^/student_coach/(?P<sid>[^/]+)$",
        r"^/student/coins/(?P<sid>[^/]+)$",
        r"^/student/perks/(?P<sid>[^/]+)$",
        r"^/question_history/(?P<sid>[^/]+)$",
    )
]
# Paid-LLM routes with no student id: any signed-in user.
_LOGIN_ROUTES = {"/generate_lesson", "/writing_game_challenge"}
_STUDENT_BODY_ROUTES = {
    "/start_session", "/start_diagnostic_session", "/penalty_game_result", "/chat",
    "/resume_session", "/submit_feedback", "/perks/purchase", "/perks/use",
}


class StudentAccessGuard:
    """Pure ASGI middleware (so the request body can be read and replayed to the route)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("GET", "POST"):
            return await self.app(scope, receive, send)
        path = scope["path"]
        sid = None
        for rx in _STUDENT_PATH_ROUTES:
            m = rx.match(path)
            if m:
                sid = m.group("sid")
                break
        replay = None
        if sid is None and scope["method"] == "POST" and path in _STUDENT_BODY_ROUTES:
            chunks, more = [], True
            while more:
                msg = await receive()
                chunks.append(msg.get("body", b""))
                more = msg.get("more_body", False)
            body = b"".join(chunks)
            try:
                data = json.loads(body or b"{}")
                if isinstance(data, list):
                    data = data[0] if data else {}
                sid = data.get("student_id") if isinstance(data, dict) else None
            except Exception:
                sid = None
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return {"type": "http.request", "body": b"", "more_body": False}
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}

        if sid and sid != "undefined":
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            denied = await _student_access_denial(headers.get("authorization", ""), sid, path)
            if denied:
                status, detail = denied
                payload = json.dumps({"detail": detail}).encode()
                await send({"type": "http.response.start", "status": status,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": payload})
                return
        elif path in _LOGIN_ROUTES:
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            denied = await _login_denial(headers.get("authorization", ""), path)
            if denied:
                status, detail = denied
                await send({"type": "http.response.start", "status": status,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": json.dumps({"detail": detail}).encode()})
                return
        return await self.app(scope, replay or receive, send)


async def _login_denial(auth: str, path: str) -> Optional[tuple]:
    """(status, message) unless the caller is signed in (paid-LLM routes without a student id)."""
    if not auth.lower().startswith("bearer "):
        if STUDENT_API_AUTH == "enforce":
            return 401, "Please sign in again."
        print(f"[auth] {path} without a token; allowed while STUDENT_API_AUTH=warn")
        return None
    if not await _token_uid(auth.split(" ", 1)[1].strip()):
        return 401, "Invalid or expired session"
    return None


async def _student_access_denial(auth: str, student_id: str, path: str) -> Optional[tuple]:
    """(status, message) if the caller may not act for student_id, else None."""
    if not auth.lower().startswith("bearer "):
        if STUDENT_API_AUTH == "enforce":
            return 401, "Please sign in again."
        print(f"[auth] {path} without a token (student {student_id}); allowed while STUDENT_API_AUTH=warn")
        return None
    uid = await _token_uid(auth.split(" ", 1)[1].strip())
    if not uid:
        return 401, "Invalid or expired session"
    if uid == student_id:
        return None
    if await _is_admin(uid) or await _teacher_owns_student(uid, student_id):
        return None
    return 403, "You can only access your own account."


app.add_middleware(StudentAccessGuard)

app.add_middleware(
    CORSMiddleware,
    # Exact origins only. kuasa.tech / kuasaprestij.tech expired and *.lovable.app / *.run.app are
    # registrable by anyone, so wildcards there let other sites make credentialed calls.
    allow_origins=[
        "https://skor.space",
        "https://www.skor.space",
        "https://api.skor.space",
        "https://kuasaprestij-frontend-746801891568.asia-southeast1.run.app",
        "https://kuasaprestij-offline-746801891568.asia-southeast1.run.app",
        "https://kuasaprestij-offline-u2vjywr5zq-as.a.run.app",
        "http://localhost:5173",
        "http://localhost:5174",
        "http://localhost:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# TraceMiddleware is outermost (added last = runs first in Starlette's LIFO order)
app.add_middleware(TraceMiddleware)


class StartSessionRequest(BaseModel):
    student_id: str
    topic: str
    subject: str                        # e.g. "Physics", "Biology"
    curriculum: str = ""                # deprecated alias for subject; kept for backward compat
    language: str = "English"
    is_adaptive: bool = False
    question_type: str = "mcq"          # "mcq" | "short_answer" | "essay"
    form_level: int = 4                 # used for lesson lookup

class DiagnosticSessionRequest(BaseModel):
    student_id: str
    language: str = "English"
    form_level: int = 4

class SubmitAnswerRequest(BaseModel):
    student_id: str
    topic: str
    subject: str                        # e.g. "Physics", "Biology"
    curriculum: str = ""                # deprecated alias; kept for backward compat
    student_answer: str
    sequence: Optional[List[str]] = None  # step_sort: ordered chunk ids the student placed
    draft: dict
    language: str = "English"
    question_type: str = "mcq"          # "mcq" | "short_answer" | "step_sort" | "essay"
    is_adaptive: bool = False
    session_id: Optional[str] = None    # if provided, session progress is updated
    # Offline app replay (all optional; online callers never send them)
    client_attempt_id: Optional[str] = None  # queue item id: makes retries idempotent
    answered_at: Optional[str] = None        # ISO time the student answered offline
    model_version: Optional[str] = None      # on-device SLM that gave the provisional result
    provisional: Optional[dict] = None       # what the device showed: {is_correct, feedback, ...}


def _create_quiz_session(student_id: str, topic: str, subject: str, language: str,
                          question_type: str, is_adaptive: bool, lesson_id: Optional[str],
                          draft: Optional[dict]) -> str:
    """Insert a new quiz_sessions row and return its id."""
    # Omit wrong_count/streak/score — rely on DB column defaults (set by gamification.sql).
    # This keeps session creation working even if the migration hasn't been applied yet.
    row = {
        "student_id": student_id,
        "topic": topic,
        "subject": subject,
        "language": language,
        "question_type": question_type,
        "is_adaptive": is_adaptive,
        "lesson_id": lesson_id,
        "current_draft": draft,
        "answered_count": 0,
        "mastery_score": 0.0,
        "status": "active",
    }
    res = supabase.table("quiz_sessions").insert(row).execute()
    if not res.data:
        raise HTTPException(status_code=500, detail="Failed to create quiz session")
    return res.data[0]["id"]


_ANSWER_FIELDS = frozenset({
    "correct_answer", "distractor_rationale",
    "sample_answer", "model_answer",
    "marking_rubric", "marking_rubric_bands",
})

def _strip_answer_fields(draft: Optional[dict]) -> Optional[dict]:
    """Remove server-only answer fields before sending a question to the client."""
    if not draft:
        return draft
    return {k: v for k, v in draft.items() if k not in _ANSWER_FIELDS}


# Markers of an LLM fallback/error draft (generator_node returns these when all
# providers cool or JSON parsing fails). These must NEVER be cached to the
# question_bank — a cached fallback poisons the topic forever ("API Rate Limit
# Hit" with placeholder A/B/C/D options served on every subsequent visit).
_FALLBACK_MARKERS = ("API Rate Limit Hit", "System error fallback", "Please try again in 1 minute")

def _quality_gate(draft, subject, topic, form_level, language) -> bool:
    """True if a generated question may be cached permanently (see agents/question_validator.py)."""
    from agents.question_validator import gate
    row = _ac.fetch_sync(supabase, topic, language, form_level)  # a topic-level diagram counts as a visual
    return gate(draft, subject, topic, form_level, language, has_visual=bool(row and row.get("diagram_svg")))


def _is_fallback_draft(draft: Optional[dict]) -> bool:
    """True if this draft is an LLM error/fallback that must not be cached or served."""
    if not draft or not isinstance(draft, dict):
        return True
    q = str(draft.get("question", ""))
    if any(m in q for m in _FALLBACK_MARKERS):
        return True
    # Placeholder options with no real answer text
    if draft.get("options") == ["A", "B", "C", "D"]:
        return True
    return False


_LETTER_ONLY = re.compile(r"^\(?[A-Da-d][).:]?$")
# The generator prompt's JSON template, copied back by a model instead of filled in.
_TEMPLATE_OPTION = re.compile(r"^option [A-Da-d]( text)?$", re.I)
_TEMPLATE_QUESTION = ("The question stem only", "option A text")

def _usable_draft(draft: Optional[dict], question_type: str = "mcq") -> bool:
    """A question a student can actually answer: real text and, for MCQ/listening,
    four non-empty answer texts (not bare "A"/"B"/"C"/"D" placeholders)."""
    if _is_fallback_draft(draft) or not draft.get("question"):
        return False
    if any(m in str(draft.get("question")) for m in _TEMPLATE_QUESTION):
        return False
    wanted = question_type or "mcq"
    qtype = draft.get("question_type") or wanted
    mcq_like = ("mcq", "listening")
    if (qtype in mcq_like) != (wanted in mcq_like) or (wanted not in mcq_like and qtype != wanted):
        return False  # e.g. a short-answer question served to an MCQ session
    if qtype in mcq_like:
        opts = draft.get("options")
        if isinstance(opts, dict):
            opts = [opts.get(k) for k in "ABCD"]
        if not isinstance(opts, list) or len(opts) < 4:
            return False
        texts = [str(o or "").strip() for o in opts[:4]]
        if any(not t or _LETTER_ONLY.match(t) or _TEMPLATE_OPTION.match(t) for t in texts):
            return False
        if len({t.lower() for t in texts}) < 4:  # duplicate options: nothing to choose between
            return False
    return True


QUESTION_UNAVAILABLE = "We couldn't prepare a question right now. Please try again in a moment."

async def _ensure_usable_draft(state: dict, topic: str, language: str, form_level: int,
                               question_type: str, regenerate) -> None:
    """Never serve a broken question (empty, rate-limit placeholder, or MCQ without
    answer texts). Regenerate once, then fall back to a cached question for the topic,
    else 503 so the client retries instead of showing A/B/C/D with no answers."""
    if _usable_draft(state.get("draft"), question_type):
        return
    print(f"[Draft guard] unusable {question_type} draft for {topic} ({language}) — regenerating")
    state["draft"] = None
    try:
        state.update(await regenerate())
    except Exception as e:
        print(f"[Draft guard] regenerate failed: {e}")
    if _usable_draft(state.get("draft"), question_type):
        return
    try:
        row = await _get_anchor_row(topic, language, form_level)
        cached = [q for q in [(row or {}).get("anchor_question")] + list((row or {}).get("question_bank") or [])
                  if isinstance(q, dict) and (q.get("question_type") or "mcq") == question_type
                  and _usable_draft(q, question_type)]
        if cached:
            state["draft"] = random.choice(cached)
            print(f"[Draft guard] served a cached {question_type} for {topic}")
            return
    except Exception as e:
        print(f"[Draft guard] bank fallback failed: {e}")
    raise HTTPException(503, QUESTION_UNAVAILABLE)


def _flatten_lesson(data: dict) -> dict:
    """Return lesson dict with notes_json merged to top level, _source_chunks removed."""
    if not data:
        return {}
    data = dict(data)
    data.pop("_source_chunks", None)  # M4: strip if promoted to top level
    notes_json = data.pop("notes_json", None) or {}
    notes_json.pop("_source_chunks", None)
    return {**data, **notes_json}


async def _timed_node(trace_id: str, node_func, state: AgentState) -> dict:
    """Run a blocking agent node in a thread and emit a telemetry span for its duration."""
    set_llm_context(trace_id, node_func.__name__)  # propagates into the thread via ContextVar copy
    start = time.perf_counter()
    status = "ok"
    try:
        return await asyncio.to_thread(node_func, state)
    except Exception:
        status = "error"
        raise
    finally:
        log_span(trace_id, node_func.__name__, state.get("topic", ""),
                 (time.perf_counter() - start) * 1000, status)


from app import anchor_cache as _ac

async def _get_anchor_row(topic: str, language: str, form_level: int) -> Optional[dict]:
    """Return the full topic_anchors row, served from shared in-memory cache (5-min TTL)."""
    row = _ac.get(topic, language, form_level)
    if row is not None:
        return row
    res = await asyncio.to_thread(
        lambda: supabase.table("topic_anchors")
            .select("*")
            .eq("topic", topic)
            .eq("language", language)
            .eq("form_level", form_level)
            .limit(1)
            .execute()
    )
    row = res.data[0] if res.data else None
    _ac.put(topic, language, form_level, row)
    return row

def _anchor_invalidate(topic: str, language: str, form_level: int):
    _ac.invalidate(topic, language, form_level)

async def _check_anchor_cache(topic: str, language: str, form_level: int = 4) -> bool:
    """Returns True if a cached anchor exists (uses in-memory cache)."""
    return (await _get_anchor_row(topic, language, form_level)) is not None


async def _generate_listening_audio(session_id: str, passage: str, topic: str, language: str):
    """TTS disabled — no-op. Listening questions will not have audio until TTS is re-enabled."""
    print(f"[Listening TTS] Skipped (TTS disabled) for session {session_id}")


async def _prefetch_next_question(
    session_id: str,
    student_id: str,
    topic: str,
    subject: str,
    language: str,
    question_type: str,
    is_adaptive: bool,
    total_answers: int = 0,
    form_level: int = 4,
):
    """Background task: generate the next question and park it on the session row.
    Q1–Q3: served from question_bank cache (no LLM call); bank grows as questions are generated.
    Q4+: fully adaptive, personalized to student error history.
    Called after /submit_answer and immediately when Q1 is served."""
    print(f"[Prefetch] Next {question_type} for session {session_id} (answer #{total_answers})...")
    try:
        use_adaptive = is_adaptive and total_answers >= 3

        # Q2/Q3 — try the question bank first (zero LLM cost)
        if not use_adaptive:
            try:
                _anchor_row = await _get_anchor_row(topic, language, form_level)
                # Same type as the session asked for: an MCQ session was being handed
                # the bank's short-answer questions, which then showed with no options.
                bank = [q for q in ((_anchor_row.get("question_bank") or []) if _anchor_row else [])
                        if isinstance(q, dict) and _usable_draft(q, question_type)]
                if bank:
                    # Exclude every question the student has already seen this session.
                    try:
                        cur_res = await asyncio.to_thread(
                            lambda: supabase.table("quiz_sessions")
                                .select("current_draft, seen_questions")
                                .eq("id", session_id)
                                .execute()
                        )
                        seen_texts: set = set()
                        if cur_res.data:
                            row = cur_res.data[0]
                            if row.get("current_draft"):
                                seen_texts.add(row["current_draft"].get("question", ""))
                            for sq in (row.get("seen_questions") or []):
                                seen_texts.add(sq)
                        candidates = [q for q in bank if q.get("question", "") not in seen_texts] or bank
                    except Exception:
                        candidates = bank
                    draft = random.choice(candidates)
                    await asyncio.to_thread(
                        lambda: supabase.table("quiz_sessions")
                            .update({"prefetched_draft": draft})
                            .eq("id", session_id)
                            .execute()
                    )
                    print(f"[Prefetch] Bank hit for {topic} ({len(bank)} cached) — no LLM call")
                    return
            except Exception:
                pass  # column not yet migrated; fall through to generator

        # Bank empty or adaptive: generate via AI.
        # Fetch seen_questions from the session so the generator knows what to avoid.
        prefetch_seen: list = []
        try:
            _seen_res = await asyncio.to_thread(
                lambda: supabase.table("quiz_sessions")
                    .select("seen_questions")
                    .eq("id", session_id)
                    .execute()
            )
            if _seen_res.data:
                prefetch_seen = list(_seen_res.data[0].get("seen_questions") or [])
        except Exception:
            pass

        state = AgentState(
            student_id=student_id,
            topic=topic,
            subject=subject,
            language=language,
            form_level=form_level,
            is_adaptive=use_adaptive,
            question_type=question_type,
            context="",
            dskp_criteria="",
            student_history="",
            draft=None,
            student_answer=None,
            is_correct=False,
            partial_credit=None,
            mastery_score=0.0,
            feedback="",
            teacher_action_plan="",
            mnemonic_lyrics=None,
            media_url=None,
            video_broll=None,
            h5p_content=None,
            diagram_svg=None,
            worked_example=None,
            topic_complete=False,
            next_topic=topic,
            error_category=None,
            root_cause=None,
            intervention_plan=None,
            essay_detail=None,
            answered_count=0,
            target_kbat=None,
            seen_questions=prefetch_seen,
        )

        state.update(await asyncio.to_thread(retriever_node, state))
        if not use_adaptive:
            state["student_history"] = ""
        if not state.get("draft"):
            state.update(await asyncio.to_thread(generator_node, state))

        if state.get("draft"):
            draft = state["draft"]
            if question_type == 'listening':
                passage = draft.get('passage', '')
                if passage and not draft.get('audio_url'):
                    print(f"[Prefetch] Generating listening TTS for session {session_id}...")
                    audio_url = await asyncio.to_thread(
                        _generate_tts_audio, passage, f"listening_{topic}", language, 0.9
                    )
                    draft = {**draft, "audio_url": audio_url}

            # Save non-adaptive question to bank so future students skip LLM
            # — but NEVER cache an LLM fallback/error draft (would poison the topic).
            if (not use_adaptive and not _is_fallback_draft(draft)
                    and await asyncio.to_thread(_quality_gate, draft, subject, topic, form_level, language)):
                try:
                    _brow = await _get_anchor_row(topic, language, form_level)
                    existing = (_brow.get("question_bank") or []) if _brow else []
                    new_q_text = (draft.get("question") or "")
                    existing_texts = {q.get("question", "") for q in existing}
                    if new_q_text not in existing_texts:
                        updated = (existing + [draft])[-10:]  # cap at 10, no duplicates
                    else:
                        updated = existing
                    await asyncio.to_thread(
                        lambda: supabase.table("topic_anchors")
                            .update({"question_bank": updated})
                            .eq("topic", topic)
                            .eq("language", language)
                            .eq("form_level", form_level)
                            .execute()
                    )
                    _anchor_invalidate(topic, language, form_level)  # bank changed
                    print(f"[Prefetch] Saved to bank for {topic} (now {len(updated)} cached)")
                except Exception as e:
                    print(f"[Prefetch] Bank save skipped (run schema/question_bank.sql first): {e}")

            await asyncio.to_thread(
                lambda: supabase.table("quiz_sessions")
                    .update({"prefetched_draft": draft})
                    .eq("id", session_id)
                    .execute()
            )
            print(f"[Prefetch] Saved for session {session_id}")
        else:
            print(f"[Prefetch] Generator returned empty draft for session {session_id}")
    except Exception as e:
        print(f"[Prefetch] Failed for session {session_id}: {e}")
        log_error(e, context=f"prefetch session={session_id}")


async def _prewarm_topic_anchor(topic: str, subject: str, language: str, form_level: int = 4):
    """Background task: generate+cache the anchor for a topic if not already cached.
    Called when serving Q1/Q2 so that Q3's anchor is ready before the student needs it."""
    print(f"[Prewarm] Checking anchor for {topic} ({language})...")
    try:
        already_cached = await _check_anchor_cache(topic, language, form_level)
        if already_cached:
            print(f"[Prewarm] Already cached: {topic}")
            return
        print(f"[Prewarm] Generating anchor for {topic}...")
        state = AgentState(
            student_id="00000000-0000-0000-0000-000000000001",
            topic=topic,
            subject=subject,
            language=language,
            form_level=form_level,
            is_adaptive=False,
            question_type="mcq",
            context="",
            dskp_criteria="",
            student_history="",
            draft=None,
            student_answer=None,
            is_correct=False,
            partial_credit=None,
            mastery_score=0.0,
            feedback="",
            teacher_action_plan="",
            mnemonic_lyrics=None,
            media_url=None,
            video_broll=None,
            h5p_content=None,
            diagram_svg=None,
            worked_example=None,
            topic_complete=False,
            next_topic=topic,
            error_category=None,
            root_cause=None,
            intervention_plan=None,
            essay_detail=None,
            answered_count=0,
            target_kbat=None,
            seen_questions=None,
        )
        state.update(await asyncio.to_thread(retriever_node, state))
        await asyncio.to_thread(studio_node, state)
        print(f"[Prewarm] Anchor generated for {topic}")
    except Exception as e:
        print(f"[Prewarm] Failed for {topic}: {e}")
        log_error(e, context=f"prewarm topic={topic}")


async def _pregen_to_bank(topic: str, subject: str, language: str, student_id: str, question_type: str = "mcq", form_level: int = 4):
    """Generate one generic question via LLM and append it to topic_anchors.question_bank.
    Called when Q1 is first displayed so Q3 is ready before the student needs it.
    Self-throttles: skips if the bank already has 5+ questions."""
    try:
        _prow = await _get_anchor_row(topic, language, form_level)
        existing = (_prow.get("question_bank") or []) if _prow else []
        if len(existing) >= 5:
            print(f"[Pregen] Bank has {len(existing)} questions for {topic} — skipping")
            return

        print(f"[Pregen] Generating bank question for {topic} ({language})...")
        state = AgentState(
            student_id=student_id,
            topic=topic,
            subject=subject,
            language=language,
            form_level=form_level,
            is_adaptive=False,
            question_type=question_type,
            context="",
            dskp_criteria="",
            student_history="",
            draft=None,
            student_answer=None,
            is_correct=False,
            partial_credit=None,
            mastery_score=0.0,
            feedback="",
            teacher_action_plan="",
            mnemonic_lyrics=None,
            media_url=None,
            video_broll=None,
            h5p_content=None,
            diagram_svg=None,
            topic_complete=False,
            next_topic=topic,
            error_category=None,
            root_cause=None,
            intervention_plan=None,
            essay_detail=None,
            answered_count=0,
            target_kbat=None,
            seen_questions=None,
        )
        state.update(await asyncio.to_thread(retriever_node, state))
        state.update(await asyncio.to_thread(generator_node, state))

        if (state.get("draft") and not _is_fallback_draft(state["draft"])
                and await asyncio.to_thread(_quality_gate, state["draft"], subject, topic, form_level, language)):
            updated = (existing + [state["draft"]])[-10:]
            await asyncio.to_thread(
                lambda: supabase.table("topic_anchors")
                    .update({"question_bank": updated})
                    .eq("topic", topic)
                    .eq("language", language)
                    .eq("form_level", form_level)
                    .execute()
            )
            _anchor_invalidate(topic, language, form_level)  # bank changed
            print(f"[Pregen] Saved to bank for {topic} (now {len(updated)} cached)")
        elif state.get("draft"):
            print(f"[Pregen] Skipped caching fallback/rejected draft for {topic}")
        else:
            print(f"[Pregen] Generator returned empty draft for {topic}")
    except Exception as e:
        print(f"[Pregen] Failed for {topic}: {e}")


# ── Coin & Perk Economy ───────────────────────────────────────────────────────

PERK_CATALOG: Dict[str, Dict] = {
    "skip_question":  {"cost": 10, "name": "Question Skip",    "max_qty": 10},
    "game_time_1min": {"cost": 15, "name": "+1 Min Game Time", "max_qty": 5},
    "game_time_3min": {"cost": 35, "name": "+3 Min Game Time", "max_qty": 3},
    "game_time_5min": {"cost": 55, "name": "+5 Min Game Time", "max_qty": 2},
}
COINS_CORRECT_ANSWER   = 3
COINS_GAME_WIN         = 8
COINS_MASTERY_COMPLETE = 15
COINS_DAILY_STREAK     = 5


async def _award_coins(student_id: str, amount: int, reason: str, meta: dict = {}) -> None:
    try:
        await asyncio.to_thread(
            lambda: supabase.table("coin_transactions").insert({
                "student_id": student_id, "amount": amount, "reason": reason, "meta": meta,
            }).execute()
        )
    except Exception as e:
        print(f"[Coins] award failed ({reason} {amount:+d}): {e}")


async def _get_balance(student_id: str) -> int:
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("student_coin_balance")
                .select("balance").eq("student_id", student_id).execute()
        )
        return int(res.data[0]["balance"] or 0) if res.data else 0
    except Exception:
        return 0


async def _daily_streak_award(student_id: str) -> None:
    """Award daily streak coins once per calendar day, best-effort."""
    try:
        today_start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).isoformat()
        res = await asyncio.to_thread(
            lambda: supabase.table("coin_transactions")
                .select("id").eq("student_id", student_id)
                .eq("reason", "daily_streak").gte("created_at", today_start).execute()
        )
        if not res.data:
            await _award_coins(student_id, COINS_DAILY_STREAK, "daily_streak", {})
    except Exception as e:
        print(f"[Coins] daily streak failed: {e}")


@app.post("/start_session")
async def start_session(req: StartSessionRequest, background_tasks: BackgroundTasks, request: Request):
    # THE FAILSAFE: Intercept "undefined" and force the valid UUID
    safe_student_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    trace_id = getattr(request.state, "trace_id", str(_uuid.uuid4()))

    print(f"\n[API Hit] Start Session: {req.topic} | Adaptive Mode: {req.is_adaptive}")

    effective_subject = req.subject or req.curriculum  # resolve legacy callers
    effective_language = _effective_language(effective_subject, req.language)

    if (req.topic or "").strip() == "Core Material" and os.getenv("SHOW_PLACEHOLDER_SUBJECTS") != "1":
        raise HTTPException(status_code=422, detail=f"{effective_subject} has no lessons yet.")

    # Language composition topics (BM karangan / 华文 作文 / English writing) MUST be
    # generated + marked as essays, regardless of the per-subject default type. Force
    # 'essay' so the whole session (generation, session row, evaluation) stays consistent.
    if _language_composition_spec(effective_subject, req.topic, req.question_type):
        req.question_type = "essay"

    # Check for a question pre-generated in the background, and detect whether an
    # active session exists (active session = Q2+; no session = Q1).
    # Must run BEFORE AgentState construction so answered_count/target_kbat are defined.
    # Wrapped defensively: if the prefetched_draft column migration hasn't been run yet,
    # the query raises APIError 42703; fall through to normal pipeline in that case.
    # Run in parallel with accommodation context — both are independent DB reads.
    lesson_data = None

    async def _run_prefetch():
        try:
            _cutoff = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat()
            return await asyncio.to_thread(
                lambda: supabase.table("quiz_sessions")
                    .select("id, prefetched_draft, answered_count")
                    .eq("student_id", safe_student_id)
                    .eq("topic", req.topic)
                    .eq("subject", effective_subject)
                    .eq("language", effective_language)
                    .eq("question_type", req.question_type)
                    # is_adaptive intentionally NOT filtered: anchor sessions (is_adaptive=False)
                    # hold prefetches for the next adaptive request — filtering would miss them.
                    .eq("status", "active")
                    .gte("updated_at", _cutoff)
                    .order("updated_at", desc=True)
                    .limit(1)
                    .execute()
            )
        except Exception as _pf_err:
            print(f"[Prefetch] lookup skipped (run migration to enable): {_pf_err}")
            return None

    # Load the student's condition-derived accommodation flags + pace profile so the
    # session can adapt (difficulty ramp here; the rest surfaced to the client below).
    prefetch_res, _acc_ctx = await asyncio.gather(
        _run_prefetch(),
        asyncio.to_thread(_load_accommodation_context, safe_student_id),
    )
    accommodations = _acc_ctx["accommodations"]
    pace_profile = _acc_ctx["pace_profile"]

    # KBAT sequencing: derive difficulty level from how many questions already answered.
    # Q1 (answered_count=0) stays as anchor/Memahami; Q2+ escalate through the KBAT arc.
    # difficulty_ramp (gentle/normal/fast) modulates how fast the level climbs.
    answered_count = 0
    if prefetch_res and prefetch_res.data:
        answered_count = prefetch_res.data[0].get("answered_count") or 0
    _ramp = pace_profile.get("difficulty_ramp", "normal")
    target_kbat = KBAT_SEQUENCE[_kbat_index(answered_count, _ramp)]
    # Q2+: bypass studio_node (anchor) so generator_node produces a fresh question
    # at the target KBAT level instead of re-serving the same anchor.
    effective_adaptive = req.is_adaptive or (answered_count >= 1)
    print(f"[KBAT] answered_count={answered_count} ramp={_ramp} → target={target_kbat} effective_adaptive={effective_adaptive}")

    state = AgentState(
        student_id=safe_student_id,
        topic=req.topic,
        subject=effective_subject,
        language=effective_language,
        form_level=req.form_level,
        is_adaptive=effective_adaptive,
        question_type=req.question_type,
        context="",
        dskp_criteria="",
        student_history="",
        draft=None,
        student_answer=None,
        is_correct=False,
        partial_credit=None,
        mastery_score=0.0,
        feedback="",
        teacher_action_plan="",
        mnemonic_lyrics=None,
        media_url=None,
        video_broll=None,
        h5p_content=None,
        diagram_svg=None,
        worked_example=None,
        topic_complete=False,
        next_topic=req.topic,
        error_category=None,
        root_cause=None,
        intervention_plan=None,
        essay_detail=None,
        answered_count=answered_count,
        target_kbat=target_kbat,
    )
    state["simplified_language"] = bool(accommodations.get("simplified_language"))
    state["worked_example_first"] = bool(accommodations.get("worked_example_first"))

    existing_session_id: Optional[str] = None  # set in Q2+ path to reuse active session
    if prefetch_res and prefetch_res.data and effective_adaptive:
        # Q2+ path: active session found and we're in adaptive mode.
        active_row = prefetch_res.data[0]
        existing_session_id = active_row["id"]  # preserve so we skip _create_quiz_session
        if active_row.get("prefetched_draft") and not _is_fallback_draft(active_row["prefetched_draft"]):
            # Happy path: background prefetch landed in time — consume and serve.
            state["draft"] = active_row["prefetched_draft"]
            await asyncio.to_thread(
                lambda: supabase.table("quiz_sessions").update({"prefetched_draft": None}).eq("id", active_row["id"]).execute()
            )
            print(f"[Prefetch] Served cached question for {req.topic} — skipped LLM call")
        else:
            # Race miss: prefetch hasn't landed yet — try question_bank directly.
            print(f"[Prefetch] Race miss for {req.topic} — trying bank directly...")
            try:
                _rmrow = await _get_anchor_row(req.topic, effective_language, req.form_level)
                if _rmrow:
                    _full_bank = _rmrow.get("question_bank") or []
                    _qt = req.question_type or "mcq"
                    _typed_bank = [
                        q for q in _full_bank
                        if (q.get("question_type") or "mcq") == _qt
                        and not _is_fallback_draft(q)
                    ]
                    if _typed_bank:
                        state["draft"] = random.choice(_typed_bank)
                        print(f"[Bank] Race recovery: served {_qt} from bank ({len(_typed_bank)} cached)")
            except Exception as _bank_err:
                print(f"[Bank] Race recovery bank read failed: {_bank_err}")
            if not state.get("draft"):
                lesson_data, retriever_result = await asyncio.gather(
                    asyncio.to_thread(get_cached_lesson, req.topic, effective_subject, req.form_level, effective_language),
                    _timed_node(trace_id, retriever_node, state),
                )
                state.update(retriever_result)
                state.update(await _timed_node(trace_id, generator_node, state))
            else:
                lesson_data = await asyncio.to_thread(
                    get_cached_lesson, req.topic, effective_subject, req.form_level, effective_language
                )
    else:
        # No active session = Q1: run full pipeline (retriever + anchor/generator).
        # For non-MCQ types, check the bank first — seeded short_answer/essay questions
        # are stored there. This avoids a full LLM call when a cached question exists.
        # Language compositions are never served from the bank: older cached essays there were generated before the
        # real-paper task format and rubric, and the question type alone would otherwise bypass the composition spec.
        if (req.question_type not in (None, "mcq") and not effective_adaptive
                and not _language_composition_spec(effective_subject, req.topic, req.question_type)):
            try:
                _q1row = await _get_anchor_row(req.topic, effective_language, req.form_level)
                if _q1row:
                    _q1_full = _q1row.get("question_bank") or []
                    _q1_typed = [q for q in _q1_full if (q.get("question_type") or "mcq") == req.question_type and not _is_fallback_draft(q)]
                    if _q1_typed:
                        state["draft"] = random.choice(_easiest_q1_candidates(_q1_typed))
                        lesson_data = await asyncio.to_thread(
                            get_cached_lesson, req.topic, effective_subject, req.form_level, effective_language
                        )
                        print(f"[Bank] Q1 {req.question_type} served from bank for {req.topic}")
            except Exception:
                pass

        if not state.get("draft"):
            if req.question_type == 'mcq' and not effective_adaptive:
                # Anchor-mode MCQ (Q1 only): check anchor cache + lesson cache in parallel.
                skip_retriever, lesson_data = await asyncio.gather(
                    _check_anchor_cache(req.topic, effective_language, req.form_level),
                    asyncio.to_thread(
                        get_cached_lesson, req.topic, effective_subject, req.form_level, effective_language
                    ),
                )
                if not skip_retriever:
                    state.update(await _timed_node(trace_id, retriever_node, state))
            else:
                # Non-anchor paths: lesson cache fetch + retriever are independent — run in parallel.
                lesson_data, retriever_result = await asyncio.gather(
                    asyncio.to_thread(
                        get_cached_lesson, req.topic, effective_subject, req.form_level, effective_language
                    ),
                    _timed_node(trace_id, retriever_node, state),
                )
                state.update(retriever_result)

            # Only run studio_node (anchor + H5P) on Q1; Q2+ skip to generator_node.
            if req.question_type == 'mcq' and not effective_adaptive:
                state.update(await _timed_node(trace_id, studio_node, state))
            if not state.get('draft'):
                state.update(await _timed_node(trace_id, generator_node, state))

    # lesson_data is set in all branches above except the prefetch-hit path.
    if lesson_data is None:
        lesson_data = await asyncio.to_thread(
            get_cached_lesson, req.topic, effective_subject, req.form_level, effective_language
        )
    lesson_id = lesson_data.get("id") if lesson_data else None
    if not lesson_data:
        background_tasks.add_task(
            get_or_create_lesson, req.topic, effective_subject, req.form_level, effective_language
        )

    await _ensure_usable_draft(
        state, req.topic, effective_language, req.form_level, req.question_type or "mcq",
        lambda: _timed_node(trace_id, generator_node, state))
    draft = state.get("draft") or {}
    # Normalise kbat_level: the LLM sometimes returns English Bloom's names ("Application")
    # instead of the Malaysian KBAT names we use ("Mengaplikasi"). Force it to target_kbat.
    if draft and draft.get('kbat_level') not in KBAT_SEQUENCE:
        draft['kbat_level'] = target_kbat

    # Cached questions are already shuffled (scripts/shuffle_cached_options.py, and gate() for new ones);
    # a freshly generated draft that skipped the cache still has the generator's "correct answer first" order.
    if draft:
        from agents.question_validator import shuffle_options
        shuffle_options(draft)

    # Lazy backfill: cached MCQs without a v2 object lesson get one generated in the
    # background (generation + review can take several LLM calls — never block the
    # student on it). This response goes out without a hook; the next serve has one.
    # object_lesson_v marks questions already reviewed (some legitimately stay blank,
    # e.g. when any hook would leak the answer).
    if (draft.get("question")
            and not draft.get("object_lesson")
            and not draft.get("object_lesson_v")
            and draft.get("question_type", "mcq") == "mcq"
            and "API Rate Limit Hit" not in draft.get("question", "")
            and auto_object_lessons(req.subject or "")):
        _q = dict(draft)
        _topic_s, _subj_s, _lang_s, _fl_s = req.topic, req.subject or "", effective_language, req.form_level

        def _backfill_ol():
            try:
                _ol = _generate_object_lesson(
                    _topic_s, _subj_s, _lang_s, _q.get("question", ""), _q.get("stimulus", ""),
                    _q.get("options"), str(_q.get("correct_answer") or ""), _fl_s,
                )
                _key = (_q.get("question") or "").strip()[:200]
                # v1 = provisional: scripts/regen_object_lessons.py still redoes it (it targets v != 2).
                _stamp = lambda e: {**e, "object_lesson": _ol, "object_lesson_v": 1}
                _same = lambda e: isinstance(e, dict) and (e.get("question") or "").strip()[:200] == _key
                _r = supabase.table("topic_anchors") \
                    .select("id,anchor_question,question_bank") \
                    .eq("topic", _topic_s).eq("language", _lang_s).eq("form_level", _fl_s) \
                    .execute()
                for _row in _r.data or []:
                    _updates: dict = {}
                    aq = _row.get("anchor_question") or {}
                    if _same(aq):
                        _updates["anchor_question"] = _stamp(aq)
                    bank = _row.get("question_bank") or []
                    new_bank = [_stamp(e) if _same(e) else e for e in bank]
                    if new_bank != bank:
                        _updates["question_bank"] = new_bank
                    if _updates:
                        supabase.table("topic_anchors").update(_updates).eq("id", _row["id"]).execute()
                        print(f"[lazy backfill] object_lesson persisted for {_topic_s}")
            except Exception as _pe:
                print(f"[lazy backfill] object_lesson failed: {_pe}")

        import threading as _th
        _th.Thread(target=_backfill_ol, daemon=True).start()

    # Parallel: session_create/update + anchor media + mastery (all independent after draft known).
    # session_create is the DB insert that gates the prefetch background tasks;
    # media + mastery are pure reads — none of the three depend on each other.
    diagram_svg = state.get("diagram_svg")
    row_interactive = None
    needs_media = (
        not diagram_svg
        or not state.get("h5p_content")
        or not state.get("mnemonic_lyrics")
        or not state.get("video_broll")
    )

    _esi = existing_session_id  # capture for closure
    _s_id_cap, _s_li_cap, _s_draft_cap = safe_student_id, lesson_id, draft

    async def _do_session():
        if _esi:
            try:
                await asyncio.to_thread(
                    lambda: supabase.table("quiz_sessions")
                        .update({"current_draft": _s_draft_cap})
                        .eq("id", _esi)
                        .execute()
                )
            except Exception as e:
                print(f"-> Session current_draft update error (non-fatal): {e}")
            return _esi
        try:
            return await asyncio.to_thread(
                lambda: _create_quiz_session(
                    student_id=_s_id_cap,
                    topic=req.topic,
                    subject=effective_subject,
                    language=effective_language,
                    question_type=req.question_type,
                    is_adaptive=effective_adaptive,
                    lesson_id=_s_li_cap,
                    draft=_s_draft_cap,
                )
            )
        except Exception as e:
            print(f"-> Session create error (non-fatal): {e}")
            return None

    async def _fetch_anchor_media():
        if not (needs_media and draft):
            return None
        try:
            return await _get_anchor_row(req.topic, effective_language, req.form_level)
        except Exception as _me:
            print(f"[Media] Anchor media fetch failed: {_me}")
            return None

    async def _fetch_mastery():
        try:
            _m_res = await asyncio.to_thread(
                lambda: supabase.table("dskp_mastery")
                    .select("mastery_level")
                    .eq("student_id", safe_student_id)
                    .eq("topic", req.topic)
                    .execute()
            )
            return _m_res.data[0]["mastery_level"] if _m_res.data else None
        except Exception as _e:
            print(f"[start_session] mastery lookup skipped: {_e}")
            return None

    session_id, _anchor_media_row, current_mastery = await asyncio.gather(
        _do_session(),
        _fetch_anchor_media(),
        _fetch_mastery(),
    )

    # Ensure BM and English versions of lesson notes + anchors exist for this topic.
    _cross_populate_content(background_tasks, req.topic, effective_subject, req.form_level, effective_language)

    # Listening TTS: draft is returned immediately; audio is generated in the background.
    if req.question_type == 'listening' and session_id:
        _ldraft = draft
        passage = _ldraft.get("passage", "")
        if passage and not _ldraft.get("audio_url"):
            background_tasks.add_task(
                _generate_listening_audio,
                session_id=session_id,
                passage=passage,
                topic=req.topic,
                language=effective_language,
            )

    # When Q1 is displayed, kick off prefetch Q2 + pregen Q3 in background.
    if session_id and draft:
        background_tasks.add_task(
            _prefetch_next_question,
            session_id=session_id,
            student_id=safe_student_id,
            topic=req.topic,
            subject=effective_subject,
            language=effective_language,
            question_type=req.question_type,
            is_adaptive=effective_adaptive,
            total_answers=answered_count,
            form_level=req.form_level,
        )
        if not (prefetch_res and prefetch_res.data):
            background_tasks.add_task(
                _pregen_to_bank,
                topic=req.topic,
                subject=effective_subject,
                language=effective_language,
                student_id=safe_student_id,
                question_type=req.question_type,
                form_level=req.form_level,
            )

    if _anchor_media_row:
        _row = _anchor_media_row
        if not diagram_svg:
            diagram_svg = _row.get("diagram_svg")
        if not state.get("video_broll"):
            state["video_broll"] = _row.get("video_broll")
        if not state.get("mnemonic_lyrics"):
            state["mnemonic_lyrics"] = _row.get("mnemonic_lyrics")
        if not state.get("media_url"):
            state["media_url"] = _row.get("audio_url")
        if not state.get("worked_example"):
            state["worked_example"] = _row.get("worked_example")
        # H5P blob has anchor_question baked in — only return it when the
        # served draft IS the anchor question (first 60 chars match).
        if not state.get("h5p_content") and not effective_adaptive:
            _anch = (_row.get("anchor_question") or {})
            if _anch.get("question", "")[:60] == draft.get("question", "")[:60]:
                state["h5p_content"] = _row.get("h5p_content")
                row_interactive = _row.get("interactive_content")

    # Lean interactive blob: prefer the stored lean format, else convert legacy h5p_content.
    interactive = row_interactive or _h5p_to_lean(state.get("h5p_content"))

    # Each question carries its own object_lesson (generated against that exact MCQ).
    # Never substitute the topic anchor's lesson onto a bank/adaptive question — that
    # made the hook describe a different question from the one shown after it.

    # Award daily streak coins on the first session of each day (non-blocking).
    background_tasks.add_task(_daily_streak_award, safe_student_id)

    return {
        "topic": req.topic,
        "subject": req.subject,
        "question_type": req.question_type,
        "media_url": state.get("media_url"),
        "video_broll": state.get("video_broll"),
        "mnemonic_lyrics": state.get("mnemonic_lyrics"),
        "h5p_content": state.get("h5p_content"),
        "interactive": interactive,
        "diagram_svg": diagram_svg,
        "worked_example": state.get("worked_example"),
        "question_data": _strip_answer_fields(draft),
        "object_lesson": (draft or {}).get("object_lesson") or "",
        "kbat_level": draft.get("kbat_level") or target_kbat,
        "answered_count": answered_count,
        "mastery_score": current_mastery,
        "session_id": session_id,
        "lesson_id": lesson_id,
        "lesson": _flatten_lesson(lesson_data) if lesson_data else None,
        # Special-needs support: the student's condition-derived flags + pace profile so
        # the client can honour reduce_motion / no_timed_games / time_limits / breaks etc.
        "accommodations": accommodations,
        "pace_profile": pace_profile,
    }

@app.get("/session_challenge/{session_id}")
async def get_session_challenge(session_id: str):
    """Return the correct answer for an active session's current MCQ so the client
    can build an on-demand 'gamify this' challenge (Answer Flappy). The normal
    /start_session payload strips `correct_answer`; this endpoint intentionally
    exposes it, but the game gates are unlabelled as correct/incorrect, so winning
    still requires knowing the answer. Returns null for non-MCQ or if unavailable."""
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("quiz_sessions")
                .select("current_draft,question_type")
                .eq("id", session_id)
                .execute()
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    if not res.data:
        raise HTTPException(status_code=404, detail="session not found")
    row = res.data[0]
    draft = row.get("current_draft") or {}
    qtype = row.get("question_type") or draft.get("question_type") or "mcq"
    if qtype != "mcq":
        return {"correct_answer": None}
    return {"correct_answer": draft.get("correct_answer")}

# Who may submit answers for a student. "warn" (default) lets requests without a token through
# but logs them, so older app builds keep working; set SUBMIT_ANSWER_AUTH=enforce once the logs
# show every client sends one. A token that IS sent is always checked.
SUBMIT_ANSWER_AUTH = os.getenv("SUBMIT_ANSWER_AUTH", "warn").strip().lower()
STUDENT_API_AUTH = os.getenv("STUDENT_API_AUTH", SUBMIT_ANSWER_AUTH).strip().lower()
_FAILSAFE_STUDENT_ID = "00000000-0000-0000-0000-000000000001"


async def _answer_caller(request: Request, student_id: str) -> tuple[Optional[str], bool]:
    """(caller uid or None, caller is the student's teacher or an admin). Raises 401/403."""
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        if SUBMIT_ANSWER_AUTH == "enforce":
            raise HTTPException(status_code=401, detail="Please sign in again to save your answers.")
        print(f"[auth] submit_answer without a token (student {student_id}); allowed while SUBMIT_ANSWER_AUTH=warn")
        return None, False
    uid = await _token_uid(auth.split(" ", 1)[1].strip())
    if not uid:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    if uid == student_id:
        return uid, False
    if await _is_admin(uid) or await _teacher_owns_student(uid, student_id):
        return uid, True
    raise HTTPException(status_code=403, detail="You can only submit answers for your own account.")


@app.post("/submit_answer")
async def submit_answer(req: SubmitAnswerRequest, background_tasks: BackgroundTasks, request: Request):
    # THE FAILSAFE: Intercept "undefined" and force the valid UUID
    safe_student_id = _FAILSAFE_STUDENT_ID if req.student_id == "undefined" else req.student_id
    trace_id = getattr(request.state, "trace_id", str(_uuid.uuid4()))

    print(f"\n[API Hit] Grading Answer for {req.topic}")

    # Accounts created offline on a device only exist there until the student finishes sign-up.
    if safe_student_id.startswith("offline-"):
        raise HTTPException(status_code=400, detail="Finish creating your account to save these answers.")
    # A signed-in caller whose app lost the student id is the student.
    if safe_student_id == _FAILSAFE_STUDENT_ID and (request.headers.get("authorization") or "").lower().startswith("bearer "):
        _uid = await _token_uid(request.headers["authorization"].split(" ", 1)[1].strip())
        if _uid:
            safe_student_id = _uid
    caller_uid, caller_is_staff = await _answer_caller(request, safe_student_id)

    # Offline replay: the app retries a queued answer if the response was lost, so the same
    # attempt can arrive twice. Already recorded -> report it as synced without re-marking.
    if req.client_attempt_id:
        try:
            dup = await asyncio.to_thread(
                lambda: supabase.table("event_logs").select("is_correct,feedback_text")
                    .eq("client_attempt_id", req.client_attempt_id).limit(1).execute()
            )
            if dup.data:
                return {"duplicate": True, "is_correct": dup.data[0].get("is_correct"),
                        "feedback": dup.data[0].get("feedback_text"), "session_id": req.session_id,
                        "topic_complete": False, "next_topic": req.topic, "trigger_penalty_game": False}
        except Exception as e:
            print(f"-> Offline duplicate check skipped: {e}")

    effective_subject = req.subject or req.curriculum  # resolve legacy callers
    effective_language = _effective_language(effective_subject, req.language)

    # Keep composition topics on the essay path even if the request/session type drifted.
    if _language_composition_spec(effective_subject, req.topic, req.question_type):
        req.question_type = "essay"

    # Load ALL session fields in one query.
    # The session is authoritative for: draft (C4), student_id, question_type,
    # and gamification counters. Fall back to request values when session is absent.
    authoritative_draft = req.draft
    authoritative_student_id = safe_student_id
    authoritative_question_type = req.question_type
    authoritative_is_adaptive = req.is_adaptive
    sess_row = None

    if req.session_id:
        try:
            sess_res = await asyncio.to_thread(
                lambda: supabase.table("quiz_sessions")
                    .select("current_draft,student_id,question_type,is_adaptive,answered_count,wrong_count,streak,score,last_penalty_count,seen_questions")
                    .eq("id", req.session_id)
                    .execute()
            )
            if sess_res.data:
                sess_row = sess_res.data[0]
                if sess_row.get("current_draft"):
                    authoritative_draft = sess_row["current_draft"]
                if sess_row.get("student_id"):
                    authoritative_student_id = sess_row["student_id"]
                if sess_row.get("question_type"):
                    authoritative_question_type = sess_row["question_type"]
                if sess_row.get("is_adaptive") is not None:
                    authoritative_is_adaptive = sess_row["is_adaptive"]
        except Exception as e:
            print(f"-> Session lookup error (falling back to request values): {e}")

    # The session row decides whose answer this is; a signed-in caller must be that student.
    if caller_uid and not caller_is_staff and authoritative_student_id != caller_uid:
        raise HTTPException(status_code=403, detail="This quiz session belongs to another account.")

    # Composition topics are always marked as essays, even if an older session row
    # (created before this change) still records short_answer.
    if _language_composition_spec(effective_subject, req.topic, authoritative_question_type):
        authoritative_question_type = "essay"

    state = AgentState(
        student_id=authoritative_student_id,
        topic=req.topic,
        subject=effective_subject,
        language=effective_language,
        form_level=4,
        is_adaptive=True,
        question_type=authoritative_question_type,
        context="",
        dskp_criteria="",
        student_history="",
        draft=authoritative_draft,
        student_answer=req.student_answer,
        is_correct=False,
        partial_credit=None,
        mastery_score=0.0,
        feedback="",
        teacher_action_plan="",
        mnemonic_lyrics=None,
        media_url=None,
        video_broll=None,
        h5p_content=None,
        diagram_svg=None,
        worked_example=None,
        topic_complete=False,
        next_topic=req.topic,
        error_category=None,
        root_cause=None,
        intervention_plan=None,
        essay_detail=None,
        answered_count=0,
        target_kbat=None,
        seen_questions=None,
        session_id=req.session_id,
    )
    # step_sort: the ordered chunk ids the student dragged into place. Extra
    # key (not in the AgentState TypedDict) read by grade_step_sort; harmless
    # for other question types.
    if req.sequence is not None:
        state["sequence"] = req.sequence
    if req.client_attempt_id:  # read by mastery_updater_node when it writes event_logs
        state["offline"] = {"client_attempt_id": req.client_attempt_id, "answered_at": req.answered_at,
                            "model_version": req.model_version, "provisional": req.provisional}

    state.update(await _timed_node(trace_id, evaluator_node, state))
    # A genuine marking failure (unparseable LLM JSON after retry) must not be
    # recorded as a wrong answer or cost the student mastery. Skip the mastery
    # update + session persistence and ask them to resubmit the same question.
    if state.get("eval_failed"):
        return {
            "is_correct": None,
            "eval_failed": True,
            "feedback": state.get("feedback") or "Could not evaluate. Please try again.",
            "essay_detail": None,
            "marks_awarded": None,
            "max_marks": (state.get("draft") or {}).get("max_marks"),
            "session_id": req.session_id,
            "topic_complete": False,
            "next_topic": req.topic,
            "trigger_penalty_game": False,
        }
    state.update(await _timed_node(trace_id, mastery_updater_node, state))
    if state.get("event_id"):  # instant MCQ answer: add the LLM teacher diagnosis after responding
        background_tasks.add_task(enrich_mcq_event, state["event_id"], state.get("draft") or {},
                                  str(state.get("student_answer") or "").strip(), effective_language)

    # Gamification state — computed from session row loaded above
    new_streak = 0
    new_wrong = 0
    new_score = 0
    trigger_penalty_game = False
    points_awarded = 0

    if not req.session_id:
        print("[Gamification] SKIPPED — no session_id in request")
    elif sess_row is None:
        print("[Gamification] SKIPPED — session row not loaded")

    if req.session_id and sess_row is not None:
        try:
            prev_count = sess_row.get("answered_count") or 0
            prev_wrong = sess_row.get("wrong_count") or 0
            prev_streak = sess_row.get("streak") or 0
            prev_score = sess_row.get("score") or 0

            is_correct = state.get("is_correct", False)
            new_streak = (prev_streak + 1) if is_correct else 0
            new_wrong = prev_wrong if is_correct else (prev_wrong + 1)
            points_awarded = (100 + new_streak * 10) if is_correct else 0
            new_score = prev_score + points_awarded

            # Penalty game fires on a wrong answer, BUT with a one-question cooldown:
            # after a game triggers, the student must answer at least one more question
            # before another game can fire (no back-to-back games). last_penalty_count
            # stores the 1-based question number of the last trigger.
            this_qn = prev_count + 1
            last_penalty = sess_row.get("last_penalty_count")
            if last_penalty is None:
                last_penalty = -100
            cooldown_ok = (this_qn - last_penalty) >= 2
            trigger_penalty_game = (not is_correct) and cooldown_ok
            new_last_penalty = this_qn if trigger_penalty_game else last_penalty
            print(f"[Gamification] correct={is_correct} qn={this_qn} last_penalty={last_penalty} cooldown_ok={cooldown_ok} trigger_game={trigger_penalty_game}")

            session_id = req.session_id

            # Append the just-answered question text to the seen_questions list so
            # subsequent prefetches and the generator can exclude it.
            answered_q_text = ((authoritative_draft or {}).get("question") or "")[:300]
            prev_seen = list(sess_row.get("seen_questions") or [])
            if answered_q_text and answered_q_text not in prev_seen:
                prev_seen.append(answered_q_text)
            new_seen = prev_seen[-20:]  # keep last 20 within a session

            session_payload = {
                "answered_count": prev_count + 1,
                "mastery_score": state.get("mastery_score", 0.0),
                "current_draft": None,
                "status": "complete" if state.get("topic_complete") else "active",
                "wrong_count": new_wrong,
                "streak": new_streak,
                "score": new_score,
                "last_penalty_count": new_last_penalty,
                "seen_questions": new_seen,
            }
            await asyncio.to_thread(
                lambda: supabase.table("quiz_sessions").update(session_payload).eq("id", session_id).execute()
            )
        except Exception as e:
            print(f"-> Session update error (non-fatal): {e}")

    # Count how many questions this student has answered for this topic.
    # Used to delay adaptive personalisation until question 4 (after 3 answered).
    total_topic_answers = 0
    try:
        _sid = authoritative_student_id
        _topic = req.topic
        cnt = await asyncio.to_thread(
            lambda: supabase.table("event_logs")
                .select("id", count="exact")
                .eq("student_id", _sid)
                .eq("topic", _topic)
                .execute()
        )
        total_topic_answers = cnt.count or 0
    except Exception:
        pass

    # Alert teacher if student mastery is critically low (≤0.3) after a wrong answer
    new_mastery = state.get("mastery_score", 1.0)
    if not state.get("is_correct") and new_mastery <= 0.3:
        short_id = authoritative_student_id[:8].upper()
        error_cat = state.get("error_category") or "unknown error"
        root_cause = state.get("root_cause") or ""
        alert_msg = (
            f"⚠️ *Student Alert*\n"
            f"Student: {short_id}\n"
            f"Subject: {effective_subject} | Topic: {req.topic}\n"
            f"Mastery: {round(new_mastery * 100)}% — needs help\n"
            f"Error: {error_cat}"
            + (f"\nRoot cause: {root_cause}" if root_cause else "")
        )
        background_tasks.add_task(alert_admin, alert_msg)

    # Pre-generate the next question while the student reads feedback.
    # Q1–3: non-personalized fresh question (no student history).
    # Q4+:  fully adaptive (uses student error history for personalisation).
    topic_done = state.get("topic_complete", False)
    if req.session_id and not topic_done:
        background_tasks.add_task(
            _prefetch_next_question,
            session_id=req.session_id,
            student_id=authoritative_student_id,
            topic=req.topic,
            subject=effective_subject,
            language=effective_language,
            question_type=authoritative_question_type,
            is_adaptive=True,
            total_answers=total_topic_answers,
        )

    # Award coins for correct answers + topic completion milestones (non-blocking).
    coins_awarded = 0
    new_coin_balance = 0
    if state.get("is_correct"):
        coin_amt = COINS_CORRECT_ANSWER
        if state.get("topic_complete"):
            coin_amt += COINS_MASTERY_COMPLETE
        coins_awarded = coin_amt
        reason = "mastery_milestone" if state.get("topic_complete") else "correct_answer"
        background_tasks.add_task(
            _award_coins, authoritative_student_id, coin_amt, reason,
            {"topic": req.topic, "subject": effective_subject},
        )

    draft = state.get("draft") or {}
    return {
        "is_correct": state.get("is_correct"),
        "correct_answer": draft.get("correct_answer") or draft.get("answer"),
        "misconception": state.get("error_category"),
        "partial_credit": state.get("partial_credit"),
        "marks_awarded": round((state.get("partial_credit") or 0) * draft.get("max_marks", 1))
                         if authoritative_question_type != "mcq" else None,
        "max_marks": draft.get("max_marks") if authoritative_question_type != "mcq" else None,
        "feedback": state.get("feedback"),
        "explanation": state.get("explanation") or None,  # MCQ: why the correct option is right
        # Essay-only: strengths, improvements, band, full model answer + "how it
        # should look" outline so the student sees the target format, not just a
        # one-line critique. Absent (None) for MCQ / short-answer.
        "essay_detail": state.get("essay_detail") or None,
        "teacher_action_plan": state.get("teacher_action_plan"),
        "mastery_score": state.get("mastery_score"),
        "topic_complete": state.get("topic_complete"),
        "next_topic": state.get("next_topic"),
        "session_id": req.session_id,
        # Gamification
        "streak": new_streak,
        "wrong_count": new_wrong,
        "score": new_score,
        "points_awarded": points_awarded,
        "trigger_penalty_game": trigger_penalty_game,
        "coins_awarded": coins_awarded,
    }

# --- G1: Leaderboard ---

# Pseudonyms shown to students. Must match shortName() in the web app (routes/leaderboard.tsx) so a
# student sees the same name everywhere.
_LB_ADJ = ["Pantas", "Bijak", "Gagah", "Setia", "Berani", "Ceria", "Tangkas", "Lincah", "Gigih", "Cergas", "Hebat", "Teguh"]
_LB_ANI = ["Helang", "Harimau", "Kancil", "Rimau", "Rusa", "Singa", "Gajah", "Kuda", "Tupai", "Arnab", "Enggang", "Panda"]


# Aggregating every quiz_sessions row on each request does not scale; keep the ranking for a short while
# (the web app polls every 30 s). Per worker, keyed by subject filter (None = all subjects).
_LB_CACHE: Dict[Optional[str], tuple] = {}
_LB_TTL = 45  # seconds


def _lb_pseudonym(student_id: str) -> str:
    try:
        seed = int(student_id.replace("-", "")[-8:], 16)
    except ValueError:
        seed = 0
    return f"{_LB_ADJ[seed % len(_LB_ADJ)]} {_LB_ANI[(seed // len(_LB_ADJ)) % len(_LB_ANI)]}"


@app.get("/leaderboard")
async def get_leaderboard(
    subject: Optional[str] = None,
    limit: int = 10,
    authorization: Optional[str] = Header(default=None),
):
    """Class leaderboard — top students by cumulative quiz score plus game-win bonus (50 pts/win).

    Requires a signed-in user. Students are minors, so a student sees only a pseudonym (`display_name`),
    their own row flagged `is_me`, and no ids or names. A teacher also gets `student_id` + `student_name`
    for students in their own classes; an admin gets them for everyone.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in to see the leaderboard")
    uid = await _token_uid(authorization.split(" ", 1)[1].strip())
    if not uid:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    limit = max(1, min(limit, 50))
    try:
        role = await _role_of(uid)
        # None = may see every name (admin); set = names only for these ids; empty set = pseudonyms only.
        named_ids: Optional[set] = set()
        if role == "admin":
            named_ids = None
        elif role == "teacher":
            named_ids = await _teacher_student_ids(uid)

        ranked_all = _LB_CACHE.get(subject)
        if ranked_all is None or (time.time() - ranked_all[0]) > _LB_TTL:
            q = supabase.table("quiz_sessions").select("student_id, score, subject")
            if subject:
                q = q.eq("subject", subject)
            rows = (q.execute().data or [])

            totals: Dict[str, Dict] = {}
            for row in rows:
                sid = row["student_id"]
                if sid not in totals:
                    totals[sid] = {"total_score": 0, "quiz_sessions": 0, "game_wins": 0}
                totals[sid]["total_score"] += row.get("score") or 0
                totals[sid]["quiz_sessions"] += 1

            # Bonus points from mini-game wins (table may not exist yet — non-fatal)
            try:
                gres = supabase.table("game_scores").select("student_id").eq("result", "win").execute()
                for grow in (gres.data or []):
                    sid = grow["student_id"]
                    if sid in totals:
                        totals[sid]["game_wins"] += 1
                        totals[sid]["total_score"] += 50
            except Exception:
                pass

            full = sorted(
                [{"student_id": k, **v} for k, v in totals.items()],
                key=lambda x: x["total_score"],
                reverse=True,
            )
            for i, entry in enumerate(full):
                entry["rank"] = i + 1
            ranked_all = (time.time(), full)
            _LB_CACHE[subject] = ranked_all
        ranked = [dict(e) for e in ranked_all[1][:limit]]

        def _may_name(sid: str) -> bool:
            return named_ids is None or sid in named_ids

        # Real names, only for rows the caller may see. The service-role key bypasses the profiles RLS
        # policy (profiles_select_own), so they must be resolved here, not on the frontend.
        names: Dict[str, str] = {}
        name_ids = [e["student_id"] for e in ranked if _may_name(e["student_id"])]
        if name_ids:
            try:
                prof = supabase.table("profiles").select("id, full_name").in_("id", name_ids).execute()
                names = {
                    r["id"]: r["full_name"]
                    for r in (prof.data or [])
                    if (r.get("full_name") or "").strip()
                }
            except Exception:
                names = {}

        out = []
        for e in ranked:
            sid = e["student_id"]
            item = {
                "rank": e["rank"],
                "total_score": e["total_score"],
                "quiz_sessions": e["quiz_sessions"],
                "game_wins": e["game_wins"],
                "display_name": _lb_pseudonym(sid),
                "is_me": sid == uid,
            }
            if _may_name(sid):
                item["student_id"] = sid
                item["student_name"] = names.get(sid)
            elif sid == uid:
                item["student_id"] = sid
            out.append(item)

        return {"subject": subject, "leaderboard": out}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --- G2: Penalty game result persistence ---

class PenaltyGameResultRequest(BaseModel):
    student_id: str
    quiz_session_id: Optional[str] = None
    game_type: str   # catch_stars | dino_runner | flappy_bird
    result: str      # win | loss
    duration_ms: Optional[int] = None
    # Assessment-integrated games replay a specific question; on a win we credit
    # partial mastery recovery for that topic. Absent for arcade penalty games.
    topic: Optional[str] = None
    subject: Optional[str] = None

_VALID_GAMES   = {"catch_stars", "dino_runner", "flappy_bird", "sentence_builder", "connector_catch"}
_VALID_RESULTS = {"win", "loss"}
# Half of a full first-try correct (+0.1). Nets a prior wrong (-0.05) back toward
# neutral without ever exceeding a genuine correct answer, so mastery can't be farmed.
_GAME_MASTERY_DELTA = 0.05

@app.post("/penalty_game_result")
async def post_penalty_game_result(req: PenaltyGameResultRequest):
    """Record the outcome of a penalty mini-game and return points awarded."""
    if req.game_type not in _VALID_GAMES:
        raise HTTPException(status_code=422, detail=f"game_type must be one of {_VALID_GAMES}")
    if req.result not in _VALID_RESULTS:
        raise HTTPException(status_code=422, detail="result must be 'win' or 'loss'")

    safe_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    row: Dict = {"student_id": safe_id, "game_type": req.game_type, "result": req.result}
    if req.quiz_session_id:
        row["quiz_session_id"] = req.quiz_session_id
    if req.duration_ms is not None:
        row["duration_ms"] = req.duration_ms

    try:
        supabase.table("game_scores").insert(row).execute()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    pts = 50 if req.result == "win" else 0
    is_win = req.result == "win"

    # Assessment-integrated win → credit partial mastery recovery for the replayed topic.
    mastery_score = None
    mastery_delta = 0.0
    if is_win and req.topic:
        try:
            now = datetime.now()
            rpc_res = supabase.rpc("increment_mastery", {
                "p_student_id": safe_id,
                "p_topic": req.topic,
                "p_subject": req.subject or "",
                "p_delta": _GAME_MASTERY_DELTA,
                "p_last_assessed_at": now.isoformat(),
                "p_next_review_at": (now + timedelta(days=2)).isoformat(),
            }).execute()
            mastery_score = rpc_res.data
            mastery_delta = _GAME_MASTERY_DELTA
            # Trace the recovery so it's distinguishable from a first-try correct.
            supabase.table("event_logs").insert({
                "student_id": safe_id,
                "subject": req.subject or "",
                "topic": req.topic,
                "is_correct": True,
                "diagnostic_tag": "Recovered via game reinforcement",
                "error_category": "None",
            }).execute()
        except Exception as e:
            # Mastery credit is best-effort — never fail the game result on it.
            print(f"[Gamification] mastery recovery credit failed: {e}")

    # Award coins for a game win (best-effort, non-blocking).
    coins_awarded_game = 0
    if is_win:
        coins_awarded_game = COINS_GAME_WIN
        try:
            await _award_coins(safe_id, COINS_GAME_WIN, "game_win", {"game_type": req.game_type})
        except Exception:
            pass

    return {
        "recorded": True,
        "points_awarded": pts,
        "total_score": pts,
        "game_wins": 1 if is_win else 0,
        "mastery_score": mastery_score,
        "mastery_delta": mastery_delta,
        "coins_awarded": coins_awarded_game,
        "message": "Great job! +50 leaderboard bonus points!" if pts else "Keep trying — you'll get them next time!",
    }


class WritingGameRequest(BaseModel):
    subject: str
    topic: str
    language: str = "English"


@app.post("/writing_game_challenge")
async def post_writing_game_challenge(req: WritingGameRequest):
    """Generate a writing-native mini-game payload (sentence builder + connector catch).

    Used by the composition penalty games — essays have no correct-letter, so instead of
    the MCQ reaction games we reinforce writing mechanics (word order, cohesive devices).
    """
    effective_language = _effective_language(req.subject, req.language)
    challenge = await asyncio.to_thread(
        generate_writing_challenge, req.subject, req.topic, effective_language
    )
    return challenge


class LessonRequest(BaseModel):
    topic: str
    subject: str
    form_level: int = 4
    language: str = "English"
    force_regenerate: bool = False

class QuizRequest(BaseModel):
    lesson_id: Optional[str] = None
    notes_content: Optional[str] = None
    topic: Optional[str] = None
    num_questions: int = Field(default=5, ge=1, le=20)
    difficulty: str = "medium"
    language: str = "English"
    question_type: str = "mcq"   # "mcq" | "short_answer" | "essay"

@app.post("/generate_lesson")
async def api_generate_lesson(req: LessonRequest):
    if req.force_regenerate:
        lesson = generate_lesson(req.topic, req.subject, req.form_level, req.language)
    else:
        lesson = get_or_create_lesson(req.topic, req.subject, req.form_level, req.language)

    if not lesson:
        raise HTTPException(status_code=503, detail="Lesson generation failed — check LLM API keys and DSKP ingestion.")
    return _flatten_lesson(lesson)

@app.post("/generate_quiz")
async def api_generate_quiz(req: QuizRequest, authorization: Optional[str] = Header(default=None)):
    await require_teacher(authorization)
    if not req.lesson_id and not req.notes_content:
        raise HTTPException(status_code=400, detail="Provide either lesson_id or notes_content.")

    quiz = generate_quiz(
        lesson_id=req.lesson_id,
        notes_content=req.notes_content,
        topic=req.topic,
        num_questions=req.num_questions,
        difficulty=req.difficulty,
        language=req.language,
        question_type=req.question_type,
    )

    if "error" in quiz:
        raise HTTPException(status_code=503, detail=quiz["error"])
    # C4: strip answer fields — DB retains full questions for server-side grading
    if "questions" in quiz:
        quiz = dict(quiz)
        quiz["questions"] = [_strip_answer_fields(q) for q in quiz.get("questions", [])]
    return quiz

@app.get("/lesson/{lesson_id}")
async def api_get_lesson(lesson_id: str):
    res = supabase.table("generated_lessons").select("*").eq("id", lesson_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Lesson not found.")
    row = res.data[0]
    # Flatten notes_json into the top-level response so frontend can read
    # key_terms, worked_example, mindmap, notes_markdown directly.
    notes_json = row.pop("notes_json", None) or {}
    notes_json.pop("_source_chunks", None)  # strip internal field
    return {**row, **notes_json}

@app.get("/quiz/{quiz_id}")
async def api_get_quiz(quiz_id: str, authorization: Optional[str] = Header(default=None)):
    """Full quiz with answer keys, for the teacher Command Centre. Students use
    /student/quiz/{id}, which strips the keys."""
    teacher_uid = await require_teacher(authorization)
    import re as _re
    if not _re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", quiz_id, _re.I):
        raise HTTPException(status_code=404, detail="Quiz not found.")
    res = await asyncio.to_thread(lambda: supabase.table("quizzes").select("*").eq("id", quiz_id).execute())
    if not res.data:
        raise HTTPException(status_code=404, detail="Quiz not found.")
    owner = res.data[0].get("owner_id")
    if owner and owner != teacher_uid and not await _is_admin(teacher_uid):
        raise HTTPException(status_code=404, detail="Quiz not found.")
    return res.data[0]

# --- Chat endpoints ---

class ChatRequest(BaseModel):
    student_id: str
    message: str
    lesson_id: Optional[str] = None
    # Question-mode grounding: the question the student is currently looking at.
    session_id: Optional[str] = None
    question: Optional[str] = None
    options: Optional[dict] = None
    correct_answer: Optional[str] = None
    topic: Optional[str] = None
    subject: Optional[str] = None
    passage: Optional[str] = None
    # Post-submission context — populated once the student has answered.
    student_answer: Optional[str] = None
    is_correct: Optional[bool] = None
    feedback: Optional[str] = None
    # Client-supplied recent turns for continuity when there's no lesson to persist against.
    history: Optional[list] = None
    # UI language hint ("en" / "ms") — used for TTS when subject doesn't determine it.
    language: str = "English"

def _subject_to_tts_language(subject: str, ui_language: str = "English") -> str:
    """Map a KSSM subject name → TTS language string matching _TTS_VOICE_MAP keys."""
    s = (subject or "").lower()
    if any(k in s for k in ("melayu", "malaysia")):
        return "Bahasa Melayu"
    if any(k in s for k in ("cina", "chinese", "mandarin", "华文")):
        return "Bahasa Cina"
    if any(k in s for k in ("english", "inggeris")):
        return "English"
    # Content subjects (Physics, Chemistry, etc.) follow the UI language.
    if ui_language.lower() in ("ms", "bahasa melayu", "melayu", "malay", "bm"):
        return "Bahasa Melayu"
    return "English"

@app.post("/chat")
async def api_chat(req: ChatRequest):
    safe_student_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    question_context = {
        "question": req.question,
        "options": req.options,
        "correct_answer": req.correct_answer,
        "topic": req.topic,
        "subject": req.subject,
        "passage": req.passage,
        "student_answer": req.student_answer,
        "is_correct": req.is_correct,
        "feedback": req.feedback,
    }
    result = lesson_chat(
        safe_student_id,
        req.lesson_id,
        req.message,
        question_context=question_context,
        history=req.history,
        session_id=req.session_id,
    )
    if not result.get("reply"):
        raise HTTPException(status_code=503, detail="Chat agent failed to generate a reply.")

    # TTS is decoupled — frontend calls /tts/stream with the reply text.
    # This keeps chat latency at LLM-only speed (no audio generation blocking).
    result["tts_lang"] = _subject_to_tts_language(req.subject or "", req.language)
    return result

@app.get("/chat/history/session/{session_id}/{student_id}")
async def api_chat_history_session(session_id: str, student_id: str):
    safe_student_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    history = get_chat_history(safe_student_id, session_id=session_id)
    return {"session_id": session_id, "messages": history}

@app.get("/chat/history/{lesson_id}/{student_id}")
async def api_chat_history(lesson_id: str, student_id: str):
    safe_student_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    history = get_chat_history(safe_student_id, lesson_id=lesson_id)
    return {"lesson_id": lesson_id, "messages": history}

# --- Session resume endpoints ---

class ResumeSessionRequest(BaseModel):
    session_id: str
    student_id: str

@app.post("/resume_session")
async def resume_session(req: ResumeSessionRequest):
    """
    Return the current unanswered question for a session.
    If the student already submitted the last question, generate a new one.
    """
    safe_student_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id

    res = supabase.table("quiz_sessions").select("*").eq("id", req.session_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Session not found.")

    session = res.data[0]
    if session["student_id"] != safe_student_id:
        raise HTTPException(status_code=403, detail="Session does not belong to this student.")
    if session["status"] == "complete":
        return {"status": "complete", "message": "This topic is complete. Great work!",
                "session_id": req.session_id, "lesson_id": session.get("lesson_id")}

    # If there is a saved unanswered draft, return it directly
    if session.get("current_draft"):
        return {
            "status": "active",
            "resumed": True,
            "session_id": req.session_id,
            "lesson_id": session.get("lesson_id"),
            "topic": session.get("topic", ""),
            "subject": session.get("subject", ""),
            "question_type": session.get("question_type", "mcq"),
            "answered_count": session.get("answered_count", 0),
            "mastery_score": session.get("mastery_score", 0.0),
            "question_data": _strip_answer_fields(session["current_draft"]),
        }

    # No draft — generate the next question using stored session context
    state = AgentState(
        student_id=safe_student_id,
        topic=session.get("topic", ""),
        subject=session.get("subject", ""),
        language=session.get("language", "English"),
        form_level=session.get("form_level", 4),
        is_adaptive=session.get("is_adaptive", False),
        question_type=session.get("question_type", "mcq"),
        context="",
        dskp_criteria="",
        student_history="",
        draft=None,
        student_answer=None,
        is_correct=False,
        partial_credit=None,
        mastery_score=session.get("mastery_score", 0.0),
        feedback="",
        teacher_action_plan="",
        mnemonic_lyrics=None,
        media_url=None,
        video_broll=None,
        h5p_content=None,
        diagram_svg=None,
        worked_example=None,
        topic_complete=False,
        next_topic=session["topic"],
        error_category=None,
        root_cause=None,
        intervention_plan=None,
        essay_detail=None,
        answered_count=0,
        target_kbat=None,
        seen_questions=None,
    )

    state.update(await asyncio.to_thread(retriever_node, state))
    if session["question_type"] == "mcq":
        state.update(await asyncio.to_thread(studio_node, state))
    if not state.get("draft"):
        state.update(await asyncio.to_thread(generator_node, state))

    new_draft = state.get("draft")

    # Persist the new draft back to the session
    try:
        supabase.table("quiz_sessions").update({"current_draft": new_draft})\
            .eq("id", req.session_id).execute()
    except Exception as e:
        print(f"-> Session draft update error (non-fatal): {e}")

    return {
        "status": "active",
        "resumed": False,
        "session_id": req.session_id,
        "lesson_id": session.get("lesson_id"),
        "topic": session["topic"],
        "subject": session["subject"],
        "question_type": session["question_type"],
        "answered_count": session["answered_count"],
        "mastery_score": session["mastery_score"],
        "question_data": _strip_answer_fields(new_draft),
    }

@app.get("/session/{session_id}")
async def get_session(session_id: str):
    """Return session metadata (no question generation)."""
    res = supabase.table("quiz_sessions").select(
        "id, student_id, topic, subject, language, question_type, is_adaptive, "
        "lesson_id, answered_count, mastery_score, status, created_at"
    ).eq("id", session_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Session not found.")
    return res.data[0]


@app.get("/listening_audio/{session_id}")
async def get_listening_audio(session_id: str):
    """Poll for listening question TTS audio. Returns ready=False while generating.
    Frontend should poll every ~2s until ready=True, then play audio_url."""
    res = await asyncio.to_thread(
        lambda: supabase.table("quiz_sessions")
            .select("current_draft")
            .eq("id", session_id)
            .execute()
    )
    if not res.data:
        raise HTTPException(status_code=404, detail="Session not found.")
    draft = res.data[0].get("current_draft") or {}
    audio_url = draft.get("audio_url")
    return {"session_id": session_id, "audio_url": audio_url, "ready": bool(audio_url)}


_TTS_STREAM_VOICES = {
    "en": "en-US-AriaNeural",   # more conversational/natural than Jenny
    "ms": "ms-MY-YasminNeural",
    "bm": "ms-MY-YasminNeural",
    "zh": "zh-CN-XiaoxiaoNeural",
    "cn": "zh-CN-XiaoxiaoNeural",
}

def _prepare_tts_text(text: str) -> str:
    """Strip markdown and emojis so edge-tts receives clean plain text."""
    # Strip emojis (all Unicode emoji/symbol blocks)
    text = re.sub(
        u"[\U0001F600-\U0001F64F"  # emoticons
        u"\U0001F300-\U0001F5FF"   # symbols & pictographs
        u"\U0001F680-\U0001F6FF"   # transport & map
        u"\U0001F1E0-\U0001F1FF"   # flags
        u"\U00002600-\U000026FF"   # misc symbols
        u"\U00002700-\U000027BF"   # dingbats
        u"\U0001F900-\U0001F9FF"   # supplemental symbols
        u"\U0001FA00-\U0001FAFF"   # extended symbols
        u"\U00002300-\U000023FF"   # misc technical
        u"\U0000FE00-\U0000FE0F"   # variation selectors
        u"]+",
        "", text, flags=re.UNICODE
    )
    # Strip markdown formatting
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text, flags=re.DOTALL)
    text = re.sub(r'\*(.+?)\*',     r'\1', text, flags=re.DOTALL)
    text = re.sub(r'#{1,6}\s+',     '',    text)
    text = re.sub(r'`([^`]+)`',     r'\1', text)
    text = re.sub(r'\[(.+?)\]\(.+?\)', r'\1', text)
    text = re.sub(r'[-*_]{3,}',     '',    text)
    text = re.sub(r'\s+',           ' ',   text).strip()
    return text.strip()


@app.get("/tts/stream")
async def tts_stream(text: str, lang: str = "en"):
    """Stream TTS audio directly — no Supabase Storage round-trip.
    Uses edge-tts with AriaNeural (EN) / YasminNeural (MS) / XiaoxiaoNeural (ZH).
    SSML break tags add natural pauses at punctuation for human-like pacing.
    """
    lang = (lang or "en").lower().strip()
    voice = _TTS_STREAM_VOICES.get(lang[:2], "en-US-AriaNeural")
    prepared = _prepare_tts_text(text)

    async def _stream():
        communicate = edge_tts.Communicate(
            prepared,
            voice=voice,
            rate="-8%",    # slightly slower — more natural pacing
            pitch="-3Hz",  # slightly warmer/lower tone
        )
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                yield chunk["data"]

    return StreamingResponse(_stream(), media_type="audio/mpeg")


class FeedbackRequest(BaseModel):
    student_id: Optional[str] = None
    quiz_id: Optional[str] = None
    lesson_id: Optional[str] = None
    test_score: Optional[float] = None
    suggested_improvements: Optional[str] = None
    raw_payload: Optional[Dict] = None

@app.post("/submit_feedback")
async def submit_feedback(req: FeedbackRequest):
    """Lovable dashboard posts student/teacher feedback here."""
    safe_student_id = None
    if req.student_id:
        safe_student_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id

    row = {
        "student_id": safe_student_id,
        "quiz_id": req.quiz_id,
        "lesson_id": req.lesson_id,
        "test_score": req.test_score,
        "suggested_improvements": req.suggested_improvements,
        "raw_payload": req.raw_payload or {},
        "status": "pending",
    }

    try:
        res = supabase.table("user_feedback").insert(row).execute()
        feedback_id = res.data[0]["id"] if res.data else None
        return {"status": "queued", "feedback_id": feedback_id}
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e))

@app.post("/process_feedback")
async def trigger_process_feedback(batch_size: int = 10, authorization: Optional[str] = Header(default=None)):
    """Manually trigger one processing cycle (for testing or on-demand runs)."""
    await require_admin(authorization)
    count = process_pending_batch(batch_size=batch_size)
    return {"processed": count}

def _get_flagged_students(threshold: int = 2, student_ids: Optional[list] = None) -> list:
    """
    Find students who have made the same error_category ≥ threshold times on the
    same topic. These are the students who need direct teacher intervention —
    the AI's hint tier has not resolved their misconception.
    """
    try:
        from collections import defaultdict
        def _wrong(lo, hi):
            q = supabase.table("event_logs")\
                .select("student_id, subject, topic, error_category, root_cause, created_at")
            if student_ids is not None:
                q = q.in_("student_id", list(student_ids))
            return q.eq("is_correct", False)\
                .not_.is_("error_category", "null")\
                .neq("error_category", "None")\
                .neq("error_category", "none")\
                .order("created_at", desc=True)\
                .range(lo, hi).execute()

        rows = _fetch_pages(_wrong)
        if not rows:
            return []

        counts: dict = defaultdict(lambda: {"count": 0, "root_causes": [], "subjects": [], "last_seen": None})
        for row in rows:
            key = (row["student_id"], row["topic"], row.get("error_category") or "Unknown")
            counts[key]["count"] += 1
            if row.get("root_cause"):
                counts[key]["root_causes"].append(row["root_cause"])
            if row.get("subject") and not counts[key]["subjects"]:
                counts[key]["subjects"].append(row["subject"])
            if counts[key]["last_seen"] is None:
                counts[key]["last_seen"] = row["created_at"]

        flagged_raw = []
        for (student_id, topic, error_category), data in counts.items():
            if data["count"] >= threshold:
                flagged_raw.append({
                    "student_id": student_id,
                    "subject": data["subjects"][0] if data["subjects"] else "",
                    "topic": topic,
                    "error_category": error_category,
                    "wrong_count": data["count"],
                    "root_cause": data["root_causes"][0] if data["root_causes"] else "",
                    "last_seen": data["last_seen"],
                    "intervention_script": "",
                    "suggested_activity": "",
                })

        # No cap: every student who needs help is listed (the LLM scripts are capped instead).
        flagged_raw.sort(key=lambda x: x["wrong_count"], reverse=True)

        # Batch-fetch names for flagged students
        if flagged_raw:
            unique_ids = list({f["student_id"] for f in flagged_raw})
            try:
                prof_res = supabase.table("profiles")\
                    .select("id, full_name")\
                    .in_("id", unique_ids)\
                    .execute()
                names = {
                    row["id"]: row["full_name"]
                    for row in (prof_res.data or [])
                    if row.get("full_name")
                }
                for f in flagged_raw:
                    f["student_name"] = names.get(f["student_id"]) or None
            except Exception:
                for f in flagged_raw:
                    f["student_name"] = None

        return flagged_raw
    except Exception as e:
        print(f"[teacher_insights] flagged student query failed: {e}")
        return []


_LLM_SCRIPT_CAP = 20


def _fetch_pages(page, size: int = 1000, cap: int = 50_000) -> list:
    """Collect every row of a PostgREST query; page(lo, hi) runs it with .range(lo, hi).
    Supabase returns at most 1000 rows per request, so a plain .limit() silently truncates."""
    rows: list = []
    while len(rows) < cap:
        batch = page(len(rows), len(rows) + size - 1).data or []
        rows.extend(batch)
        if len(batch) < size:
            break
    return rows


def _fallback_intervention(f: dict) -> dict:
    """
    Deterministic teacher note built from the diagnosis we already have
    (error_category + root_cause). Used whenever the LLM batch fails to yield a
    script for a flagged case, so a "Conceptual Gap" card on the dashboard is
    NEVER shown with an empty teacher note (previously a malformed-JSON batch
    blanked out every card at once).
    """
    topic = f.get("topic") or "this topic"
    cause = (f.get("root_cause") or "").strip()
    cause_clause = f" {cause}" if cause else ""
    return {
        "intervention_script": (
            f"This student keeps making the same mistake on '{topic}'.{cause_clause} "
            f"Sit with them, ask them to re-explain the idea in their own words, and "
            f"correct the misunderstanding directly before moving on."
        ),
        "suggested_activity": (
            f"Work through one simpler {topic} example together, then have the student "
            f"attempt a similar one on their own to confirm the concept has stuck."
        ),
    }


def _generate_intervention_scripts(flagged: list) -> list:
    """
    For each flagged student, generate a teacher-facing intervention script in a
    single batched LLM call. This avoids per-student API calls and stays within
    latency budget for the teacher dashboard.

    Parsing is defensive: the LLM occasionally emits malformed JSON (e.g. an
    unescaped quote mid-string). Rather than let one bad character wipe every
    script, we recover the payload where possible and fall back to a
    diagnosis-derived note per case, so the dashboard always shows a real note.
    """
    if not flagged:
        return []
    # One LLM call covers the worst _LLM_SCRIPT_CAP cases (flagged is sorted by wrong_count);
    # the rest get the deterministic note, so a big class doesn't blow the token budget.
    rest = [{**f, **_fallback_intervention(f)} for f in flagged[_LLM_SCRIPT_CAP:]]
    flagged = flagged[:_LLM_SCRIPT_CAP]
    try:
        cases = "\n".join([
            f"{i+1}. Topic: {f['topic']} | Error type: {f['error_category']} "
            f"(x{f['wrong_count']}) | Diagnosed reason: {f['root_cause'] or 'not specified'}"
            for i, f in enumerate(flagged)
        ])
        prompt = f"""You are an expert Malaysian secondary school teaching assistant (KSSM curriculum).
Each case below is a student who has repeatedly made the same mistake. The AI system has already
attempted to help but the misconception persists. The teacher needs to intervene directly.

For each case, write:
1. A 2-sentence script the teacher can say to the student in class (conversational, supportive tone,
   mix of English and Bahasa Malaysia is fine). Do NOT give away the answer — scaffold understanding.
2. One concrete 5-minute micro-activity the teacher can do (e.g. draw a diagram, ask student to
   re-explain in their own words, work through a simpler analogous example).

Cases:
{cases}

Return ONLY a JSON object:
{{
  "interventions": [
    {{"index": 1, "script": "...", "suggested_activity": "..."}},
    ...
  ]
}}"""

        res = call_llm(prompt, want_json=True, temperature=0.4, max_tokens=1500)

        # Defensive parse: raw JSON → de-fenced/prose-stripped payload → {}.
        # Never lets a single malformed response throw and blank out every case.
        try:
            data = json.loads(res.text)
        except json.JSONDecodeError:
            try:
                data = json.loads(_extract_json_payload(res.text))
            except json.JSONDecodeError as exc:
                print(f"[teacher_insights] intervention JSON unrecoverable: {exc}")
                data = {}
        if isinstance(data, list):
            data = data[0] if data else {}

        # Build the index→script map, skipping any item missing an index/script.
        script_map: dict = {}
        for item in (data.get("interventions", []) if isinstance(data, dict) else []):
            if isinstance(item, dict) and "index" in item:
                script_map[item["index"]] = item

        result = []
        for i, f in enumerate(flagged):
            s = script_map.get(i + 1, {})
            script = (s.get("script") or "").strip()
            activity = (s.get("suggested_activity") or "").strip()
            if not script:
                fb = _fallback_intervention(f)
                script = script or fb["intervention_script"]
                activity = activity or fb["suggested_activity"]
            result.append({**f, "intervention_script": script, "suggested_activity": activity})
        return result + rest
    except Exception as e:
        print(f"[teacher_insights] intervention script generation failed: {e}")
        return [{**f, **_fallback_intervention(f)} for f in flagged] + rest


def _build_student_diagnostics(flagged: list) -> list:
    """
    Aggregate per-(student, topic, error) flagged items into one summary per student.
    Uses the highest-wrong-count topic's intervention script as the student-level one.
    """
    from collections import defaultdict
    by_student: dict = defaultdict(list)
    for item in flagged:
        by_student[item["student_id"]].append(item)

    result = []
    for student_id, items in by_student.items():
        items_sorted = sorted(items, key=lambda x: x["wrong_count"], reverse=True)
        top = items_sorted[0]
        result.append({
            "student_id": student_id,
            "student_name": top.get("student_name"),
            "total_errors": sum(i["wrong_count"] for i in items),
            "topics": [
                {
                    "topic": i["topic"],
                    "subject": i.get("subject", ""),
                    "error_category": i["error_category"],
                    "wrong_count": i["wrong_count"],
                    "root_cause": i.get("root_cause") or "",
                    "intervention_script": i.get("intervention_script") or "",
                    "suggested_activity": i.get("suggested_activity") or "",
                }
                for i in items_sorted
            ],
            "dominant_error": top["error_category"],
            "intervention_script": top.get("intervention_script") or "",
            "suggested_activity": top.get("suggested_activity") or "",
            "last_seen": top.get("last_seen"),
        })

    # No cap: the roster marks every flagged student "Needs help" and links to this card.
    result.sort(key=lambda x: x["total_errors"], reverse=True)
    return result


def _build_misconception_clusters(flagged: list) -> list:
    """
    Aggregate flagged students by error_category to show which misconceptions
    are class-wide vs individual. Returns sorted by student count descending.
    """
    from collections import defaultdict
    clusters: dict = defaultdict(lambda: {"error_category": "", "student_count": 0, "topics": set()})
    for f in flagged:
        cat = f["error_category"]
        clusters[cat]["error_category"] = cat
        clusters[cat]["student_count"] += 1
        clusters[cat]["topics"].add(f["topic"])

    result = [
        {
            "error_category": v["error_category"],
            "student_count": v["student_count"],
            "topics_affected": list(v["topics"]),
        }
        for v in clusters.values()
    ]
    result.sort(key=lambda x: x["student_count"], reverse=True)
    return result


def _generate_teacher_narrative(
    class_mastery: list,
    alerts: list,
    active_students: int | None,
    class_average_mastery: int | None,
    weakest_topic: str | None,
    flagged_count: int = 0,
) -> str:
    try:
        mastery_summary = ""
        if class_mastery:
            mastery_summary = "\n".join(
                f"  - {r.get('subject','?')}: {r.get('mastery','?')}%" for r in class_mastery[:10]
            )
        alerts_summary = ""
        if alerts:
            alerts_summary = "\n".join(
                f"  - [{a['topic']}] {a['category']}: {a['observation']}" for a in alerts[:10]
            )
        prompt = f"""You are an AI teaching assistant summarising a class performance report for a Malaysian secondary school teacher.

Class stats:
- Active students: {active_students if active_students is not None else 'unknown'}
- Class average mastery: {class_average_mastery if class_average_mastery is not None else 'unknown'}%
- Weakest topic: {weakest_topic if weakest_topic is not None else 'unknown'}
- Students flagged for repeated misconceptions needing direct teacher attention: {flagged_count}

Recent errors (last 10 wrong answers):
{alerts_summary or '  (none recorded)'}

Student mastery snapshot (up to 10 rows):
{mastery_summary or '  (no data)'}

Write a 3–5 sentence narrative in plain English for the teacher. Cover: overall class health, the most urgent topic to address, any patterns in errors, whether any students need direct 1-on-1 attention, and a concrete recommended action for today's lesson. Be direct and practical — no filler."""

        res = call_llm(prompt, temperature=0.4, max_tokens=300, free_only=True)
        return res.text.strip() if res and res.text else ""
    except Exception as e:
        print(f"[teacher_insights] narrative generation failed: {e}")
        return ""


# ---------------------------------------------------------------------------
# Insights cache — persisted to disk so server restarts don't burn LLM quota.
# In-memory dict is loaded from _INSIGHTS_CACHE_FILE on startup; written back
# after every refresh. TTL is 24 h; only force_refresh=true re-runs the LLM.
# ---------------------------------------------------------------------------
import time as _time

_INSIGHTS_CACHE_FILE = os.path.join(os.path.dirname(__file__), "..", ".insights_cache.json")
# ── Caller scoping for teacher-facing endpoints ─────────────────────────────
# Teachers only see students in their own classrooms; admins see everyone.

async def _teacher_auth(authorization: Optional[str] = Header(default=None)) -> str:
    # require_teacher is defined further down the module; resolve it at call time.
    return await require_teacher(authorization)


async def _role_of(uid: str) -> Optional[str]:
    res = await asyncio.to_thread(
        lambda: supabase.table("profiles").select("role").eq("id", uid).limit(1).execute()
    )
    return res.data[0].get("role") if res.data else None


async def _is_admin(uid: str) -> bool:
    return await _role_of(uid) == "admin"


async def _teacher_student_ids(uid: str) -> Optional[set]:
    """Student ids in the caller's classrooms, or None for an admin (= everyone)."""
    if await _is_admin(uid):
        return None
    cls = await asyncio.to_thread(
        lambda: supabase.table("classrooms").select("id").eq("teacher_id", uid).execute()
    )
    cids = [c["id"] for c in (cls.data or [])]
    if not cids:
        return set()
    mem = await asyncio.to_thread(
        lambda: supabase.table("classroom_members").select("student_id").in_("classroom_id", cids).execute()
    )
    return {m["student_id"] for m in (mem.data or [])}


async def _require_owns_student(uid: str, student_id: str) -> None:
    ids = await _teacher_student_ids(uid)
    if ids is not None and student_id not in ids:
        raise HTTPException(status_code=403, detail="That student is not in your classes.")


_INSIGHTS_CACHE: dict = {"data": None, "cached_at": None}
_INSIGHTS_TTL: int = 86400        # seconds (24 h)
_insights_refresh_lock = asyncio.Lock()


def _load_insights_cache():
    """Load persisted cache from disk on startup."""
    try:
        with open(_INSIGHTS_CACHE_FILE, "r") as f:
            saved = json.load(f)
        if saved.get("cached_at") and (_time.time() - saved["cached_at"]) < _INSIGHTS_TTL:
            _INSIGHTS_CACHE["data"] = saved["data"]
            _INSIGHTS_CACHE["cached_at"] = saved["cached_at"]
            print(f"[teacher_insights] loaded cache from disk (age {int(_time.time() - saved['cached_at'])}s)")
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        pass


def _save_insights_cache():
    """Persist cache to disk so restarts don't expire it."""
    try:
        with open(_INSIGHTS_CACHE_FILE, "w") as f:
            json.dump({"data": _INSIGHTS_CACHE["data"], "cached_at": _INSIGHTS_CACHE["cached_at"]}, f)
    except Exception as e:
        print(f"[teacher_insights] failed to persist cache: {e}")


_load_insights_cache()


_ROSTER_FINE_ACCURACY = 0.7


def _build_roster(student_ids: set, flagged: list) -> list:
    """Every student in scope with a status, so a teacher sees the whole class, not only
    the students with recurring errors:
      needs_help    — the same mistake on the same topic at least twice (= has a diagnostic card)
      some_mistakes — not flagged, but under 70% correct
      doing_fine    — not flagged, 70%+ correct
      not_started   — no answers yet"""
    ids = sorted(student_ids)
    if not ids:
        return []
    names = {r["id"]: r.get("full_name") for r in _fetch_pages(
        lambda lo, hi: supabase.table("profiles").select("id, full_name").in_("id", ids).range(lo, hi).execute())}
    logs = _fetch_pages(lambda lo, hi: supabase.table("event_logs")
                        .select("student_id, is_correct, created_at").in_("student_id", ids)
                        .order("created_at", desc=True).range(lo, hi).execute())
    stats: dict = {sid: {"answered": 0, "correct": 0, "last_active": None} for sid in ids}
    for r in logs:
        st = stats.get(r["student_id"])
        if st is None:
            continue
        st["answered"] += 1
        st["correct"] += 1 if r.get("is_correct") else 0
        st["last_active"] = st["last_active"] or r.get("created_at")
    flagged_ids = {f["student_id"] for f in flagged}
    roster = []
    for sid in ids:
        st = stats[sid]
        acc = st["correct"] / st["answered"] if st["answered"] else None
        status = ("not_started" if not st["answered"] else "needs_help" if sid in flagged_ids
                  else "doing_fine" if acc >= _ROSTER_FINE_ACCURACY else "some_mistakes")
        roster.append({"student_id": sid, "student_name": names.get(sid) or None, "status": status,
                       "answered": st["answered"], "correct": st["correct"],
                       "accuracy": round(acc * 100) if acc is not None else None,
                       "last_active": st["last_active"]})
    return roster


async def _compute_insights(student_ids: Optional[set] = None, roster: bool = False) -> dict:
    """Build the full teacher_insights payload. Runs in a thread pool for blocking I/O.
    student_ids=None covers the whole platform; a set limits every figure to those students.
    roster=True adds every student in scope with a status (only for a bounded set)."""
    from collections import defaultdict
    scope = sorted(student_ids) if student_ids is not None else None

    def _scoped(q):
        return q.in_("student_id", scope) if scope is not None else q

    def _fetch_and_build():
        logs_res = _scoped(supabase.table("event_logs")\
            .select("student_id, topic, subject, is_correct, error_category, root_cause, intervention, created_at")\
            .eq("is_correct", False))\
            .order("created_at", desc=True)\
            .limit(10).execute()

        # Batch-fetch student names for all student_ids in the alerts
        student_names: dict = {}
        if logs_res.data:
            unique_ids = list({log["student_id"] for log in logs_res.data})
            try:
                prof_res = supabase.table("profiles")\
                    .select("id, full_name")\
                    .in_("id", unique_ids)\
                    .execute()
                student_names = {
                    row["id"]: row["full_name"]
                    for row in (prof_res.data or [])
                    if row.get("full_name")
                }
            except Exception:
                pass

        alerts = []
        if logs_res.data:
            for log in logs_res.data:
                sid = log["student_id"]
                alerts.append({
                    "student_id": sid,
                    "student_name": student_names.get(sid) or None,
                    "topic": log["topic"],
                    "subject": log.get("subject") or "",
                    "category": log["error_category"],
                    "observation": log["root_cause"],
                    "action": log["intervention"],
                    "time": log["created_at"],
                })

        weakest_topic = None
        active_students = None
        class_average_mastery = None
        class_mastery = []
        try:
            mastery_res = _scoped(supabase.table("dskp_mastery")\
                .select("student_id, topic, mastery_level")).execute()
            if mastery_res.data:
                active_students = len({r["student_id"] for r in mastery_res.data})
                scores = [r["mastery_level"] for r in mastery_res.data]
                class_average_mastery = round(sum(scores) / len(scores) * 100)

                topic_totals: dict = defaultdict(list)
                for r in mastery_res.data:
                    topic_totals[r["topic"]].append(r["mastery_level"])
                topic_avgs = {t: sum(v) / len(v) for t, v in topic_totals.items()}
                weakest_topic = min(topic_avgs, key=topic_avgs.get)

                class_mastery = [
                    {"subject": topic, "mastery": round(avg * 100)}
                    for topic, avg in sorted(topic_avgs.items())
                ]
        except Exception as e:
            print(f"[teacher_insights] mastery stats failed: {e}")

        flagged_raw = _get_flagged_students(threshold=2, student_ids=scope)
        flagged_students = _generate_intervention_scripts(flagged_raw)
        misconception_clusters = _build_misconception_clusters(flagged_raw)

        narrative = _generate_teacher_narrative(
            class_mastery=class_mastery,
            alerts=alerts,
            active_students=active_students,
            class_average_mastery=class_average_mastery,
            weakest_topic=weakest_topic,
            flagged_count=len(flagged_students),
        )

        student_diagnostics = _build_student_diagnostics(flagged_students)
        result_roster = None
        if roster and student_ids is not None:
            try:
                result_roster = _build_roster(student_ids, flagged_raw)
            except Exception as e:
                print(f"[teacher_insights] roster failed: {e}")
        return {
            "roster": result_roster,
            "class_mastery": class_mastery,
            "recent_alerts": alerts,
            "active_students": active_students,
            "class_average_mastery": class_average_mastery,
            "weakest_topic": weakest_topic,
            "narrative": narrative,
            "flagged_students": flagged_students,
            "misconception_clusters": misconception_clusters,
            "student_diagnostics": student_diagnostics,
        }

    return await asyncio.to_thread(_fetch_and_build)


async def _refresh_insights_cache():
    """Refresh the insights cache under a lock so only one refresh runs at a time."""
    async with _insights_refresh_lock:
        try:
            print("[teacher_insights] refreshing cache...")
            data = await _compute_insights()
            await _record_triage_alerts(data)
            _INSIGHTS_CACHE["data"] = data
            _INSIGHTS_CACHE["cached_at"] = _time.time()
            _save_insights_cache()
            print("[teacher_insights] cache refreshed and persisted to disk")
        except Exception as e:
            print(f"[teacher_insights] background refresh failed: {e}")


_EMPTY_INSIGHTS = {
    "class_mastery": [], "recent_alerts": [], "active_students": 0,
    "class_average_mastery": None, "weakest_topic": None, "narrative": "",
    "flagged_students": [], "misconception_clusters": [], "student_diagnostics": [],
}
# Per-teacher caches: uid -> {"data", "cached_at", "ids"}. In memory only; the
# platform-wide cache (admins) is the one persisted to disk.
_SCOPED_INSIGHTS: dict = {}
_scoped_insights_locks: dict = {}


async def _record_triage_alerts(data: dict) -> None:
    """Remember when each (student, topic) was first flagged, for the alert-to-action KPI.
    Existing rows are left alone, so the time is the first refresh that saw the flag."""
    try:
        rows = {(f["student_id"], f["topic"]) for f in (data or {}).get("flagged_students") or []
                if f.get("student_id") and f.get("topic")}
        if rows:
            await asyncio.to_thread(lambda: supabase.table("triage_alerts").upsert(
                [{"student_id": a, "topic": b} for a, b in rows],
                on_conflict="student_id,topic", ignore_duplicates=True).execute())
    except Exception as e:
        print(f"[triage_alerts] record failed: {e}")


async def _refresh_scoped_insights(key: str, ids: set):
    lock = _scoped_insights_locks.setdefault(key, asyncio.Lock())
    async with lock:
        try:
            data = await _compute_insights(ids, roster=True)
            _SCOPED_INSIGHTS[key] = {"data": data, "cached_at": _time.time(), "ids": frozenset(ids)}
            await _record_triage_alerts(data)
        except Exception as e:
            print(f"[teacher_insights] scoped refresh failed for {key}: {e}")


async def _serve_insights(get_cache, refresh, background_tasks: BackgroundTasks, force_refresh: bool) -> dict:
    """Stale-while-revalidate over an insights cache entry (get_cache() returns it)."""
    cache = get_cache()
    cached_at = cache.get("cached_at")
    cache_stale = cached_at is None or (_time.time() - cached_at) > _INSIGHTS_TTL
    has_data = cache.get("data") is not None

    if force_refresh or cache_stale:
        if force_refresh:
            # Explicit refresh requested: block (user is waiting for fresh data). The
            # frontend also sends this after a "refreshing" stub for a class not yet computed.
            await refresh()
        elif not has_data:
            # First ever load: kick off refresh in background and return loading stub
            background_tasks.add_task(refresh)
        else:
            # Stale but has data: serve immediately, refresh behind the scenes
            background_tasks.add_task(refresh)

    cache = get_cache()
    cached_at = cache.get("cached_at")
    age_seconds = int(_time.time() - cached_at) if cached_at else None
    is_refreshing = (cache_stale and not force_refresh) or cache.get("data") is None
    return {
        **(cache.get("data") or {}),
        "cached_at": cached_at,
        "cache_age_seconds": age_seconds,
        "refreshing": is_refreshing,
    }


async def _classroom_member_ids(classroom_id: str) -> set:
    mem = await asyncio.to_thread(lambda: _fetch_pages(
        lambda lo, hi: supabase.table("classroom_members").select("student_id")
            .eq("classroom_id", classroom_id).range(lo, hi).execute()))
    return {m["student_id"] for m in mem}


async def _insights_for(uid: str, background_tasks: BackgroundTasks, force_refresh: bool,
                        classroom_id: Optional[str] = None) -> dict:
    role = await _role_of(uid)
    if role in ("admin", "teacher") and classroom_id:
        cls = await asyncio.to_thread(
            lambda: supabase.table("classrooms").select("teacher_id").eq("id", classroom_id).limit(1).execute())
        if not cls.data:
            raise HTTPException(404, "Class not found")
        if role != "admin" and cls.data[0].get("teacher_id") != uid:
            raise HTTPException(403, "That class is not yours.")
        ids = await _classroom_member_ids(classroom_id)
        key = f"{uid}:{classroom_id}"
    elif role == "admin":
        return await _serve_insights(lambda: _INSIGHTS_CACHE, _refresh_insights_cache, background_tasks, force_refresh)
    elif role == "teacher":
        ids = await _teacher_student_ids(uid) or set()
        key = uid
    else:
        ids = None
    if ids is not None:
        if not ids:
            return {**_EMPTY_INSIGHTS, "roster": [], "cached_at": None, "cache_age_seconds": None, "refreshing": False}
        entry = _SCOPED_INSIGHTS.get(key)
        if not entry or entry["ids"] != frozenset(ids):
            # First load, or the roster changed: never serve figures for other students.
            _SCOPED_INSIGHTS[key] = {"data": None, "cached_at": None, "ids": frozenset(ids)}
        # partial (not lambda) so Starlette awaits it as a coroutine background task
        return await _serve_insights(lambda: _SCOPED_INSIGHTS[key],
                                     functools.partial(_refresh_scoped_insights, key, ids),
                                     background_tasks, force_refresh)
    # Students: only their own alerts and flags, never the class picture.
    logs = await asyncio.to_thread(
        lambda: supabase.table("event_logs")
            .select("student_id, topic, subject, error_category, root_cause, intervention, created_at")
            .eq("student_id", uid).eq("is_correct", False)
            .order("created_at", desc=True).limit(10).execute()
    )
    alerts = [{
        "student_id": uid, "student_name": None, "topic": r["topic"], "subject": r.get("subject") or "",
        "category": r.get("error_category"), "observation": r.get("root_cause"),
        "action": r.get("intervention"), "time": r["created_at"],
    } for r in (logs.data or [])]
    own = lambda key: [r for r in ((_INSIGHTS_CACHE.get("data") or {}).get(key) or []) if r.get("student_id") == uid]
    return {**_EMPTY_INSIGHTS, "recent_alerts": alerts, "flagged_students": own("flagged_students"),
            "student_diagnostics": own("student_diagnostics"),
            "cached_at": None, "cache_age_seconds": None, "refreshing": False}


@app.get("/teacher_insights")
async def get_teacher_insights(background_tasks: BackgroundTasks, force_refresh: bool = False,
                               classroom_id: Optional[str] = None,
                               authorization: Optional[str] = Header(default=None)):
    """Class insights for the caller: admins get the whole platform, teachers their own
    classes' students, students only their own alerts/flags. classroom_id (a teacher's own
    class, or any class for an admin) limits everything to that class and adds its roster."""
    uid = await _bearer_uid(authorization)
    return await _insights_for(uid, background_tasks, force_refresh, classroom_id)


@app.get("/teacher/insight_classes")
async def get_insight_classes(authorization: Optional[str] = Header(default=None)):
    """Classes the caller can pick on the Insights tab: a teacher's own, or every class for an admin."""
    uid = await _bearer_uid(authorization)
    role = await _role_of(uid)
    if role not in ("admin", "teacher"):
        raise HTTPException(403, "Teacher access required")

    def _load():
        q = supabase.table("classrooms").select("id, name, teacher_id, created_at")
        if role != "admin":
            q = q.eq("teacher_id", uid)
        classes = q.order("created_at", desc=True).execute().data or []
        if not classes:
            return []
        cids = [c["id"] for c in classes]
        members = _fetch_pages(lambda lo, hi: supabase.table("classroom_members")
                               .select("classroom_id").in_("classroom_id", cids).range(lo, hi).execute())
        counts: dict = {}
        for m in members:
            counts[m["classroom_id"]] = counts.get(m["classroom_id"], 0) + 1
        tids = list({c["teacher_id"] for c in classes if c.get("teacher_id")})
        tnames = {p["id"]: p.get("full_name") for p in (supabase.table("profiles")
                  .select("id, full_name").in_("id", tids).execute().data or [])} if tids else {}
        return [{"id": c["id"], "name": c.get("name") or "Untitled class", "member_count": counts.get(c["id"], 0),
                 "teacher_name": tnames.get(c.get("teacher_id")), "is_mine": c.get("teacher_id") == uid}
                for c in classes]

    return {"role": role, "classes": await asyncio.to_thread(_load)}


@app.get("/teacher_insights/flagged")
async def get_flagged_students_endpoint(background_tasks: BackgroundTasks, threshold: int = 2,
                                        teacher_uid: str = Depends(_teacher_auth)):
    """Flagged students with AI intervention scripts — served from the caller's insights cache."""
    data = await _insights_for(teacher_uid, background_tasks, False)
    flagged = data.get("flagged_students") or []
    return {
        "flagged_students": flagged,
        "misconception_clusters": data.get("misconception_clusters") or [],
        "total_flagged": len(flagged),
        "from_cache": True,
    }

@app.get("/suggest_topic/{student_id}")
async def suggest_topic(student_id: str, background_tasks: BackgroundTasks = None):
    """
    Returns the best next subject+topic for a student.
    Priority order:
      1. Highest-priority active remediation_plan row (AI-generated, error-informed)
      2. Lowest mastery score among started topics
      3. Random unstarted topic
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id

    # 1. Check AI remediation plan
    try:
        plan_item = get_top_suggestion(safe_id)
        if plan_item:
            mastery_res = supabase.table("dskp_mastery")\
                .select("mastery_level")\
                .eq("student_id", safe_id)\
                .eq("topic", plan_item["topic"])\
                .execute()
            mastery_score = mastery_res.data[0]["mastery_level"] if mastery_res.data else 0.0
            return {
                "subject": plan_item["subject"],
                "topic": plan_item["topic"],
                "mastery_score": mastery_score,
                "reason": "remediation_plan",
                "priority_score": plan_item.get("priority_score"),
                "why": plan_item.get("reason"),
                "suggested_intervention": plan_item.get("suggested_intervention"),
            }
    except Exception as e:
        print(f"[suggest_topic] remediation plan lookup failed (non-fatal): {e}")

    # 2. Fall back: lowest mastery score
    mastery_res = supabase.table("dskp_mastery")\
        .select("topic, curriculum_tag, mastery_level")\
        .eq("student_id", safe_id)\
        .order("mastery_level", desc=False)\
        .execute()

    started: set[str] = set()
    if mastery_res.data:
        started = {row["topic"] for row in mastery_res.data}
        for row in mastery_res.data:
            if row["mastery_level"] < 0.9:
                return {
                    "subject": row["curriculum_tag"],
                    "topic": row["topic"],
                    "mastery_score": row["mastery_level"],
                    "reason": "lowest_mastery",
                    "priority_score": None,
                    "why": None,
                    "suggested_intervention": None,
                }

    # 3. Random unstarted topic
    all_entries = [
        {"subject": subj, "topic": topic}
        for subj, topics in KSSM_TOPICS.items()
        for topic in topics
        if topic not in started
    ]

    if not all_entries:
        all_entries = [
            {"subject": subj, "topic": topic}
            for subj, topics in KSSM_TOPICS.items()
            for topic in topics
        ]

    pick = random.choice(all_entries)
    return {
        "subject": pick["subject"],
        "topic": pick["topic"],
        "mastery_score": 0.0,
        "reason": "unstarted",
        "priority_score": None,
        "why": None,
        "suggested_intervention": None,
    }


@app.post("/remediation_plan/{student_id}")
async def trigger_remediation_plan(student_id: str, background_tasks: BackgroundTasks):
    """
    Manually trigger remediation plan generation for a student.
    Returns immediately; plan generation runs in the background.
    The updated plan will be reflected on the next /suggest_topic call.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    background_tasks.add_task(plan_for_student, safe_id, 30)
    return {"status": "queued", "student_id": safe_id}


# ---------------------------------------------------------------------------
# Teacher-assigned tasks
# ---------------------------------------------------------------------------

_TASK_GEN_PROMPT = """You are an expert Malaysian secondary school teacher assistant (KSSM/KSSR).
A student has been struggling with the topic below. Generate a short, personalised task for them.

Student weak topic: {topic} ({subject})
Error patterns: {error_categories}
Root causes diagnosed: {root_causes}
Current mastery: {mastery_pct}%
AI-suggested intervention: {suggested_intervention}

Language: {language_instruction}

Return ONLY a JSON object:
{{
  "task_type": "quiz" | "lesson" | "practice",
  "instructions": "<2-4 sentence personalised task description written directly to the student — warm, encouraging tone. Tell them exactly what to focus on and why.>",
  "teacher_tip": "<1 sentence tip for the teacher on how to follow up>"
}}

Choose task_type:
- "lesson"   if mastery < 30% (student needs to re-learn the concept first)
- "quiz"     if mastery 30–70% (student needs guided practice)
- "practice" if mastery > 70% but error pattern is persistent (student needs targeted drilling)
"""


class GenerateTaskRequest(BaseModel):
    student_id: str
    topic: str
    subject: str


class AssignTaskRequest(BaseModel):
    student_id: str
    subject: str
    topic: str
    task_type: str          # 'quiz' | 'lesson' | 'practice'
    instructions: str
    teacher_note: str = ""
    error_context: list = []
    priority_score: float = 0.5
    lesson_id: Optional[str] = None   # deck the student opens (task_type='lesson')
    quiz_id: Optional[str] = None     # quiz artifact backing a quiz/practice task


# ── Support tasks from cached work ────────────────────────────────────────────
# An AI Task is built from questions already in the cache (topic_anchors: anchor +
# question_bank, each with its object lesson), then adapted by the AI to the student:
# a hint per question aimed at their recurring mistake, the object lesson reworded
# for their support plan, and (if "simpler wording" is on) a plainer question stem.
# Options and the correct answer are never touched, so marking stays exact.
_SUPPORT_TASK_SIZE = 5
_LANG_ALIASES = {
    "en": "English", "english": "English",
    "ms": "Bahasa Melayu", "bm": "Bahasa Melayu", "bahasa melayu": "Bahasa Melayu", "malay": "Bahasa Melayu",
    "zh": "Bahasa Cina", "bahasa cina": "Bahasa Cina", "chinese": "Bahasa Cina", "mandarin": "Bahasa Cina",
}
_SUPPORT_LABELS = {
    "simplified_language": "Simpler wording",
    "worked_example_first": "Worked example first",
    "read_aloud": "Read aloud",
    "skip_timed_games": "Skip timed games",
    "break_reminders": "Break reminders",
}


def _norm_lang(lang: Optional[str]) -> str:
    return _LANG_ALIASES.get((lang or "").strip().lower(), (lang or "English").strip() or "English")


def _option_key_text(q: dict) -> str:
    """correct_answer as option text (older rows store a bare letter)."""
    opts, key = q.get("options") or [], str(q.get("correct_answer") or "")
    if len(key) == 1 and key.upper() in "ABCDEF" and ord(key.upper()) - 65 < len(opts):
        return str(opts[ord(key.upper()) - 65])
    return key


def _cached_task_questions(topic: str, subject: str, language: str, mastery: float,
                           limit: int = _SUPPORT_TASK_SIZE) -> tuple[list, str]:
    """Usable cached MCQs for the topic (student's language first, those with an object
    lesson first, easier first when mastery is low) + the topic's cached worked example."""
    rows = supabase.table("topic_anchors")\
        .select("subject, language, form_level, anchor_question, question_bank, worked_example")\
        .eq("topic", topic).execute().data or []
    same_subject = [r for r in rows if not r.get("subject") or r.get("subject") == subject]
    rows = same_subject or rows
    want = _norm_lang(language)
    rows.sort(key=lambda r: _norm_lang(r.get("language")) != want)
    pool, seen, worked = [], set(), ""
    for r in rows:
        if _norm_lang(r.get("language")) != want and pool:
            break  # only fall back to another language when the student's has none
        if not worked and r.get("worked_example"):
            worked = str(r["worked_example"]).strip()
        for q in [r.get("anchor_question")] + list(r.get("question_bank") or []):
            if not isinstance(q, dict) or not _usable_draft(q, "mcq"):
                continue
            text = str(q["question"]).strip().lower()
            if text in seen or _option_key_text(q) not in [str(o) for o in q["options"]]:
                continue  # duplicate, or an answer key that matches no option (unmarkable)
            seen.add(text)
            pool.append(q)
    kb = {k: i for i, k in enumerate(KBAT_SEQUENCE)}
    easy_first = mastery < 0.5
    pool.sort(key=lambda q: (not q.get("object_lesson"),
                             kb.get(q.get("kbat_level"), 1) if easy_first else 0))
    return pool[:limit], worked


def _pick_weakest_topic(student_id: str, subject: str) -> Optional[str]:
    """The student's weakest topic in this subject: lowest mastery, then most wrong answers,
    preferring topics with cached questions. None when they have no answers in it."""
    logs = _fetch_pages(lambda lo, hi: supabase.table("event_logs").select("topic, subject, is_correct")
                        .eq("student_id", student_id).range(lo, hi).execute())
    subj = (subject or "").strip().lower()
    in_subject = [r for r in logs if r.get("topic") and (not subj or (r.get("subject") or "").strip().lower() == subj)]
    if not in_subject:
        return None
    wrong: dict = {}
    for r in in_subject:
        wrong[r["topic"]] = wrong.get(r["topic"], 0) + (0 if r.get("is_correct") else 1)
    topics = list(wrong)
    mastery = {r["topic"]: r.get("mastery_level") or 0.0 for r in (supabase.table("dskp_mastery")
               .select("topic, mastery_level").eq("student_id", student_id).in_("topic", topics).execute().data or [])}
    cached = {r["topic"] for r in (supabase.table("topic_anchors").select("topic").in_("topic", topics).execute().data or [])}
    return min(topics, key=lambda t: (t not in cached, mastery.get(t, 0.0), -wrong[t]))


_SUPPORT_TASK_PROMPT = """You are a supportive Malaysian KSSM teacher adapting ready-made practice questions for ONE student.

Topic: {topic} ({subject})
Student's current mastery: {mastery_pct}%
Their recurring mistakes on this topic: {mistakes}
Support plan for this student: {supports}

Questions (do NOT change the answer options or which answer is correct):
{items}

For each question write:
- "hint": one short nudge (max 25 words) aimed at the student's recurring mistake. Never state or point to the correct option.
- "object_lesson": the given object lesson rewritten for this student (keep the same everyday object and idea; shorter, warmer, plainer words if the support plan asks for it). If none was given, write a 2-sentence everyday-object analogy for the concept.
{rewrite_rule}

Also write:
- "instructions": 2-3 warm sentences to the student explaining what this practice set is for.
- "teacher_tip": 1 sentence for the teacher on how to follow up.

{language_instruction}

Return ONLY JSON:
{{"instructions": "...", "teacher_tip": "...", "items": [{{"n": 1, "hint": "...", "object_lesson": "..."{question_field}}}]}}"""


def _adapt_cached_questions(questions: list, topic: str, subject: str, mastery: float,
                            mistakes: list, accommodations: dict, language: str) -> dict:
    """One LLM call adding per-question support. Returns {"instructions", "teacher_tip",
    "questions", "adapted"}; on any AI failure the cached questions go out unchanged."""
    simplify = bool(accommodations.get("simplified_language"))
    supports = [label for key, label in _SUPPORT_LABELS.items() if accommodations.get(key)]
    items = "\n".join(
        f"{i + 1}. Q: {q['question']}\n   Options: {' | '.join(str(o) for o in q['options'][:4])}\n"
        f"   Object lesson: {q.get('object_lesson') or '(none)'}"
        for i, q in enumerate(questions))
    prompt = _SUPPORT_TASK_PROMPT.format(
        topic=topic, subject=subject, mastery_pct=round(mastery * 100),
        mistakes="; ".join(mistakes) or "none recorded yet (give general scaffolding)",
        supports=", ".join(supports) or "no special supports",
        items=items,
        rewrite_rule=('- "question": the question stem reworded in plainer, shorter language with the SAME meaning, '
                      'so every option still fits it.' if simplify else ""),
        question_field=', "question": "..."' if simplify else "",
        language_instruction=_lang_config(language)["instruction"],
    )
    out = [dict(q) for q in questions]
    try:
        resp = call_llm(prompt, want_json=True, temperature=0.4, max_tokens=2000)
        try:
            data = json.loads(resp.text)
        except json.JSONDecodeError:
            data = json.loads(_extract_json_payload(resp.text))
        if isinstance(data, list):
            data = data[0] if data else {}
        by_n = {int(it.get("n")): it for it in (data.get("items") or [])
                if isinstance(it, dict) and str(it.get("n", "")).isdigit()}
    except Exception as e:
        log_error(e, "support_task_adapt")
        return {"instructions": "", "teacher_tip": "", "questions": out, "adapted": False}
    adapted_any = False
    for i, q in enumerate(out):
        it = by_n.get(i + 1) or {}
        key = _option_key_text(q).strip().lower()
        hint = str(it.get("hint") or "").strip()
        if hint and not (len(key) > 3 and key in hint.lower()):  # a hint must not give the answer away
            q["support_hint"] = hint
            adapted_any = True
        lesson = str(it.get("object_lesson") or "").strip()
        if lesson:
            q["object_lesson"] = lesson
            adapted_any = True
        stem = str(it.get("question") or "").strip()
        if simplify and stem and len(stem) <= 3 * len(q["question"]) + 40:
            q["original_question"] = q["question"]
            q["question"] = stem
            adapted_any = True
    return {"instructions": str(data.get("instructions") or "").strip(),
            "teacher_tip": str(data.get("teacher_tip") or "").strip(),
            "questions": out, "adapted": adapted_any}


@app.post("/teacher/generate_task")
async def teacher_generate_task(req: GenerateTaskRequest, teacher_uid: str = Depends(_teacher_auth)):
    """
    Given a student + topic, pull their remediation plan data and use the LLM
    to produce a personalised task recommendation.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    await _require_owns_student(teacher_uid, safe_id)
    if not (req.topic or "").strip():
        # "Topic (optional): AI picks weakest" in the AI Task dialog.
        picked = await asyncio.to_thread(_pick_weakest_topic, safe_id, req.subject)
        if not picked:
            raise HTTPException(status_code=422, detail=f"This student has no answers in {req.subject or 'this subject'} yet, so there's no weakest topic to pick. Type a topic instead.")
        req.topic = picked

    # Pull remediation plan for this student+topic
    plan_res = supabase.table("remediation_plans")\
        .select("*")\
        .eq("student_id", safe_id)\
        .eq("topic", req.topic)\
        .limit(1).execute()

    plan = plan_res.data[0] if plan_res.data else {}

    # Also pull current mastery
    mastery_res = supabase.table("dskp_mastery")\
        .select("mastery_level")\
        .eq("student_id", safe_id)\
        .eq("topic", req.topic)\
        .limit(1).execute()
    mastery = mastery_res.data[0]["mastery_level"] if mastery_res.data else 0.0

    # Match the student's actual session language instead of letting the LLM guess.
    session_res = supabase.table("quiz_sessions")\
        .select("language")\
        .eq("student_id", safe_id)\
        .eq("topic", req.topic)\
        .order("created_at", desc=True)\
        .limit(1).execute()
    student_language = session_res.data[0]["language"] if session_res.data else "English"
    language_instruction = _lang_config(student_language or "English")["instruction"]

    # Preferred: cached questions + object lessons for this topic, adapted by the AI.
    accommodations = (await asyncio.to_thread(_load_accommodation_context, safe_id))["accommodations"]
    wrong = await asyncio.to_thread(
        lambda: supabase.table("event_logs").select("error_category, root_cause")
            .eq("student_id", safe_id).eq("topic", req.topic).eq("is_correct", False)
            .order("created_at", desc=True).limit(8).execute()
    )
    mistakes: list = []
    for r in (wrong.data or []):
        m = ": ".join(x for x in (r.get("error_category"), r.get("root_cause")) if x and x not in ("None", "none"))
        if m and m not in mistakes:
            mistakes.append(m)
    mistakes = mistakes[:5] or [c for c in (plan.get("root_causes") or []) if c][:5]
    cached, worked = await asyncio.to_thread(
        _cached_task_questions, req.topic, req.subject, student_language or "English", mastery)
    if cached:
        adapted = await asyncio.to_thread(
            _adapt_cached_questions, cached, req.topic, req.subject, mastery, mistakes,
            accommodations, student_language or "English")
        questions = adapted["questions"]
        if accommodations.get("worked_example_first") and worked:
            questions[0]["worked_example"] = worked
        quiz_row = await asyncio.to_thread(lambda: supabase.table("quizzes").insert({
            "topic": req.topic, "questions_jsonb": questions, "difficulty_level": "medium",
            "question_type": "mcq", "num_questions": len(questions),
            "language": _norm_lang(student_language), "owner_id": teacher_uid,
        }).execute())
        quiz_id = quiz_row.data[0]["id"] if quiz_row.data else None
        supports = [label for key, label in _SUPPORT_LABELS.items() if accommodations.get(key)]
        return {
            "student_id": safe_id, "topic": req.topic, "subject": req.subject,
            "task_type": "quiz", "quiz_id": quiz_id, "source": "cached",
            "ai_adapted": adapted["adapted"],
            "instructions": adapted["instructions"] or (
                f"Practise {len(questions)} questions on {req.topic}. Read the object lesson first, "
                "and tap 'Need a hint?' if you get stuck."),
            "teacher_tip": adapted["teacher_tip"],
            "supports_applied": supports,
            "mistakes_targeted": mistakes,
            "questions": [{
                "question": q["question"], "original_question": q.get("original_question"),
                "options": q["options"][:4], "correct_answer": _option_key_text(q),
                "object_lesson": q.get("object_lesson") or "", "support_hint": q.get("support_hint") or "",
                "kbat_level": q.get("kbat_level"), "has_worked_example": bool(q.get("worked_example")),
            } for q in questions],
            "error_context": plan.get("error_categories") or [],
            "priority_score": plan.get("priority_score", mastery),
            "current_mastery": round(mastery * 100),
        }

    # No cached questions for this topic yet: a text-only task written by the AI.
    prompt = _TASK_GEN_PROMPT.format(
        topic=req.topic,
        subject=req.subject,
        error_categories=", ".join(plan.get("error_categories") or []) or "not yet recorded",
        root_causes=", ".join(plan.get("root_causes") or []) or "not yet recorded",
        mastery_pct=round(mastery * 100),
        suggested_intervention=plan.get("suggested_intervention") or "review core concepts",
        language_instruction=language_instruction,
    )

    try:
        # Offload the blocking LLM call to a thread — otherwise it stalls the
        # single-worker event loop for the whole generation, freezing every
        # other request (e.g. the teacher dashboard's 10s /teacher_insights
        # poll) so the page appears to "not load". Mirrors generate_differentiated_plan.
        resp = await asyncio.to_thread(
            lambda: call_llm(prompt, want_json=True, temperature=0.3, max_tokens=500)
        )
        data = json.loads(resp.text)
        if isinstance(data, list):
            data = data[0]
        if not isinstance(data, dict) or not str(data.get("instructions") or "").strip():
            raise ValueError("no instructions in the AI reply")
    except Exception as e:
        # A 200 with only {"error"} rendered as an empty task card on the dashboard.
        log_error(e, "teacher_generate_task")
        raise HTTPException(status_code=502, detail="The AI couldn't write a task just now. Please try again.")

    return {
        "student_id": safe_id,
        "topic": req.topic,
        "subject": req.subject,
        "source": "ai_text",
        "quiz_id": None,
        "task_type": data.get("task_type", "quiz"),
        "instructions": data.get("instructions", ""),
        "teacher_tip": data.get("teacher_tip", ""),
        "error_context": plan.get("error_categories") or [],
        "priority_score": plan.get("priority_score", mastery),
        "current_mastery": round(mastery * 100),
    }


@app.post("/teacher/assign_task")
async def teacher_assign_task(req: AssignTaskRequest, teacher_uid: str = Depends(_teacher_auth)):
    """Save an assigned task to the DB. Returns the new task id."""
    safe_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    await _require_owns_student(teacher_uid, safe_id)

    row = {
        "student_id": safe_id,
        "subject": req.subject,
        "topic": req.topic,
        "task_type": req.task_type,
        "instructions": req.instructions,
        "teacher_note": req.teacher_note,
        "error_context": req.error_context,
        "priority_score": req.priority_score,
        "status": "pending",
    }
    if req.lesson_id:
        row["lesson_id"] = req.lesson_id
    if req.quiz_id:
        row["quiz_id"] = req.quiz_id
    res = supabase.table("assigned_tasks").insert(row).execute()
    task_id = res.data[0]["id"] if res.data else None
    return {"status": "assigned", "task_id": task_id}


class DifferentiatedPlanRequest(BaseModel):
    error_category: str
    topics_affected: list = []
    student_diagnostics: list = []  # list of StudentDiagnostic dicts from teacher_insights


@app.post("/teacher/generate_differentiated_plan")
async def generate_differentiated_plan(req: DifferentiatedPlanRequest,
                                       teacher_uid: str = Depends(_teacher_auth)):
    """
    One-click differentiated instruction: groups flagged students into
    Support / Core / Extension tiers, generates tier-specific task plans via LLM,
    and bulk-assigns tasks to every student in the cluster.
    """
    error_category = req.error_category
    topics_affected = req.topics_affected
    # The body comes from the client; never bulk-assign to students outside the caller's classes.
    own_ids = await _teacher_student_ids(teacher_uid)
    student_diagnostics = [
        s for s in req.student_diagnostics
        if own_ids is None or s.get("student_id") in own_ids
    ]
    if not student_diagnostics:
        raise HTTPException(status_code=400, detail="None of these students are in your classes.")

    # Filter to students relevant to this cluster
    relevant = [
        s for s in student_diagnostics
        if s.get("dominant_error") == error_category
        or any(t.get("error_category") == error_category for t in (s.get("topics") or []))
    ]
    if not relevant:
        relevant = student_diagnostics

    relevant.sort(key=lambda x: x.get("total_errors", 0), reverse=True)
    n = len(relevant)
    third = max(1, n // 3)
    support_students = relevant[:third]
    core_students = relevant[third: third * 2]
    extension_students = relevant[third * 2:]

    topic_str = ", ".join(topics_affected[:3]) if topics_affected else error_category
    top_topic = topics_affected[0] if topics_affected else error_category

    prompt = f"""You are a Malaysian secondary school curriculum expert (KSSM) designing differentiated instruction.

Students share a recurring error: "{error_category}"
Affected topics: {topic_str}

Create differentiated tasks for 3 learning groups. Return ONLY a JSON object (no markdown, no explanation):
{{
  "support": {{
    "activity_suggestion": "One sentence — what this group does together in class (e.g. teacher-led whiteboard session)",
    "task_type": "lesson",
    "instructions": "2-3 sentences — specific task with scaffolding. Mention a concrete strategy.",
    "teacher_tip": "One actionable tip for handling this group."
  }},
  "core": {{
    "activity_suggestion": "One sentence — structured guided activity",
    "task_type": "quiz",
    "instructions": "2-3 sentences — practice with a collaborative element.",
    "teacher_tip": "One actionable tip."
  }},
  "extension": {{
    "activity_suggestion": "One sentence — higher-order / creative challenge",
    "task_type": "practice",
    "instructions": "2-3 sentences — application task that deepens and extends.",
    "teacher_tip": "One actionable tip for stretching this group."
  }}
}}"""

    try:
        resp = await asyncio.to_thread(lambda: call_llm(prompt, want_json=True, temperature=0.4, max_tokens=600))
        plan = json.loads(resp.text)
        if isinstance(plan, list):
            plan = plan[0]
    except Exception as e:
        print(f"[diff_plan] LLM failed: {e}")
        plan = {
            "support": {
                "activity_suggestion": "Teacher-led small group session with step-by-step worked examples",
                "task_type": "lesson",
                "instructions": f"Re-teach {top_topic} using concrete examples with visual aids. Students complete 3 guided questions alongside the teacher before attempting independently.",
                "teacher_tip": "Pause after each example — ask students to predict the next step before showing it.",
            },
            "core": {
                "activity_suggestion": "Structured pair practice — solve then explain to your partner",
                "task_type": "quiz",
                "instructions": f"Complete a 5-question practice set on {top_topic}. After each answer write one sentence justifying your reasoning. Compare answers with your partner.",
                "teacher_tip": "Listen to how students explain — misconceptions are often revealed in verbal reasoning, not just written answers.",
            },
            "extension": {
                "activity_suggestion": "Independent application task followed by a peer teach-back",
                "task_type": "practice",
                "instructions": f"Solve 2 real-world application problems on {top_topic}. Prepare a 2-minute explanation of your solution method to teach a classmate who is still struggling.",
                "teacher_tip": "Challenge them to find an alternative solution method or create their own example problem.",
            },
        }

    groups = []
    assigned_count = 0
    tier_configs = [
        ("support", "Support Group", support_students, 0.9),
        ("core", "Core Group", core_students, 0.65),
        ("extension", "Extension Group", extension_students, 0.4),
    ]

    for tier_key, tier_name, students, priority in tier_configs:
        tier_plan = plan.get(tier_key, {})
        student_ids = [s["student_id"] for s in students if s.get("student_id")]
        subject = (students[0].get("topics") or [{}])[0].get("subject", "") if students else ""

        groups.append({
            "name": tier_name,
            "tier": tier_key,
            "student_ids": student_ids,
            "student_count": len(student_ids),
            "activity_suggestion": tier_plan.get("activity_suggestion", ""),
            "task_type": tier_plan.get("task_type", "practice"),
            "instructions": tier_plan.get("instructions", ""),
            "teacher_tip": tier_plan.get("teacher_tip", ""),
        })

        for sid in student_ids:
            try:
                row = {
                    "student_id": sid,
                    "subject": subject,
                    "topic": top_topic,
                    "task_type": tier_plan.get("task_type", "practice"),
                    "instructions": tier_plan.get("instructions", ""),
                    "teacher_note": f"[{tier_name}] {tier_plan.get('teacher_tip', '')}",
                    "error_context": [error_category],
                    "priority_score": priority,
                    "status": "pending",
                }
                await asyncio.to_thread(
                    lambda r=row: supabase.table("assigned_tasks").insert(r).execute()
                )
                assigned_count += 1
            except Exception as e:
                print(f"[diff_plan] Failed to assign for {sid}: {e}")

    return {
        "error_category": error_category,
        "groups": groups,
        "tasks_assigned": assigned_count,
    }


class TeacherChatRequest(BaseModel):
    message: str
    thread_id: Optional[str] = None


@app.post("/teacher/chat")
async def teacher_chat(req: TeacherChatRequest, teacher_uid: str = Depends(_teacher_auth)):
    """AI controller for the teacher dashboard: one chat message is orchestrated into
    reads (weak topics), generation (slides/questions) and actions (assign tasks).
    The caller comes from the bearer token and only sees their own classes.
    Offloaded to a thread — the planner loop makes several blocking LLM/DB calls."""
    if not (req.message or "").strip():
        raise HTTPException(status_code=400, detail="message is required.")
    result = await asyncio.to_thread(
        run_teacher_chat,
        req.message,
        teacher_uid,
        req.thread_id or "00000000-0000-0000-0000-000000000001",
        await _is_admin(teacher_uid),
    )
    return result


class AssignConfirmRequest(BaseModel):
    message_id: str
    artifact_index: int = 0
    classroom_ids: list[str] = []
    cancel: bool = False


@app.post("/teacher/chat/assign_confirm")
async def teacher_chat_assign_confirm(req: AssignConfirmRequest,
                                      teacher_uid: str = Depends(_teacher_auth)):
    """Confirm (for the chosen classes) or cancel an assignment the AI controller proposed."""
    result = await asyncio.to_thread(
        confirm_assignment, teacher_uid, await _is_admin(teacher_uid),
        req.message_id, req.artifact_index, req.classroom_ids, req.cancel,
    )
    if result.get("error"):
        raise HTTPException(status_code=result.get("status_code", 400), detail=result["error"])
    return result


@app.get("/teacher/chat/history")
async def teacher_chat_history(thread_id: Optional[str] = None,
                               teacher_uid: str = Depends(_teacher_auth)):
    thr = thread_id or "00000000-0000-0000-0000-000000000001"
    return {"messages": get_teacher_history(teacher_uid, thr, limit=50)}


# --- AI Controller personalization (agents/teacher_memory.py) ----------------

class TeacherAiProfileUpdate(BaseModel):
    subjects: Optional[list[str]] = None
    form_levels: Optional[list[int]] = None
    preferred_language: Optional[str] = None
    teaching_style: Optional[str] = None
    add_fact: Optional[str] = None
    remove_fact_index: Optional[int] = None


@app.get("/teacher/ai_profile")
async def teacher_ai_profile(teacher_uid: str = Depends(_teacher_auth)):
    """What the AI Controller knows about the caller: profile, learned facts, uploaded
    materials and the personalization readiness score."""
    profile, materials, ready = await asyncio.gather(
        asyncio.to_thread(teacher_memory.get_profile, teacher_uid, True),
        asyncio.to_thread(teacher_memory.list_materials, teacher_uid),
        asyncio.to_thread(teacher_memory.readiness, teacher_uid),
    )
    return {"profile": profile, "materials": materials, "readiness": ready}


@app.put("/teacher/ai_profile")
async def teacher_ai_profile_update(req: TeacherAiProfileUpdate, teacher_uid: str = Depends(_teacher_auth)):
    def apply():
        teacher_memory.update_profile(teacher_uid, req.subjects, req.form_levels,
                                      req.preferred_language, req.teaching_style)
        if req.add_fact and req.add_fact.strip():
            teacher_memory.add_fact(teacher_uid, req.add_fact, source="explicit")
        if req.remove_fact_index is not None:
            teacher_memory.remove_fact(teacher_uid, req.remove_fact_index)
        return teacher_memory.get_profile(teacher_uid, fresh=True)
    return {"profile": await asyncio.to_thread(apply)}


MAX_MATERIAL_BYTES = 15 * 1024 * 1024


@app.post("/teacher/materials")
async def teacher_upload_materials(files: list[UploadFile] = File(...),
                                   subject: Optional[str] = Form(default=None),
                                   teacher_uid: str = Depends(_teacher_auth)):
    """Add files (PDF / DOCX / TXT / image) to the caller's private AI library: text is
    extracted, chunked and embedded so the AI Controller can search and ground in it."""
    saved, failed = [], []
    for f in files[:10]:
        name = f.filename or "upload"
        data = await f.read()
        if len(data) > MAX_MATERIAL_BYTES:
            failed.append({"filename": name, "error": "File is larger than 15 MB."})
            continue
        try:
            extracted = await asyncio.to_thread(extract_document, data, name, f.content_type)
            mat = await asyncio.to_thread(teacher_memory.add_material, teacher_uid, name,
                                          extracted.get("raw_text") or "", subject,
                                          extracted.get("topic_hint"))
            (failed if mat.get("error") else saved).append(
                {"filename": name, **mat})
        except Exception as e:
            print(f"[materials] {name} failed: {e}")
            failed.append({"filename": name, "error": "Could not process this file."})
    if not saved and failed:
        raise HTTPException(status_code=422, detail="; ".join(f"{x['filename']}: {x['error']}" for x in failed))
    return {"saved": saved, "failed": failed}


@app.delete("/teacher/materials/{material_id}")
async def teacher_delete_material(material_id: str, teacher_uid: str = Depends(_teacher_auth)):
    if not await asyncio.to_thread(teacher_memory.delete_material, teacher_uid, material_id):
        raise HTTPException(status_code=404, detail="Material not found.")
    return {"deleted": material_id}


@app.get("/teacher/student/{student_id}/wrong_answers")
async def teacher_student_wrong_answers(student_id: str, limit: int = 20,
                                        teacher_uid: str = Depends(_teacher_auth)):
    """The questions a student got wrong, newest first, for the teacher to go through
    with them: question, options, their answer, the correct answer and the feedback.
    Only for students in the caller's classes (admins: anyone). Answers logged before
    the question columns existed come back with question_text null."""
    ids = await _teacher_student_ids(teacher_uid)
    if ids is not None and student_id not in ids:
        raise HTTPException(status_code=403, detail="Not one of your students.")
    res = await asyncio.to_thread(
        lambda: supabase.table("event_logs")
            .select("id,created_at,topic,subject,kbat_level,question_type,question_text,options_json,"
                    "correct_answer,student_answer,feedback_text,error_category,root_cause")
            .eq("student_id", student_id).eq("is_correct", False)
            .order("created_at", desc=True).limit(max(1, min(limit, 50))).execute()
    )
    return {"questions": res.data or []}


# ── Teacher review queue (KSTI champions programme) ─────────────────────────
_REVIEW_EDITABLE = ("question", "stimulus", "options", "correct_answer", "why_correct")


def _q_hash(q: dict) -> str:
    return hashlib.sha1(f"{q.get('question','')}\x1f{q.get('correct_answer','')}".encode()).hexdigest()[:16]


class ReviewQuestionRequest(BaseModel):
    anchor_id: str
    q_hash: str
    action: str  # approve | fix | reject
    reason: Optional[str] = Field(default=None, max_length=500)
    edits: Optional[Dict[str, object]] = None


@app.get("/teacher/review_queue")
async def teacher_review_queue(subject: Optional[str] = None, form_level: Optional[int] = None,
                               limit: int = 10, teacher_uid: str = Depends(_teacher_auth)):
    """A random sample of cached bank questions nobody has reviewed yet."""
    def _load():
        q = supabase.table("topic_anchors").select("id,subject,topic,form_level,language,question_bank") \
            .not_.is_("question_bank", "null")
        if subject:
            q = q.eq("subject", subject)
        if form_level:
            q = q.eq("form_level", form_level)
        return q.execute().data or []
    rows = await asyncio.to_thread(_load)
    pool = []
    for r in rows:
        bank = r.get("question_bank")
        if not isinstance(bank, list):
            continue
        for item in bank:
            if isinstance(item, dict) and item.get("question") and not item.get("review"):
                pool.append({"anchor_id": r["id"], "subject": r["subject"], "topic": r["topic"],
                             "form_level": r.get("form_level"), "language": r.get("language"),
                             "q_hash": _q_hash(item),
                             "item": {k: item.get(k) for k in ("question", "stimulus", "options", "correct_answer",
                                                               "why_correct", "question_type", "kbat_level")}})
    random.shuffle(pool)
    return {"remaining": len(pool), "items": pool[:max(1, min(limit, 25))]}


@app.post("/teacher/review_question")
async def teacher_review_question(req: ReviewQuestionRequest, teacher_uid: str = Depends(_teacher_auth)):
    """Approve, fix or reject one cached question. Rejected questions leave the bank."""
    if req.action not in ("approve", "fix", "reject"):
        raise HTTPException(400, "action must be approve, fix or reject")
    if req.action == "reject" and not (req.reason or "").strip():
        raise HTTPException(400, "Say why the question is rejected.")
    row = (await asyncio.to_thread(lambda: supabase.table("topic_anchors").select("question_bank")
           .eq("id", req.anchor_id).limit(1).execute())).data
    if not row or not isinstance(row[0].get("question_bank"), list):
        raise HTTPException(404, "Question set not found")
    bank = row[0]["question_bank"]
    idx = next((i for i, it in enumerate(bank) if isinstance(it, dict) and _q_hash(it) == req.q_hash), None)
    if idx is None:
        raise HTTPException(409, "That question changed or was already reviewed. Reload the queue.")
    before = dict(bank[idx])
    stamp = {"status": "approved" if req.action == "approve" else "fixed", "by": teacher_uid,
             "at": datetime.now(timezone.utc).isoformat()}
    after = None
    if req.action == "reject":
        bank.pop(idx)
    else:
        item = dict(before)
        if req.action == "fix":
            edits = {k: v for k, v in (req.edits or {}).items() if k in _REVIEW_EDITABLE}
            if not edits:
                raise HTTPException(400, "No edits supplied")
            item.update(edits)
            opts = item.get("options")
            if isinstance(opts, list) and opts:
                opts = [str(o).strip() for o in opts]
                if len(opts) < 2 or len(set(o.lower() for o in opts)) != len(opts) or "" in opts:
                    raise HTTPException(400, "Options must be distinct and not empty")
                if str(item.get("correct_answer", "")).strip() not in opts:
                    raise HTTPException(400, "The correct answer must match one of the options")
                item["options"] = opts
                if isinstance(item.get("distractor_rationale"), dict):
                    item["distractor_rationale"] = {k: v for k, v in item["distractor_rationale"].items() if k in opts}
        item["review"] = stamp
        bank[idx] = item
        after = item
    await asyncio.to_thread(lambda: supabase.table("topic_anchors").update({"question_bank": bank})
                            .eq("id", req.anchor_id).execute())
    await asyncio.to_thread(lambda: supabase.table("question_reviews").insert({
        "anchor_id": req.anchor_id, "q_hash": req.q_hash, "reviewer_id": teacher_uid, "action": req.action,
        "reason": (req.reason or None), "before": before, "after": after}).execute())
    return {"ok": True, "action": req.action}


@app.get("/teacher/review_stats")
async def teacher_review_stats(teacher_uid: str = Depends(_teacher_auth)):
    """Reviewer counts and the share approved with no correction (the KPI in the KSTI paper)."""
    rows = (await asyncio.to_thread(lambda: supabase.table("question_reviews")
            .select("reviewer_id,action,created_at").limit(10000).execute())).data or []
    def _agg(rs):
        n = {a: sum(1 for r in rs if r["action"] == a) for a in ("approve", "fix", "reject")}
        tot = sum(n.values())
        return {**n, "total": tot, "approved_pct": round(100 * n["approve"] / tot) if tot else None}
    mine = [r for r in rows if r["reviewer_id"] == teacher_uid]
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    n_mine = len(mine)
    certified = bool((await asyncio.to_thread(lambda: supabase.table("champion_certifications")
                      .select("user_id").eq("user_id", teacher_uid).limit(1).execute())).data)
    badge = "champion" if certified else "champion_candidate" if n_mine >= 50 else "reviewer" if n_mine >= 10 else None
    return {"mine": _agg(mine), "all": _agg(rows), "badge": badge,
            "mine_this_month": len([r for r in mine if str(r["created_at"]).startswith(month)]),
            "reviewers": len({r["reviewer_id"] for r in rows})}


@app.get("/teacher/tasks")
async def teacher_list_tasks(status: Optional[str] = None, teacher_uid: str = Depends(_teacher_auth)):
    """Assigned tasks for the caller's students (admins: all), enriched with the student's name.
    Filter by status=pending|in_progress|completed."""
    ids = await _teacher_student_ids(teacher_uid)
    if ids is not None and not ids:
        return {"tasks": []}
    q = supabase.table("assigned_tasks")\
        .select("*")\
        .order("assigned_at", desc=True)
    if ids is not None:
        q = q.in_("student_id", sorted(ids))
    if status:
        q = q.eq("status", status)
    res = q.limit(200).execute()
    tasks = res.data or []

    # Resolve student names in one shot (profiles is canonical; students is legacy fallback).
    student_ids = list({t["student_id"] for t in tasks if t.get("student_id")})
    name_by_id: dict = {}
    if student_ids:
        try:
            prof = supabase.table("profiles").select("id, full_name")\
                .in_("id", student_ids).execute()
            name_by_id = {r["id"]: r.get("full_name") for r in (prof.data or []) if r.get("full_name")}
        except Exception as e:
            print(f"[teacher/tasks] profiles name lookup failed: {e}")
        missing = [sid for sid in student_ids if sid not in name_by_id]
        if missing:
            try:
                leg = supabase.table("students").select("id, full_name")\
                    .in_("id", missing).execute()
                for r in (leg.data or []):
                    if r.get("full_name"):
                        name_by_id[r["id"]] = r["full_name"]
            except Exception:
                pass
    for t in tasks:
        t["student_name"] = name_by_id.get(t.get("student_id")) or "Unknown student"
    return {"tasks": tasks}


@app.get("/student/tasks/{student_id}")
async def student_list_tasks(student_id: str):
    """Return pending + in_progress tasks assigned to this student."""
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    res = supabase.table("assigned_tasks")\
        .select("*")\
        .eq("student_id", safe_id)\
        .in_("status", ["pending", "in_progress"])\
        .order("priority_score", desc=True)\
        .execute()
    return {"student_id": safe_id, "tasks": res.data or []}


@app.post("/student/tasks/{task_id}/start")
async def student_start_task(task_id: str):
    """Mark a task as in_progress when the student opens it."""
    supabase.table("assigned_tasks").update({
        "status": "in_progress",
        "started_at": "now()",
    }).eq("id", task_id).execute()
    return {"status": "in_progress", "task_id": task_id}


@app.post("/student/tasks/{task_id}/complete")
async def student_complete_task(task_id: str, session_id: Optional[str] = None):
    """Mark a task complete. Optionally link the quiz session that fulfilled it."""
    update = {"status": "completed", "completed_at": "now()"}
    if session_id:
        update["session_id"] = session_id
    supabase.table("assigned_tasks").update(update).eq("id", task_id).execute()
    return {"status": "completed", "task_id": task_id}


# ── Offline model delivery ─────────────────────────────────────────────────
# Trained on the owner's PC, uploaded to data/offline_models/<version>/, published with
# scripts/publish_offline_model.py. The PWA polls the manifest and downloads new versions.
_OFFLINE_MODEL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "offline_models")


@app.get("/offline_model/manifest")
async def offline_model_manifest():
    path = os.path.join(_OFFLINE_MODEL_DIR, "manifest.json")
    if not os.path.exists(path):
        return JSONResponse({"version": None}, headers={"Cache-Control": "no-cache"})
    return FileResponse(path, media_type="application/json", headers={"Cache-Control": "no-cache"})


@app.get("/offline_model/files/{version}/{file_path:path}")
async def offline_model_file(version: str, file_path: str):
    # Only files listed in the published manifest are served (no directory traversal, no eval data).
    try:
        manifest = json.load(open(os.path.join(_OFFLINE_MODEL_DIR, "manifest.json")))
    except (OSError, ValueError):
        raise HTTPException(404, "no model published")
    prev_path = os.path.join(_OFFLINE_MODEL_DIR, "manifest.prev.json")
    allowed = {manifest.get("version"): manifest.get("files", {})}
    if os.path.exists(prev_path):
        try:
            pm = json.load(open(prev_path))
            allowed.setdefault(pm.get("version"), pm.get("files", {}))
        except ValueError:
            pass
    if file_path not in allowed.get(version, {}):
        raise HTTPException(404, "not found")
    full = os.path.join(_OFFLINE_MODEL_DIR, version, file_path)
    if not os.path.isfile(full):
        raise HTTPException(404, "not found")
    return FileResponse(full, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/subjects")
async def get_subjects(form_level: Optional[int] = None):
    """
    Returns subjects with display labels formatted as '{KSSM|KSSR} {Subject} Form/Year {N}'.
    Filters out malformed subject names produced by raw book-title ingestion.
    Pass ?form_level=N to filter by form/year number.
    """
    seen: set = set()
    entries: list = []

    # Seed from static KSSM map — always clean, always first
    forms_to_scan = [form_level] if form_level else sorted(KSSM_TOPICS_BY_FORM.keys())
    for form in forms_to_scan:
        for subj, topics in KSSM_TOPICS_BY_FORM.get(form, {}).items():
            key = ("KSSM", subj, form)
            if key in seen:
                continue
            seen.add(key)
            entries.append({
                "display_label": f"KSSM {subj} Form {form}",
                "name": subj,
                "subject": subj,
                "curriculum": "KSSM",
                "form": form,
                "topics": topics,
                "essay_topics": essay_topics_for(subj, form),
            })

    # Merge DB entries — may include KSSR or forms not in static map
    try:
        res = supabase.table("syllabus_embeddings").select("metadata").execute()
        for row in res.data:
            meta = row.get("metadata") or {}
            subj = (meta.get("subject") or "").strip()
            curriculum = (meta.get("curriculum") or "KSSM").strip().upper()

            # Only allow recognised curricula
            if curriculum not in ("KSSM", "KSSR"):
                continue
            # Filter malformed subjects: file extensions, path chars, blank, or overlong book titles
            if not subj or len(subj) < 2 or len(subj) > 60:
                continue
            if any(c in subj for c in (".", "/", "\\", "\n", "\r")):
                continue

            try:
                form_int = int(meta["form"]) if meta.get("form") is not None else None
            except (ValueError, TypeError):
                form_int = None

            if form_level and form_int != form_level:
                continue

            key = (curriculum, subj, form_int)
            if key in seen:
                continue
            seen.add(key)

            time_word = "Year" if curriculum == "KSSR" else "Form"
            time_part = f" {time_word} {form_int}" if form_int is not None else ""
            display_label = f"{curriculum} {subj}{time_part}"

            topics = (
                KSSM_TOPICS_BY_FORM.get(form_int, {}).get(subj)
                or KSSM_TOPICS.get(subj)
                or ["Core Material"]
            )
            # "Core Material" is a placeholder for subjects with no topic list. The LLM took it literally
            # (a Chinese Literature student got a transformer-core question), and topic_anchors is keyed
            # without subject so these subjects shared one cached question. Don't offer them to students
            # until they have real topics (SHOW_PLACEHOLDER_SUBJECTS=1 brings them back for debugging).
            if topics == ["Core Material"] and os.getenv("SHOW_PLACEHOLDER_SUBJECTS") != "1":
                continue

            entries.append({
                "display_label": display_label,
                "name": subj,
                "subject": subj,
                "curriculum": curriculum,
                "form": form_int,
                "topics": topics,
                "essay_topics": essay_topics_for(subj, form_int),
            })
    except Exception as e:
        print(f"[subjects] DB lookup failed, static map only: {e}")

    entries.sort(key=lambda e: (e["curriculum"], e["name"], e["form"] or 0))
    return {"form_level": form_level, "subjects": entries}


@app.get("/mastery_map/{student_id}")
async def get_mastery_map(student_id: str, authorization: Optional[str] = Header(default=None)):
    """
    Returns per-subject topic mastery for a student.
    Used by the web app to render the progress map.
    Topics not yet attempted have mastery_score 0.0 and status 'available'.
    Visible to the student themself, a teacher of one of their classes, or an admin.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    uid = await _bearer_uid(authorization)
    if uid != safe_id:
        if await _role_of(uid) not in ("teacher", "admin"):
            raise HTTPException(status_code=403, detail="Not allowed.")
        await _require_owns_student(uid, safe_id)

    mastery_res = supabase.table("dskp_mastery")\
        .select("topic, curriculum_tag, mastery_level")\
        .eq("student_id", safe_id)\
        .execute()

    mastery_lookup: dict[str, float] = {}
    if mastery_res.data:
        for row in mastery_res.data:
            mastery_lookup[row["topic"]] = row["mastery_level"]

    mastery_map: dict[str, list] = {}
    for subject, topics in KSSM_TOPICS.items():
        entries = []
        for topic in topics:
            score = mastery_lookup.get(topic, 0.0)
            if score >= 0.9:
                status = "complete"
            elif score > 0.0:
                status = "started"
            else:
                status = "available"
            entries.append({"topic": topic, "mastery_score": round(score, 3), "status": status})
        mastery_map[subject] = entries

    total_topics = sum(len(v) for v in KSSM_TOPICS.values())
    completed = sum(1 for topics in mastery_map.values() for t in topics if t["status"] == "complete")

    return {
        "student_id": safe_id,
        "overall_progress": round(completed / total_topics, 3) if total_topics else 0.0,
        "mastery_map": mastery_map,
    }


def _build_radar(mastery_lookup: dict[str, float], topic_subject: Optional[dict] = None) -> list[dict]:
    """Per-subject average mastery for the radar chart, over the topics the student has
    started (a 0% subject is still shown). A topic's subject comes from the student's own
    answers (topic_subject), else KSSM_TOPICS: generated questions often use topic names
    that aren't in KSSM_TOPICS ("Force and Motion", "Statistics"), which used to be dropped,
    so a student with answers showed an empty radar."""
    SHORT = {
        "Additional Mathematics": "Add Math",
        "Pendidikan Moral": "P. Moral",
        "Pendidikan Seni Visual": "PSV",
        "Pendidikan Muzik": "P. Muzik",
    }
    kssm_subject = {t: subj for subj, ts in KSSM_TOPICS.items() for t in ts}
    by_subject: dict = {}
    for topic, score in mastery_lookup.items():
        subject = (topic_subject or {}).get(topic) or kssm_subject.get(topic)
        if subject:
            by_subject.setdefault(subject, []).append(score or 0.0)
    radar = [{"subject": SHORT.get(subj, subj), "mastery": round(sum(v) / len(v) * 100)}
             for subj, v in by_subject.items()]
    radar.sort(key=lambda x: x["mastery"], reverse=True)
    return radar[:8]


@app.get("/student_insights/{student_id}")
async def get_student_insights(student_id: str, authorization: Optional[str] = Header(default=None)):
    """Per-student recurring errors for teacher dashboard. Returns top errors by frequency.
    Visible to the student themself, a teacher of one of their classes, or an admin."""
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    uid = await _bearer_uid(authorization)
    if uid != safe_id:
        if await _role_of(uid) not in ("teacher", "admin"):
            raise HTTPException(status_code=403, detail="Not allowed.")
        await _require_owns_student(uid, safe_id)
    try:
        res = supabase.table("event_logs")\
            .select("topic, error_category, root_cause, subject")\
            .eq("student_id", safe_id)\
            .eq("is_correct", False)\
            .not_.is_("error_category", "null")\
            .order("created_at", desc=True)\
            .limit(200).execute()

        counts: dict = {}
        for row in (res.data or []):
            key = f"{row['topic']}::{row.get('error_category', '')}"
            if key not in counts:
                counts[key] = {"topic": row["topic"], "subject": row.get("subject", ""),
                               "error_category": row.get("error_category", ""),
                               "root_cause": row.get("root_cause") or "", "count": 0}
            counts[key]["count"] += 1

        insights = sorted(counts.values(), key=lambda x: x["count"], reverse=True)[:10]
        return {"student_id": safe_id, "insights": insights}
    except Exception as e:
        print(f"[student_insights] error: {e}")
        return {"student_id": safe_id, "insights": []}


@app.get("/student_dashboard/{student_id}")
async def get_student_dashboard(student_id: str, authorization: Optional[str] = Header(default=None)):
    """
    Combined mastery radar + recurring errors in one call.
    Runs the DB queries concurrently; returns pre-computed radar and insights.
    Visible to the student themself, a teacher of one of their classes, or an admin.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    uid = await _bearer_uid(authorization)
    if uid != safe_id:
        if await _role_of(uid) not in ("teacher", "admin"):
            raise HTTPException(status_code=403, detail="Not allowed.")
        await _require_owns_student(uid, safe_id)

    def _fetch_mastery():
        return supabase.table("dskp_mastery")\
            .select("topic, mastery_level")\
            .eq("student_id", safe_id)\
            .execute()

    def _fetch_errors():
        return supabase.table("event_logs")\
            .select("topic, error_category, root_cause, subject")\
            .eq("student_id", safe_id)\
            .eq("is_correct", False)\
            .not_.is_("error_category", "null")\
            .order("created_at", desc=True)\
            .limit(200)\
            .execute()

    def _fetch_answers():
        return _fetch_pages(lambda lo, hi: supabase.table("event_logs")
                            .select("topic, subject").eq("student_id", safe_id)
                            .order("created_at", desc=True).range(lo, hi).execute())

    loop = asyncio.get_event_loop()
    mastery_res, errors_res, answers = await asyncio.gather(
        loop.run_in_executor(None, _fetch_mastery),
        loop.run_in_executor(None, _fetch_errors),
        loop.run_in_executor(None, _fetch_answers),
    )
    topic_subject: dict = {}
    for a in answers:  # newest first: keep the latest subject seen for a topic
        if a.get("topic") and a.get("subject"):
            topic_subject.setdefault(a["topic"], a["subject"])

    # Build mastery lookup and overall progress
    mastery_lookup: dict[str, float] = {}
    for row in (mastery_res.data or []):
        mastery_lookup[row["topic"]] = row["mastery_level"]

    total_topics = sum(len(v) for v in KSSM_TOPICS.values())
    completed = sum(1 for t, s in mastery_lookup.items() if s >= 0.9)
    overall_progress = round(completed / total_topics, 3) if total_topics else 0.0

    # Pre-compute radar (subject averages, started only, top 8)
    radar = _build_radar(mastery_lookup, topic_subject)

    # Aggregate errors
    counts: dict = {}
    for row in (errors_res.data or []):
        key = f"{row['topic']}::{row.get('error_category', '')}"
        if key not in counts:
            counts[key] = {
                "topic": row["topic"],
                "subject": row.get("subject", ""),
                "error_category": row.get("error_category", ""),
                "root_cause": row.get("root_cause") or "",
                "count": 0,
            }
        counts[key]["count"] += 1

    insights = sorted(counts.values(), key=lambda x: x["count"], reverse=True)[:10]

    return {
        "student_id": safe_id,
        "overall_progress": overall_progress,
        "answered": len(answers),
        "topics_started": len(mastery_lookup),
        "radar": radar,
        "insights": insights,
    }


DIAGNOSTIC_THRESHOLD = 10  # one question per subject, 10 subjects total

# Maps each subject to the SPM-correct question type for the diagnostic.
# Sciences/Sejarah/Geografi → MCQ (Paper 1 format).
# Languages and maths → short_answer (structured sub-parts / show working).
DIAGNOSTIC_QUESTION_TYPE: dict[str, str] = {
    "Physics":                "mcq",
    "Biology":                "mcq",
    "Chemistry":              "mcq",
    "Science":                "mcq",
    "Sejarah":                "mcq",
    "Geografi":               "mcq",
    "Mathematics":            "short_answer",
    "Additional Mathematics": "short_answer",
    "Bahasa Melayu":          "short_answer",
    "Bahasa Inggeris":        "short_answer",
}

# Pool of 3 topics per subject per form level.
# Selection: first unanswered topic from the pool → gives variety on retakes
# without changing the 10-question (one-per-subject) diagnostic structure.
DIAGNOSTIC_TOPIC_POOLS: dict[int, dict[str, list[str]]] = {
    4: {
        "Physics":                ["Force and Motion I", "Gravitation", "Heat"],
        "Biology":                ["Cell Biology and Organisation", "Nutrition and Human Digestive System", "Cellular Respiration"],
        "Chemistry":              ["Matter and Atomic Structure", "Chemical Bond", "The Periodic Table of Elements"],
        "Mathematics":            ["Number Bases", "Logical Reasoning", "Operations on Sets"],
        "Additional Mathematics": ["Functions", "Quadratic Functions", "Indices and Logarithms"],
        "Bahasa Melayu":          ["Warisan Bangsa dan Negara", "Kepimpinan dan Patriotisme", "Nilai Murni"],
        "Bahasa Inggeris":        ["Friendships and Relationships", "Vocabulary Building", "Grammar in Context"],
        "Sejarah":                ["Warisan Negara Bangsa", "Kebangkitan Nasionalisme", "Usaha ke Arah Kemerdekaan"],
        "Geografi":               ["Bentuk Muka Bumi", "Hidrosfera", "Atmosfera"],
        "Science":                ["Cell as a Unit of Life", "Body Coordination", "Reproduction"],
    },
    5: {
        "Physics":                ["Electricity", "Electromagnetism", "Nuclear Physics"],
        "Biology":                ["Biodiversity", "Ecosystem", "Inheritance"],
        "Chemistry":              ["Redox Equilibrium", "Carbon Compound", "Thermochemistry"],
        "Mathematics":            ["Variation", "Matrices", "Consumer Mathematics: Insurance"],
        "Additional Mathematics": ["Differentiation", "Integration", "Probability Distributions"],
        "Bahasa Melayu":          ["Kepimpinan dan Patriotisme", "Ekonomi dan Keusahawanan", "Alam Sekitar dan Pembangunan Lestari"],
        "Bahasa Inggeris":        ["Global Issues and Current Affairs", "Literature in English", "Vocabulary Building"],
        "Sejarah":                ["Perlembagaan Persekutuan", "Pembentukan Malaysia", "Sistem Persekutuan"],
        "Geografi":               ["Sumber dan Aktiviti Ekonomi", "Pembangunan Sejagat", "Isu Alam Sekitar"],
        "Science":                ["Nutrition", "Biodiversity", "Reproduction"],
    },
}


def _diagnostic_topics_for_student(
    form_level: int,
    answered_pairs: set,
    answered_topics_legacy: set,
) -> tuple:
    """
    Returns (completed, remaining) lists of dicts with keys: subject, topic, question_type.

    For each subject pool, walks topics in order and picks the first unanswered one.
    A subject counts as 'complete' once any topic from its pool has been answered.
    This gives variety on retakes: if topic[0] is answered, topic[1] is used next time.
    """
    pools = DIAGNOSTIC_TOPIC_POOLS.get(form_level, DIAGNOSTIC_TOPIC_POOLS[4])
    completed: list[dict] = []
    remaining: list[dict] = []

    for subject, topic_list in pools.items():
        qt = DIAGNOSTIC_QUESTION_TYPE.get(subject, "mcq")
        answered_in_pool = [
            t for t in topic_list
            if (subject, t) in answered_pairs or t in answered_topics_legacy
        ]
        unanswered_in_pool = [
            t for t in topic_list
            if (subject, t) not in answered_pairs and t not in answered_topics_legacy
        ]

        if answered_in_pool:
            # Subject done — record the first answered topic for display
            completed.append({"subject": subject, "topic": answered_in_pool[0], "question_type": qt})
        elif unanswered_in_pool:
            remaining.append({"subject": subject, "topic": unanswered_in_pool[0], "question_type": qt})
        # If every pool topic is somehow answered, subject is implicitly complete (omitted from remaining)

    return completed, remaining

_STUDENT_COACH_PROMPT = """You are a friendly and encouraging AI study coach for a Malaysian secondary school student.
Based on the student's recent performance data below, write a personalised study report in a warm, motivating tone.
Use simple English. Avoid jargon. Be specific — reference the actual topic names and error types.

Structure your response as JSON with exactly these keys (no markdown, no prose outside the JSON):
{{
  "greeting": "<one encouraging sentence acknowledging their effort>",
  "strengths": ["<topic they're doing well in>", ...],
  "focus_areas": [
    {{
      "topic": "<topic name>",
      "subject": "<subject>",
      "why": "<one sentence why this needs attention, in student-friendly language>",
      "tip": "<2-3 sentence concrete study tip they can act on today>"
    }},
    ...
  ],
  "next_step": "<one clear action they should take right now — e.g. start a practice session on X>"
}}

Rules:
- Include up to 3 topics in focus_areas, ranked by urgency
- strengths should only include topics with mastery_score >= 0.7
- next_step should reference the highest-priority focus area
- Keep the whole response under 400 words

Student performance data:
{data}
"""


def _generate_student_coach_narrative(student_id: str, plan_items: list, mastery_data: list) -> dict:
    """Generate a student-friendly coaching narrative from remediation plan items."""
    if not plan_items:
        return {
            "greeting": "Great effort so far! Keep practising to build your confidence.",
            "strengths": [r["topic"] for r in mastery_data if r.get("mastery_level", 0) >= 0.7][:3],
            "focus_areas": [],
            "next_step": "Start a new practice session to identify areas for improvement.",
        }

    strengths = [r["topic"] for r in mastery_data if r.get("mastery_level", 0) >= 0.7]
    payload = {
        "strengths_raw": strengths,
        "focus_areas_raw": plan_items[:3],
    }

    prompt = _STUDENT_COACH_PROMPT.format(data=json.dumps(payload, indent=2, default=str))
    try:
        resp = _llm_call(
            prompt,
            temperature=0.4,
            max_output_tokens=1024,
        )
        raw = resp.strip()
        if raw.startswith("```"):
            parts = raw.split("```")
            raw = parts[1] if len(parts) > 1 else parts[0]
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip()
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            parsed = parsed[0]
        return parsed
    except Exception as e:
        print(f"[student_coach] narrative generation failed: {e}")
        return {
            "greeting": "You've been working hard — here's where to focus next.",
            "strengths": strengths[:3],
            "focus_areas": [
                {
                    "topic": item.get("topic", ""),
                    "subject": item.get("subject", ""),
                    "why": item.get("reason", ""),
                    "tip": item.get("suggested_intervention", ""),
                }
                for item in plan_items[:3]
            ],
            "next_step": f"Practise {plan_items[0].get('topic', 'your weakest topic')} next.",
        }


@app.get("/diagnostic_status/{student_id}")
async def get_diagnostic_status(student_id: str):
    """
    Returns how many questions the student has answered and whether the diagnostic
    threshold has been met (enabling the Study Coach report button on the frontend).
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id

    count_res = supabase.table("event_logs")\
        .select("id", count="exact")\
        .eq("student_id", safe_id)\
        .execute()
    questions_answered = count_res.count or 0

    plan_res = supabase.table("remediation_plans")\
        .select("id", count="exact")\
        .eq("student_id", safe_id)\
        .eq("status", "active")\
        .execute()
    report_available = (plan_res.count or 0) > 0

    return {
        "student_id": safe_id,
        "questions_answered": questions_answered,
        "threshold": DIAGNOSTIC_THRESHOLD,
        "diagnostic_complete": questions_answered >= DIAGNOSTIC_THRESHOLD,
        "report_available": report_available,
    }


@app.get("/diagnostic_progress/{student_id}")
async def get_diagnostic_progress(student_id: str, form_level: int = 4):
    """
    Returns which of the 10 diagnostic subjects have been answered and which is next.
    Uses DIAGNOSTIC_TOPIC_POOLS — picks first unanswered topic per subject pool.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id

    try:
        logs_res = supabase.table("event_logs")\
            .select("subject, topic")\
            .eq("student_id", safe_id)\
            .execute()
        rows = logs_res.data or []
        answered_pairs = {(r["subject"], r["topic"]) for r in rows if r.get("subject")}
        answered_topics_legacy = {r["topic"] for r in rows if not r.get("subject")}
    except Exception:
        logs_res = supabase.table("event_logs")\
            .select("topic")\
            .eq("student_id", safe_id)\
            .execute()
        rows = logs_res.data or []
        answered_topics_legacy = {r["topic"] for r in rows}
        answered_pairs = set()

    completed, remaining = _diagnostic_topics_for_student(form_level, answered_pairs, answered_topics_legacy)
    total = len(DIAGNOSTIC_TOPIC_POOLS.get(form_level, DIAGNOSTIC_TOPIC_POOLS[4]))
    next_topic = remaining[0] if remaining else None

    return {
        "student_id": safe_id,
        "form_level": form_level,
        "questions_answered": len(completed),
        "total": total,
        "diagnostic_complete": len(remaining) == 0,
        "completed_topics": completed,
        "next_topic": next_topic,
    }


@app.post("/start_diagnostic_session")
async def start_diagnostic_session(req: DiagnosticSessionRequest, background_tasks: BackgroundTasks):
    """
    Guided diagnostic flow. Auto-selects the next unanswered topic from the pool for each
    subject and returns a question with progress metadata.
    Always uses Anchor Mode (is_adaptive=False) so every student gets a consistent baseline.
    Question type is subject-aware: sciences/history/geo → mcq; languages/maths → short_answer.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    total_subjects = len(DIAGNOSTIC_TOPIC_POOLS.get(req.form_level, DIAGNOSTIC_TOPIC_POOLS[4]))

    # Try subject+topic matching first; fall back to topic-only if subject column hasn't been
    # migrated into event_logs yet.
    try:
        logs_res = supabase.table("event_logs")\
            .select("subject, topic")\
            .eq("student_id", safe_id)\
            .execute()
        rows = logs_res.data or []
        answered_pairs = {(r["subject"], r["topic"]) for r in rows if r.get("subject")}
        answered_topics_legacy = {r["topic"] for r in rows if not r.get("subject")}
    except Exception:
        logs_res = supabase.table("event_logs")\
            .select("topic")\
            .eq("student_id", safe_id)\
            .execute()
        rows = logs_res.data or []
        answered_topics_legacy = {r["topic"] for r in rows}
        answered_pairs = set()

    completed, remaining = _diagnostic_topics_for_student(req.form_level, answered_pairs, answered_topics_legacy)
    questions_answered = len(completed)

    if not remaining:
        return {
            "diagnostic_complete": True,
            "questions_answered": questions_answered,
            "total": total_subjects,
            "message": "Diagnostic complete! Tap 'Get My Study Report' to unlock your Study Coach.",
        }

    next_topic = remaining[0]
    question_type = next_topic["question_type"]   # subject-aware, not hardcoded
    effective_language = _effective_language(next_topic["subject"], req.language)

    print(f"[Diagnostic] {next_topic['subject']} / {next_topic['topic']} — question_type={question_type} lang={effective_language}")

    state = AgentState(
        student_id=safe_id,
        topic=next_topic["topic"],
        subject=next_topic["subject"],
        language=effective_language,
        form_level=req.form_level,
        is_adaptive=False,
        question_type=question_type,
        context="",
        dskp_criteria="",
        student_history="",
        draft=None,
        student_answer=None,
        is_correct=False,
        partial_credit=None,
        mastery_score=0.0,
        feedback="",
        teacher_action_plan="",
        mnemonic_lyrics=None,
        media_url=None,
        video_broll=None,
        h5p_content=None,
        diagram_svg=None,
        worked_example=None,
        topic_complete=False,
        next_topic=next_topic["topic"],
        error_category=None,
        root_cause=None,
        intervention_plan=None,
        essay_detail=None,
        answered_count=0,
        target_kbat=None,
        seen_questions=None,
    )

    # Check anchor cache + lesson cache in parallel
    skip_retriever, lesson_data = await asyncio.gather(
        _check_anchor_cache(next_topic["topic"], effective_language, req.form_level),
        asyncio.to_thread(
            get_cached_lesson, next_topic["topic"], next_topic["subject"], req.form_level, effective_language
        ),
    )

    if not skip_retriever:
        state.update(await asyncio.to_thread(retriever_node, state))
    state.update(await asyncio.to_thread(studio_node, state))
    if not state.get("draft"):
        print(f"[Diagnostic] studio_node returned no draft for {next_topic['topic']} — falling back to generator")
        state.update(await asyncio.to_thread(generator_node, state))
    if not state.get("draft") or not state["draft"].get("question"):
        log_error(Exception("draft empty after full pipeline"), context=f"diagnostic topic={next_topic['topic']} lang={effective_language}")
    await _ensure_usable_draft(
        state, next_topic["topic"], effective_language, req.form_level, state.get("question_type") or "mcq",
        lambda: asyncio.to_thread(generator_node, state))

    lesson_id = lesson_data.get("id") if lesson_data else None
    if not lesson_data:
        background_tasks.add_task(
            get_or_create_lesson, next_topic["topic"], next_topic["subject"], req.form_level, effective_language
        )

    # Pre-warm anchors for the next 2 upcoming diagnostic topics
    for ahead in remaining[1:3]:
        ahead_lang = _effective_language(ahead["subject"], req.language)
        background_tasks.add_task(
            _prewarm_topic_anchor,
            topic=ahead["topic"],
            subject=ahead["subject"],
            language=ahead_lang,
        )

    try:
        session_id = _create_quiz_session(
            student_id=safe_id,
            topic=next_topic["topic"],
            subject=next_topic["subject"],
            language=effective_language,
            question_type=question_type,
            is_adaptive=False,
            lesson_id=lesson_id,
            draft=state.get("draft"),
        )
    except Exception as e:
        print(f"-> Diagnostic session create error (non-fatal): {e}")
        session_id = None

    return {
        "diagnostic_complete": False,
        "diagnostic_progress": {
            "questions_answered": questions_answered,
            "total": total_subjects,
            "topic_index": questions_answered,
            "completed_subjects": [t["subject"] for t in completed],
        },
        "topic": next_topic["topic"],
        "subject": next_topic["subject"],
        "question_type": question_type,
        "media_url": state.get("media_url"),
        "video_broll": state.get("video_broll"),
        "mnemonic_lyrics": state.get("mnemonic_lyrics"),
        "h5p_content": state.get("h5p_content"),
        "diagram_svg": state.get("diagram_svg"),
        "worked_example": state.get("worked_example"),
        "question_data": _strip_answer_fields(state.get("draft")),
        "session_id": session_id,
        "lesson_id": lesson_id,
        "lesson": _flatten_lesson(lesson_data) if lesson_data else None,
    }


@app.post("/student_coach/{student_id}")
async def generate_student_coach(student_id: str):
    """
    Student-triggered endpoint. Runs the remediation planner and returns a
    personalised coaching report in student-friendly language.
    Only meaningful after DIAGNOSTIC_THRESHOLD questions have been answered.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id

    count_res = supabase.table("event_logs")\
        .select("id", count="exact")\
        .eq("student_id", safe_id)\
        .execute()
    questions_answered = count_res.count or 0

    if questions_answered < DIAGNOSTIC_THRESHOLD:
        return {
            "ready": False,
            "questions_answered": questions_answered,
            "threshold": DIAGNOSTIC_THRESHOLD,
            "message": f"Answer {DIAGNOSTIC_THRESHOLD - questions_answered} more question(s) to unlock your Study Coach report.",
        }

    # Run the remediation planner (synchronous — acceptable for student-triggered action)
    plan_items = plan_for_student(safe_id, lookback_days=30)

    mastery_res = supabase.table("dskp_mastery")\
        .select("topic, mastery_level")\
        .eq("student_id", safe_id)\
        .execute()
    mastery_data = mastery_res.data or []

    narrative = _generate_student_coach_narrative(safe_id, plan_items, mastery_data)

    return {
        "ready": True,
        "student_id": safe_id,
        "questions_answered": questions_answered,
        "narrative": narrative,
        "focus_areas": [
            {
                "topic": item.get("topic"),
                "subject": item.get("subject"),
                "priority_score": item.get("priority_score"),
                "reason": item.get("reason"),
                "suggested_intervention": item.get("suggested_intervention"),
            }
            for item in plan_items[:3]
        ],
    }


@app.get("/student_coach/{student_id}")
async def get_student_coach(student_id: str):
    """
    Returns the cached coaching report from the most recent remediation plan run.
    Does not re-run the planner. Use POST /student_coach to regenerate.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id

    plan_res = supabase.table("remediation_plans")\
        .select("subject, topic, priority_score, reason, suggested_intervention")\
        .eq("student_id", safe_id)\
        .eq("status", "active")\
        .order("priority_score", desc=True)\
        .limit(3)\
        .execute()

    if not plan_res.data:
        return {"ready": False, "message": "No report yet. Complete the diagnostic and tap 'Get My Study Report'."}

    mastery_res = supabase.table("dskp_mastery")\
        .select("topic, mastery_level")\
        .eq("student_id", safe_id)\
        .execute()
    mastery_data = mastery_res.data or []

    narrative = _generate_student_coach_narrative(safe_id, plan_res.data, mastery_data)

    return {
        "ready": True,
        "student_id": safe_id,
        "narrative": narrative,
        "focus_areas": [
            {
                "topic": item.get("topic"),
                "subject": item.get("subject"),
                "priority_score": item.get("priority_score"),
                "reason": item.get("reason"),
                "suggested_intervention": item.get("suggested_intervention"),
            }
            for item in plan_res.data
        ],
    }


# ---------------------------------------------------------------------------
# WhatsApp command handlers
# ---------------------------------------------------------------------------

def _wa_help() -> str:
    return (
        "📚 *KuasaPrestij Teacher Bot*\n\n"
        "Commands:\n"
        "• *report* — class overview & mastery\n"
        "• *struggling* — students needing help\n"
        "• *leaderboard* — top students\n"
        "• *quiz <Subject> <Topic>* — prewarm a quiz\n"
        "• *lesson <Subject> <Topic>* — fetch/generate lesson\n"
        "• *plan <student-id>* — run remediation plan\n"
        "• *mastery <Subject>* — subject mastery breakdown\n"
        "• *help* — show this menu"
    )


def _wa_report() -> str:
    try:
        res = supabase.table("student_daily_report").select("*").execute()
        rows = res.data or []
        if not rows:
            return "📊 No class data yet."
        avg = round(sum(r.get("mastery_level", 0) for r in rows) / len(rows) * 100)
        active = len({r["student_id"] for r in rows})
        worst = min(rows, key=lambda r: r.get("mastery_level", 1))
        return (
            f"📊 *Class Report*\n"
            f"Active students: {active}\n"
            f"Average mastery: {avg}%\n"
            f"Weakest topic: {worst.get('topic', '?')} ({round(worst.get('mastery_level', 0)*100)}%)\n"
            f"Send *struggling* for flagged students."
        )
    except Exception as e:
        return f"❌ Could not fetch report: {e}"


def _wa_struggling() -> str:
    flagged = _get_flagged_students(threshold=2)
    if not flagged:
        return "✅ No students flagged right now."
    lines = ["⚠️ *Students Needing Help*\n"]
    for f in flagged[:8]:
        short_id = f["student_id"][:8].upper()
        lines.append(
            f"• {short_id} | {f['topic']} | {f['error_category']} ×{f['wrong_count']}"
        )
    if len(flagged) > 8:
        lines.append(f"...and {len(flagged)-8} more.")
    lines.append("\nSend *plan <student-id>* to generate an intervention.")
    return "\n".join(lines)


def _wa_leaderboard() -> str:
    try:
        rows = supabase.table("quiz_sessions").select("student_id, score").execute().data or []
        totals: dict = {}
        for r in rows:
            sid = r["student_id"]
            totals[sid] = totals.get(sid, 0) + (r.get("score") or 0)
        ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)[:5]
        lines = ["🏆 *Top 5 Students*\n"]
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        for i, (sid, score) in enumerate(ranked):
            lines.append(f"{medals[i]} {sid[:8].upper()} — {score} pts")
        return "\n".join(lines)
    except Exception as e:
        return f"❌ Could not fetch leaderboard: {e}"


def _wa_quiz(args: str) -> str:
    parts = args.split(" ", 1)
    subject = parts[0].capitalize() if parts else ""
    topic = parts[1] if len(parts) > 1 else ""
    if not subject or not topic:
        return "Usage: *quiz <Subject> <Topic>*\nExample: quiz Physics Force and Motion I"
    try:
        import asyncio
        asyncio.create_task(_prewarm_topic_anchor(topic, subject, "English"))
        return f"✅ Quiz prewarming for *{subject} — {topic}*. Students can start it shortly."
    except Exception as e:
        return f"❌ Could not prewarm quiz: {e}"


def _wa_lesson(args: str) -> str:
    parts = args.split(" ", 1)
    subject = parts[0].capitalize() if parts else ""
    topic = parts[1] if len(parts) > 1 else ""
    if not subject or not topic:
        return "Usage: *lesson <Subject> <Topic>*\nExample: lesson Biology Cell Division"
    try:
        lesson = get_or_create_lesson(topic, subject, 4, "English")
        if not lesson:
            return f"⏳ Lesson for *{subject} — {topic}* is being generated."
        objectives = lesson.get("learning_objectives", "")[:200]
        return f"📖 *{subject}: {topic}*\n\n{objectives}\n\n(Lesson ready for students)"
    except Exception as e:
        return f"❌ Could not fetch lesson: {e}"


def _wa_plan(student_id_prefix: str, background_tasks: BackgroundTasks) -> str:
    try:
        # Resolve partial ID to a full UUID from dskp_mastery
        res = supabase.table("dskp_mastery").select("student_id").ilike(
            "student_id", f"{student_id_prefix.lower()}%"
        ).limit(1).execute()
        if not res.data:
            return f"❌ No student found starting with *{student_id_prefix}*."
        full_id = res.data[0]["student_id"]
        background_tasks.add_task(plan_for_student, full_id, 30)
        suggestion = get_top_suggestion(full_id)
        if suggestion:
            return (
                f"📋 *Plan for {full_id[:8].upper()}*\n"
                f"Topic: {suggestion.get('topic')}\n"
                f"Subject: {suggestion.get('subject')}\n"
                f"Reason: {suggestion.get('reason', '')}\n"
                f"Action: {suggestion.get('suggested_intervention', '')}"
            )
        return f"⏳ Plan queued for student *{full_id[:8].upper()}*. Check back in a minute."
    except Exception as e:
        return f"❌ Could not run plan: {e}"


def _wa_mastery(subject: str) -> str:
    try:
        res = supabase.table("dskp_mastery")\
            .select("topic, mastery_level")\
            .ilike("curriculum_tag", f"%{subject}%")\
            .order("mastery_level")\
            .limit(10).execute()
        rows = res.data or []
        if not rows:
            return f"No mastery data found for *{subject}*."
        lines = [f"📈 *{subject} Mastery*\n"]
        for r in rows:
            bar = "▓" * int(r["mastery_level"] * 10) + "░" * (10 - int(r["mastery_level"] * 10))
            lines.append(f"{bar} {round(r['mastery_level']*100)}% — {r['topic']}")
        return "\n".join(lines)
    except Exception as e:
        return f"❌ Could not fetch mastery: {e}"


# ---------------------------------------------------------------------------
# Ground-layer monitor — real-time latency + error stats from agent_traces
# ---------------------------------------------------------------------------

# ── Supabase access-token verification ────────────────────────────────────────
# Tokens are ES256-signed; we verify them locally against the project's public JWKS.
# This works on Cloud Run too, where SUPABASE_URL is the Cloud SQL proxy and
# supabase.auth.get_user() can't reach the auth server. If the JWKS can't be fetched
# we fall back to asking Supabase Auth. Never trust an unverified token.
_SUPABASE_AUTH_BASE = os.getenv("SUPABASE_AUTH_URL") or (
    (os.getenv("SUPABASE_URL") or "").rstrip("/")
    if ".supabase.co" in (os.getenv("SUPABASE_URL") or "")
    else "https://opavfcpsxnntjylipbwl.supabase.co"
)
_jwks_client = None


def _verify_token_sync(token: str) -> Optional[str]:
    global _jwks_client
    import jwt as pyjwt
    try:
        if _jwks_client is None:
            _jwks_client = pyjwt.PyJWKClient(f"{_SUPABASE_AUTH_BASE}/auth/v1/.well-known/jwks.json",
                                             cache_keys=True, lifespan=3600)
        key = _jwks_client.get_signing_key_from_jwt(token).key
    except Exception as e:
        print(f"[auth] JWKS unavailable ({type(e).__name__}); falling back to Supabase Auth")
        try:
            resp = supabase.auth.get_user(token)
            return resp.user.id if resp and resp.user else None
        except Exception:
            return None
    try:
        claims = pyjwt.decode(token, key, algorithms=["ES256", "RS256"], audience="authenticated",
                              issuer=f"{_SUPABASE_AUTH_BASE}/auth/v1")
        return claims.get("sub")
    except Exception:
        return None


async def _token_uid(token: str) -> Optional[str]:
    """User id from a Supabase access token, or None if it isn't valid."""
    return await asyncio.to_thread(_verify_token_sync, token)


async def require_admin(authorization: Optional[str] = Header(default=None)) -> str:
    """
    Gate for /admin/* endpoints. Verifies the caller's Supabase access token and
    confirms the resolved user has role='admin'.

    The token is verified by _token_uid (local JWKS check; works on VPS and Cloud Run).
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()

    uid = await _token_uid(token)

    if not uid:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("profiles").select("role").eq("id", uid).single().execute()
        )
        role = (res.data or {}).get("role")
    except Exception:
        role = None
    if role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return uid


async def require_teacher(authorization: Optional[str] = Header(default=None)) -> str:
    """Validate the caller's Supabase token and confirm role is 'teacher' or 'admin'."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    uid = await _token_uid(token)
    if not uid:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("profiles").select("role").eq("id", uid).single().execute()
        )
        role = (res.data or {}).get("role")
    except Exception:
        role = None
    if role not in ("teacher", "admin"):
        raise HTTPException(status_code=403, detail="Teacher access required")
    return uid


async def _teacher_owns_student(teacher_uid: str, student_id: str) -> bool:
    """True if the teacher owns a classroom the student belongs to."""
    try:
        cls = await asyncio.to_thread(
            lambda: supabase.table("classrooms").select("id").eq("teacher_id", teacher_uid).execute()
        )
        cids = [c["id"] for c in (cls.data or [])]
        if not cids:
            return False
        mem = await asyncio.to_thread(
            lambda: supabase.table("classroom_members")
            .select("id").eq("student_id", student_id).in_("classroom_id", cids).limit(1).execute()
        )
        return bool(mem.data)
    except Exception as exc:
        print(f"[accommodations] ownership check failed: {exc}")
        return False


class DeriveAccommodationsRequest(BaseModel):
    student_id: str
    conditions: List[str] = []
    severity: str = "mild"
    notes: Optional[str] = None


@app.post("/derive_accommodations")
async def derive_accommodations(req: DeriveAccommodationsRequest, teacher_uid: str = Depends(require_teacher)):
    """
    Teacher supplies a student's KNOWN condition(s); the system derives an evidence-based
    accommodation + pace profile (deterministic baseline, LLM-refined when notes are given)
    and stores it on the student's profile. The app never infers the condition itself.
    """
    from agents.accommodations import derive_profile

    student_id = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id

    # Authorise: admins may set anyone; teachers only their own students.
    is_admin = False
    try:
        r = await asyncio.to_thread(
            lambda: supabase.table("profiles").select("role").eq("id", teacher_uid).single().execute()
        )
        is_admin = (r.data or {}).get("role") == "admin"
    except Exception:
        is_admin = False
    if not is_admin and not await _teacher_owns_student(teacher_uid, student_id):
        raise HTTPException(status_code=403, detail="Not your student")

    derived = await asyncio.to_thread(derive_profile, req.conditions, req.severity, req.notes)

    # Merge into the student's existing preferences jsonb (don't clobber other prefs).
    try:
        cur = await asyncio.to_thread(
            lambda: supabase.table("profiles").select("preferences").eq("id", student_id).single().execute()
        )
        prefs = dict((cur.data or {}).get("preferences") or {})
    except Exception:
        prefs = {}
    prefs["accommodations"] = derived["accommodations"]
    prefs["pace_profile"] = derived["pace_profile"]
    prefs["condition_profile"] = {
        "conditions": req.conditions,
        "severity": req.severity,
        "notes": (req.notes or "").strip(),
        "set_by": teacher_uid,
        "derived_by": derived["derived_by"],
    }
    try:
        await asyncio.to_thread(
            lambda: supabase.table("profiles").update({"preferences": prefs}).eq("id", student_id).execute()
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to save profile: {exc}")

    return {
        "student_id": student_id,
        "accommodations": derived["accommodations"],
        "pace_profile": derived["pace_profile"],
        "rationale": derived["rationale"],
        "derived_by": derived["derived_by"],
    }


@app.get("/admin/monitor")
async def admin_monitor(_admin: str = Depends(require_admin)):
    """
    Returns loading times and error rates for every agent node and HTTP endpoint.
    Covers the last 5 minutes (live view) and last hour (trend).
    Requires the agent_traces table — run schema/agent_traces.sql first.
    """
    from datetime import datetime, timezone, timedelta
    cutoff_1h = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    cutoff_5m = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()

    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("agent_traces")
                .select("node,label,duration_ms,status,created_at")
                .gte("created_at", cutoff_1h)
                .order("created_at", desc=True)
                .limit(2000)
                .execute()
        )
        traces = res.data or []
    except Exception as e:
        return {"error": f"agent_traces table missing — run schema/agent_traces.sql first: {e}"}

    def _pct(values: list) -> dict:
        if not values:
            return {"avg_ms": 0, "p50_ms": 0, "p95_ms": 0}
        s = sorted(values)
        n = len(s)
        return {
            "avg_ms": round(sum(s) / n, 1),
            "p50_ms": round(s[max(0, int(n * 0.50) - 1)], 1),
            "p95_ms": round(s[max(0, int(n * 0.95) - 1)], 1),
        }

    http  = [t for t in traces if t["node"] == "http"]
    nodes = [t for t in traces if t["node"] != "http"]

    recent_http  = [t for t in http  if t["created_at"] >= cutoff_5m]
    recent_nodes = [t for t in nodes if t["created_at"] >= cutoff_5m]

    def _summarise(rows: list) -> dict:
        errors = sum(1 for r in rows if r.get("status") == "error")
        latencies = [r["duration_ms"] for r in rows if r.get("duration_ms") is not None]
        total = len(rows)
        return {
            "requests": total,
            "errors": errors,
            "error_rate_pct": round(errors / max(total, 1) * 100, 1),
            **_pct(latencies),
        }

    # Per-node breakdown
    node_names = sorted({t["node"] for t in nodes})
    node_stats = {}
    for name in node_names:
        subset = [t for t in nodes if t["node"] == name]
        node_stats[name] = _summarise(subset)

    # Slowest single recent span (useful for spotting outliers)
    worst = sorted(
        [t for t in recent_nodes if t.get("duration_ms")],
        key=lambda t: t["duration_ms"],
        reverse=True,
    )[:3]
    slowest = [{"node": t["node"], "label": t["label"], "ms": round(t["duration_ms"], 1)} for t in worst]

    return {
        "last_5min":  _summarise(recent_http),
        "last_hour":  _summarise(http),
        "nodes_last_hour": node_stats,
        "slowest_recent_spans": slowest,
        "total_spans_last_hour": len(traces),
    }


# ---------------------------------------------------------------------------
# Platform insights — aggregated product signals from event_logs + mastery
# ---------------------------------------------------------------------------

# ── De-identified zone / school view for KSTI (admin only) ──────────────────
_ZONE_MIN_CELL = 5  # counts below this are shown as "<5" (k-anonymity)


def _paged(make_query, page: int = 1000, cap: int = 100000) -> list:
    out: list = []
    while len(out) < cap:
        chunk = make_query().range(len(out), len(out) + page - 1).execute().data or []
        out += chunk
        if len(chunk) < page:
            break
    return out


class SchoolZoneRequest(BaseModel):
    school: str = Field(min_length=1, max_length=200)
    zone: str = Field(default="", max_length=80)  # empty clears the zone


@app.put("/admin/school_zone")
async def admin_set_school_zone(req: SchoolZoneRequest, _admin: str = Depends(require_admin)):
    school, zone = req.school.strip(), req.zone.strip()
    if zone:
        await asyncio.to_thread(lambda: supabase.table("school_zones").upsert(
            {"school": school, "zone": zone, "updated_at": datetime.now(timezone.utc).isoformat()},
            on_conflict="school").execute())
    else:
        await asyncio.to_thread(lambda: supabase.table("school_zones").delete().eq("school", school).execute())
    return {"ok": True}


@app.get("/admin/zone_summary")
async def admin_zone_summary(days: int = 30, _admin: str = Depends(require_admin)):
    """Per school and per zone: teachers, students, active students, answers and question reviews.
    No names. Student counts under 5 are masked."""
    days = max(1, min(days, 365))
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    profiles = await asyncio.to_thread(lambda: _paged(lambda: supabase.table("profiles").select("id,role,school").order("id")))
    zones = {r["school"]: r["zone"] for r in (await asyncio.to_thread(
        lambda: supabase.table("school_zones").select("school,zone").execute())).data or []}
    events = await asyncio.to_thread(lambda: _paged(
        lambda: supabase.table("event_logs").select("student_id").gte("created_at", since).order("id")))
    reviews = await asyncio.to_thread(lambda: _paged(
        lambda: supabase.table("question_reviews").select("reviewer_id,action").order("id")))

    school_of = {p["id"]: (p.get("school") or "").strip() or "(no school set)" for p in profiles}
    answers: Dict[str, int] = {}
    for e in events:
        answers[e["student_id"]] = answers.get(e["student_id"], 0) + 1

    schools: Dict[str, dict] = {}
    def _s(name: str) -> dict:
        return schools.setdefault(name, {"school": name, "zone": zones.get(name) or "(unassigned)",
                                         "teachers": 0, "students": 0, "active_students": 0,
                                         "answers": 0, "reviews": 0, "reviewers": set()})
    for p in profiles:
        sc = _s(school_of[p["id"]])
        if p["role"] == "student":
            sc["students"] += 1
            if p["id"] in answers:
                sc["active_students"] += 1
                sc["answers"] += answers[p["id"]]
        elif p["role"] == "teacher":
            sc["teachers"] += 1
    for r in reviews:
        sc = _s(school_of.get(r["reviewer_id"], "(no school set)"))
        sc["reviews"] += 1
        sc["reviewers"].add(r["reviewer_id"])

    def _mask(n: int):
        return "<5" if 0 < n < _ZONE_MIN_CELL else n

    zone_rows: Dict[str, dict] = {}
    for sc in schools.values():
        z = zone_rows.setdefault(sc["zone"], {"zone": sc["zone"], "schools": 0, "teachers": 0, "students": 0,
                                              "active_students": 0, "answers": 0, "reviews": 0, "reviewers": 0})
        z["schools"] += 1
        for k in ("teachers", "students", "active_students", "answers", "reviews"):
            z[k] += sc[k]
        z["reviewers"] += len(sc["reviewers"])
    out_schools = [{**{k: v for k, v in sc.items() if k != "reviewers"}, "reviewers": len(sc["reviewers"]),
                    "students": _mask(sc["students"]), "active_students": _mask(sc["active_students"]),
                    "answers": sc["answers"] if sc["students"] >= _ZONE_MIN_CELL else "<5 students"}
                   for sc in schools.values()]
    out_schools.sort(key=lambda r: (r["zone"], r["school"]))
    out_zones = []
    for z in sorted(zone_rows.values(), key=lambda r: r["zone"]):
        small = z["students"] < _ZONE_MIN_CELL
        out_zones.append({**z, "students": _mask(z["students"]), "active_students": _mask(z["active_students"]),
                          "answers": "<5 students" if small else z["answers"]})
    return {"days": days, "zones": out_zones, "schools": out_schools}


# ── KSTI KPIs + champion certification (admin) ──────────────────────────────
class CertifyRequest(BaseModel):
    user_id: str
    agreement_pct: Optional[int] = Field(default=None, ge=0, le=100)
    revoke: bool = False


@app.put("/admin/champion_certification")
async def admin_certify_champion(req: CertifyRequest, admin_uid: str = Depends(require_admin)):
    if req.revoke:
        await asyncio.to_thread(lambda: supabase.table("champion_certifications").delete().eq("user_id", req.user_id).execute())
    else:
        await asyncio.to_thread(lambda: supabase.table("champion_certifications").upsert(
            {"user_id": req.user_id, "certified_by": admin_uid, "agreement_pct": req.agreement_pct,
             "certified_at": datetime.now(timezone.utc).isoformat()}, on_conflict="user_id").execute())
    return {"ok": True}


@app.get("/admin/ksti_kpis")
async def admin_ksti_kpis(_admin: str = Depends(require_admin)):
    """The pilot KPIs from the KSTI paper, computed from live data."""
    import statistics
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    certs = await asyncio.to_thread(lambda: supabase.table("champion_certifications").select("user_id").execute())
    cert_ids = [c["user_id"] for c in certs.data or []]
    reviews = await asyncio.to_thread(lambda: _paged(
        lambda: supabase.table("question_reviews").select("reviewer_id,action,created_at").order("id")))
    bank_rows = await asyncio.to_thread(lambda: _paged(
        lambda: supabase.table("topic_anchors").select("question_bank").not_.is_("question_bank", "null").order("id")))
    total_q = reviewed_q = 0
    for r in bank_rows:
        for it in (r.get("question_bank") or []) if isinstance(r.get("question_bank"), list) else []:
            if isinstance(it, dict) and it.get("question"):
                total_q += 1
                reviewed_q += 1 if it.get("review") else 0
    n = len(reviews)
    approved = sum(1 for r in reviews if r["action"] == "approve")

    alerts = await asyncio.to_thread(lambda: _paged(lambda: supabase.table("triage_alerts").select("student_id,first_flagged_at").order("student_id")))
    since = min((a["first_flagged_at"] for a in alerts), default=None)
    tasks = await asyncio.to_thread(lambda: _paged(
        lambda: supabase.table("assigned_tasks").select("student_id,assigned_at").gte("assigned_at", since).order("assigned_at"))) if since else []
    by_student: Dict[str, list] = {}
    for t in tasks:
        by_student.setdefault(t["student_id"], []).append(t["assigned_at"])
    hours, open_n = [], 0
    for a in alerts:
        flagged = datetime.fromisoformat(a["first_flagged_at"].replace("Z", "+00:00"))
        acts = [datetime.fromisoformat(x.replace("Z", "+00:00")) for x in by_student.get(a["student_id"], [])]
        later = [x for x in acts if x >= flagged]
        if later:
            hours.append((min(later) - flagged).total_seconds() / 3600)
        else:
            open_n += 1
    # Teacher weekly active: chatted with the AI controller, reviewed a question, or had a task
    # assigned to one of their students (tasks carry no teacher id, so go through classrooms).
    week_ago = (now - timedelta(days=7)).isoformat()
    teachers = {p["id"] for p in await asyncio.to_thread(lambda: _paged(
        lambda: supabase.table("profiles").select("id").eq("role", "teacher").order("id")))}
    active: set = set()
    chats = await asyncio.to_thread(lambda: _paged(lambda: supabase.table("teacher_chat")
            .select("teacher_id").eq("role", "user").gte("created_at", week_ago).order("created_at")))
    active |= {c["teacher_id"] for c in chats}
    active |= {r["reviewer_id"] for r in reviews if str(r["created_at"]) >= week_ago}
    recent_tasks = await asyncio.to_thread(lambda: _paged(lambda: supabase.table("assigned_tasks")
            .select("student_id").gte("assigned_at", week_ago).order("assigned_at")))
    if recent_tasks:
        t_students = {t["student_id"] for t in recent_tasks}
        cls = await asyncio.to_thread(lambda: _paged(lambda: supabase.table("classrooms").select("id,teacher_id").order("id")))
        owner = {c["id"]: c["teacher_id"] for c in cls}
        members = await asyncio.to_thread(lambda: _paged(
            lambda: supabase.table("classroom_members").select("classroom_id,student_id").order("classroom_id")))
        active |= {owner.get(m["classroom_id"]) for m in members if m["student_id"] in t_students}
    active &= teachers
    return {
        "teachers_total": len(teachers), "teachers_active_7d": len(active),
        "teacher_weekly_active_pct": round(100 * len(active) / len(teachers)) if teachers else None,
        "champions_certified": len(cert_ids),
        "questions_reviewed_this_month": sum(1 for r in reviews if str(r["created_at"]).startswith(month)),
        "questions_reviewed_total": n,
        "bank_reviewed_pct": round(100 * reviewed_q / total_q, 1) if total_q else None,
        "bank_size": total_q,
        "approved_without_correction_pct": round(100 * approved / n) if n else None,
        "alerts_tracked": len(alerts), "alerts_acted": len(hours), "alerts_open": open_n,
        "median_alert_to_action_hours": round(statistics.median(hours), 1) if hours else None,
        "note": "Alert time = first refresh that flagged the student (tracking began 2026-12-11); action = first task assigned afterwards.",
    }


@app.get("/admin/ai_personalization")
async def admin_ai_personalization(_: str = Depends(require_admin)):
    """Per-teacher AI Controller personalization readiness + what's still needed."""
    return {"teachers": await asyncio.to_thread(teacher_memory.readiness_all),
            "targets": teacher_memory.TARGETS}


@app.get("/admin/insights")
async def admin_insights(days: int = 7, _admin: str = Depends(require_admin)):
    """
    Aggregated platform signals: worst topics, stuck students, seed gaps,
    language barrier patterns, provider errors.
    days: lookback window for event_logs (default 7).
    """
    try:
        result = await asyncio.to_thread(run_insights, supabase, days)
        return result
    except Exception as e:
        log_error(e, context="GET /admin/insights")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/admin/feedback_quality")
async def admin_feedback_quality(_admin: str = Depends(require_admin)):
    """
    Return the most recent Feedback Quality audit (dialogic-move distribution of
    the generated teacher intervention notes). Returns {result: null} if never run.
    """
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("feedback_quality_audit")
                .select("result, scripts_analyzed, total_acts, created_at")
                .order("created_at", desc=True)
                .limit(1)
                .execute()
        )
        rows = res.data or []
        if not rows:
            return {"result": None, "created_at": None}
        row = rows[0]
        return {"result": row["result"], "created_at": row["created_at"]}
    except Exception as e:
        log_error(e, context="GET /admin/feedback_quality")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/admin/feedback_quality/run")
async def admin_feedback_quality_run(sample_size: int = 120, _admin: str = Depends(require_admin)):
    """
    Run a fresh Feedback Quality audit over recent intervention notes, store it,
    and return it. Batch job (many short LLM classifications) — call on-demand
    from the admin console or a scheduler, never in the answer hot path.
    """
    try:
        def _audit():
            # Corpus = the richer generated intervention scripts (the dialogic
            # artifacts), not the one-line directive in event_logs.intervention.
            flagged = _generate_intervention_scripts(_get_flagged_students(threshold=2))
            corpus = []
            for s in flagged:
                for field in ("intervention_script", "suggested_activity"):
                    text = (s.get(field) or "").strip()
                    if text:
                        corpus.append({
                            "text": text,
                            "topic": s.get("topic", ""),
                            "error_category": s.get("error_category", ""),
                        })
            return run_feedback_quality_audit(corpus, sample_size)

        result = await asyncio.to_thread(_audit)
        created_at = datetime.now(timezone.utc).isoformat()
        await asyncio.to_thread(
            lambda: supabase.table("feedback_quality_audit").insert({
                "result": result,
                "scripts_analyzed": result.get("scripts_analyzed", 0),
                "total_acts": result.get("total_acts", 0),
                "created_at": created_at,
            }).execute()
        )
        return {"result": result, "created_at": created_at}
    except Exception as e:
        log_error(e, context="POST /admin/feedback_quality/run")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/admin/chat_quality/run")
async def admin_chat_quality_run(sample_size: int = 120, _admin: str = Depends(require_admin)):
    """
    Run a SEDA dialogic-move audit over recent tutor turns from chat_history
    (student-AI dialogue), store the result, and return it.

    This is separate from /admin/feedback_quality/run which audits teacher-facing
    intervention scripts. This endpoint measures whether the SEDA-scaffolded chat
    prompt is actually producing dialogic moves in the student-facing conversation.
    """
    try:
        def _audit():
            # Pull the 200 most recent tutor turns across all students/sessions.
            res = supabase.table("chat_history") \
                .select("content, session_id, lesson_id, student_id") \
                .eq("role", "tutor") \
                .order("created_at", desc=True) \
                .limit(200) \
                .execute()
            corpus = [
                {
                    "text": row["content"],
                    "topic": row.get("lesson_id") or row.get("session_id") or "",
                    "source": "chat",
                }
                for row in (res.data or [])
                if (row.get("content") or "").strip()
            ]
            return run_feedback_quality_audit(corpus, sample_size)

        result = await asyncio.to_thread(_audit)
        created_at = datetime.now(timezone.utc).isoformat()
        try:
            await asyncio.to_thread(
                lambda: supabase.table("feedback_quality_audit").insert({
                    "result": result,
                    "scripts_analyzed": result.get("scripts_analyzed", 0),
                    "total_acts": result.get("total_acts", 0),
                    "created_at": created_at,
                    "corpus_type": "chat",
                }).execute()
            )
        except Exception as db_err:
            # corpus_type column may not exist yet — retry without it.
            print(f"[chat_quality] insert with corpus_type failed ({db_err}), retrying without it")
            await asyncio.to_thread(
                lambda: supabase.table("feedback_quality_audit").insert({
                    "result": result,
                    "scripts_analyzed": result.get("scripts_analyzed", 0),
                    "total_acts": result.get("total_acts", 0),
                    "created_at": created_at,
                }).execute()
            )
        return {"result": result, "created_at": created_at, "corpus_type": "chat"}
    except Exception as e:
        log_error(e, context="POST /admin/chat_quality/run")
        raise HTTPException(status_code=500, detail=str(e))


def _generate_object_lesson(topic: str, subject: str, language: str, question: str, stimulus: str,
                            options: dict | list | None = None, correct_answer: str = "",
                            form_level: int | None = None) -> str:
    """Object-lesson hook for one MCQ (see agents/object_lesson.py). "" on failure."""
    return generate_object_lesson(topic, subject, language, question, stimulus,
                                  options, correct_answer, form_level)


def _generate_prediction(topic: str, subject: str, language: str, object_lesson: str, question: str) -> dict:
    """Generate a prediction challenge (question + 3 options + reveal) for a cached anchor question.
    Returns {} on any failure so callers can skip gracefully."""
    lang_directive = (
        "Write in Bahasa Melayu." if any(k in language.lower() for k in ("malay", "melayu", "bm"))
        else "Write in Mandarin Chinese." if any(k in language.lower() for k in ("cina", "mandarin", "chinese", "中文"))
        else "Write in English."
    )
    prompt = f"""You are creating a prediction challenge for Malaysian secondary students (15-18).

Scenario the student just watched: {object_lesson}
The MCQ about to follow is on: {topic} ({subject})
MCQ question preview: {question[:150]}

Task: Make a prediction challenge based ONLY on the observable scene — do NOT name or label the syllabus concept.

Rules:
- prediction_question: one short question (max 12 words) about what happens in the scene
- prediction_options: exactly 3 short options (max 8 words each), option at prediction_correct_index is correct, the others are plausible misconceptions
- prediction_correct_index: 0, 1, or 2
- prediction_reveal: 1-2 sentences explaining what actually happens (no concept label yet)

{lang_directive}

Return ONLY valid JSON (no markdown):
{{"prediction_question":"...","prediction_options":["...","...","..."],"prediction_correct_index":0,"prediction_reveal":"..."}}"""
    try:
        res = call_llm(prompt, want_json=True, temperature=0.7, max_tokens=400, free_only=True)
        if not res or not res.text:
            return {}
        data = json.loads(res.text) if isinstance(res.text, str) else res.text
        if isinstance(data, list) and data:
            data = data[0]
        # Type-safe field extraction
        pq = data.get("prediction_question") or ""
        po = data.get("prediction_options") or []
        pci = data.get("prediction_correct_index")
        pr = data.get("prediction_reveal") or ""
        if isinstance(pq, dict):
            pq = next((v for v in pq.values() if isinstance(v, str)), "") or str(pq)
        if isinstance(pr, dict):
            pr = next((v for v in pr.values() if isinstance(v, str)), "") or str(pr)
        pq = str(pq).strip()
        pr = str(pr).strip()
        po = [str(o).strip() for o in po] if isinstance(po, list) else []
        pci = int(pci) if pci is not None else 0
        if not pq or len(po) != 3:
            return {}
        return {
            "prediction_question": pq,
            "prediction_options": po,
            "prediction_correct_index": pci,
            "prediction_reveal": pr,
        }
    except Exception as e:
        print(f"[backfill_prediction] LLM error for {topic}: {e}")
        return {}


@app.post("/admin/backfill_object_lessons")
async def admin_backfill_object_lessons(
    limit: int = 50,
    concurrency: int = 4,
    _admin: str = Depends(require_admin),
):
    """Backfill object_lesson into existing topic_anchors rows that are missing it.
    Generates from the cached question text — no full anchor regeneration.
    Call repeatedly (limit rows per call) to spread the LLM cost across requests."""
    import concurrent.futures

    def _fetch_rows():
        return supabase.table("topic_anchors") \
            .select("id,topic,subject,language,form_level,anchor_question") \
            .not_.is_("anchor_question", "null") \
            .limit(limit * 3) \
            .execute()

    rows_res = await asyncio.to_thread(_fetch_rows)
    rows = rows_res.data or []

    # Filter to rows that have a question but no object_lesson
    to_patch = [
        r for r in rows
        if r.get("anchor_question", {}).get("question")
        and not (r.get("anchor_question", {}).get("object_lesson") or "").strip()
    ][:limit]

    patched, failed, skipped = 0, 0, len(rows) - len(to_patch) - (limit * 3 - len(rows) if len(rows) < limit * 3 else 0)

    def _patch_row(row):
        aq = row["anchor_question"]
        ol = _generate_object_lesson(
            topic=row["topic"],
            subject=row.get("subject") or "",
            language=row.get("language") or "English",
            question=aq.get("question") or "",
            stimulus=aq.get("stimulus") or "",
            options=aq.get("options"),
            correct_answer=str(aq.get("correct_answer") or ""),
            form_level=row.get("form_level"),
        )
        if not ol:
            return False
        updated_aq = {**aq, "object_lesson": ol}
        try:
            supabase.table("topic_anchors") \
                .update({"anchor_question": updated_aq}) \
                .eq("topic", row["topic"]) \
                .eq("language", row.get("language") or "English") \
                .eq("form_level", row.get("form_level") or 4) \
                .execute()
            return True
        except Exception as e:
            print(f"[backfill_object_lesson] DB write failed for {row['topic']}: {e}")
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(_patch_row, to_patch))

    patched = sum(1 for r in results if r)
    failed = sum(1 for r in results if not r)
    remaining_estimate = max(0, 444 - patched)

    print(f"[backfill_object_lessons] patched={patched} failed={failed} in this batch")
    return {
        "patched": patched,
        "failed": failed,
        "batch_size": len(to_patch),
        "call_again": len(to_patch) == limit,
    }


@app.post("/admin/digest")
async def admin_digest(days: int = 7, _admin: str = Depends(require_admin)):
    """
    Runs insights and sends a formatted digest to the Telegram admin chat.
    Safe to call manually or from a cron job:
        curl -X POST http://localhost:8000/admin/digest
    """
    try:
        insights = await asyncio.to_thread(run_insights, supabase, days)
        msg = format_digest(insights)
        sent = await asyncio.to_thread(alert_admin, msg)
        return {
            "status": "sent" if sent else "no_telegram_config",
            "digest_preview": msg[:300],
        }
    except Exception as e:
        log_error(e, context="POST /admin/digest")
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# LLM call log — granular per-provider-attempt view
# ---------------------------------------------------------------------------

@app.get("/admin/llm_logs")
async def admin_llm_logs(
    hours: int = 1,
    provider: Optional[str] = None,
    status: Optional[str] = None,
    node: Optional[str] = None,
    limit: int = 200,
    _admin: str = Depends(require_admin),
):
    """
    Returns recent rows from llm_call_logs filtered by time window, provider, status, or node.

    Query params:
      hours    — lookback window (default 1, max 168)
      provider — filter to one provider (Gemini, Cerebras, GroqCloud, OpenRouter, DeepSeek)
      status   — filter to ok | rate_limited | error | no_content
      node     — filter to one agent node
      limit    — max rows returned (default 200, max 1000)
    """
    from datetime import datetime, timezone, timedelta

    hours = min(hours, 168)
    limit = min(limit, 1000)
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()

    try:
        q = (
            supabase.table("llm_call_logs")
            .select("id,trace_id,node,provider,model,role,status,duration_ms,tokens_in,tokens_out,prompt_preview,response_preview,created_at")
            .gte("created_at", cutoff)
            .order("created_at", desc=True)
            .limit(limit)
        )
        if provider:
            q = q.eq("provider", provider)
        if status:
            q = q.eq("status", status)
        if node:
            q = q.eq("node", node)

        res = await asyncio.to_thread(lambda: q.execute())
        rows = res.data or []
    except Exception as e:
        log_error(e, context="GET /admin/llm_logs")
        raise HTTPException(status_code=500, detail=str(e))

    # Aggregate summary alongside raw rows
    from collections import defaultdict
    by_provider: dict = defaultdict(lambda: {"calls": 0, "ok": 0, "errors": 0, "tokens_in": 0, "tokens_out": 0, "total_ms": 0.0})
    for r in rows:
        p = r.get("provider", "unknown")
        by_provider[p]["calls"] += 1
        if r.get("status") == "ok":
            by_provider[p]["ok"] += 1
        elif r.get("status") in ("error", "rate_limited"):
            by_provider[p]["errors"] += 1
        by_provider[p]["tokens_in"] += r.get("tokens_in") or 0
        by_provider[p]["tokens_out"] += r.get("tokens_out") or 0
        by_provider[p]["total_ms"] += r.get("duration_ms") or 0.0

    summary = {}
    for prov, stats in by_provider.items():
        summary[prov] = {
            **stats,
            "avg_ms": round(stats["total_ms"] / max(stats["calls"], 1), 1),
            "success_rate_pct": round(stats["ok"] / max(stats["calls"], 1) * 100, 1),
        }

    return {
        "window_hours": hours,
        "total_rows": len(rows),
        "summary_by_provider": summary,
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# Telegram webhook — Telegram servers POST here for every inbound message
# ---------------------------------------------------------------------------

@app.post("/webhook/telegram")
async def telegram_webhook(
    background_tasks: BackgroundTasks,
    request: Request,
):
    """
    Receives inbound Telegram messages (JSON POST from Telegram servers).
    Register with: GET https://api.telegram.org/bot<TOKEN>/setWebhook?url=<HOST>/webhook/telegram&secret_token=<TELEGRAM_WEBHOOK_SECRET>
    Only the admin chat is answered: replies contain class data.
    """
    secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
    admin_chat = os.getenv("TELEGRAM_ADMIN_CHAT_ID", "")
    if not secret or not admin_chat:
        return {"ok": True}
    if not hmac.compare_digest(request.headers.get("x-telegram-bot-api-secret-token", ""), secret):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        body = await request.json()
    except Exception:
        return {"ok": True}

    message = body.get("message") or body.get("edited_message")
    if not message:
        return {"ok": True}

    chat_id = message["chat"]["id"]
    if str(chat_id) != admin_chat:
        return {"ok": True}
    cmd = (message.get("text") or "").strip()
    cmd_lower = cmd.lower()

    if cmd_lower in ("help", "/help", "?", "menu", "hi", "hello", "/start"):
        reply = _wa_help()
    elif cmd_lower in ("report", "/report", "class", "overview"):
        reply = _wa_report()
    elif cmd_lower in ("struggling", "/struggling", "flagged", "alerts"):
        reply = _wa_struggling()
    elif cmd_lower in ("leaderboard", "/leaderboard"):
        reply = _wa_leaderboard()
    elif cmd_lower.startswith("quiz ") or cmd_lower.startswith("/quiz "):
        reply = _wa_quiz(cmd.split(" ", 1)[1].strip())
    elif cmd_lower.startswith("lesson ") or cmd_lower.startswith("/lesson "):
        reply = _wa_lesson(cmd.split(" ", 1)[1].strip())
    elif cmd_lower.startswith("plan ") or cmd_lower.startswith("/plan "):
        reply = _wa_plan(cmd.split(" ", 1)[1].strip(), background_tasks)
    elif cmd_lower.startswith("mastery ") or cmd_lower.startswith("/mastery "):
        reply = _wa_mastery(cmd.split(" ", 1)[1].strip())
    else:
        reply = "Unknown command. Send /help to see all commands."

    send_telegram(chat_id, reply)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Daily digest scheduler — fires at 08:00 MYT (00:00 UTC) every day
# ---------------------------------------------------------------------------

async def _daily_digest_loop():
    """Background task: send a Telegram digest every day at 08:00 MYT."""
    from datetime import datetime, timezone, timedelta
    import logging
    MYT = timezone(timedelta(hours=8))

    while True:
        now = datetime.now(MYT)
        # Next 08:00 MYT
        target = now.replace(hour=8, minute=0, second=0, microsecond=0)
        if now >= target:
            target += timedelta(days=1)
        sleep_secs = (target - now).total_seconds()
        await asyncio.sleep(sleep_secs)

        try:
            insights = await asyncio.to_thread(run_insights, supabase, 7)
            msg = format_digest(insights)
            await asyncio.to_thread(alert_admin, msg)
            logging.getLogger("kuasaprestij").info("Daily digest sent.")
        except Exception as exc:
            logging.getLogger("kuasaprestij").error(f"Daily digest failed: {exc}")


async def _warmup_caches():
    """Bulk-load all topic_anchors into memory so every Q1 serve is a cache hit."""
    try:
        count = await asyncio.to_thread(lambda: _ac.bulk_warm(supabase))
        print(f"[Startup] Anchor cache warmed: {count} rows")
    except Exception as e:
        print(f"[Startup] Anchor cache warmup failed (non-fatal): {e}")


@app.on_event("startup")
async def _start_digest_scheduler():
    # Every Supabase and LLM call runs through asyncio.to_thread. The default pool is
    # min(32, CPUs + 4) = 8 here, so 8 slow LLM calls stalled every DB read behind them.
    # Kept below the 64-connection Supabase pool in agents/db_client.py.
    import concurrent.futures
    asyncio.get_running_loop().set_default_executor(
        concurrent.futures.ThreadPoolExecutor(max_workers=48, thread_name_prefix="io")
    )
    asyncio.create_task(_warmup_caches())
    asyncio.create_task(_run_singletons_when_leader())


_leader_lock_fd = None


async def _run_singletons_when_leader():
    """With several uvicorn workers, only one may send the Telegram digest and sweep
    live rounds. The OS frees the flock when its holder dies, so another worker takes over."""
    global _leader_lock_fd
    import fcntl
    # Workers of one server share their uvicorn parent, so the lock is per server and a
    # test API started from this repo can't take leadership from the live one.
    fd = open(f"/tmp/kuasaprestij-api-leader-{os.getppid()}.lock", "w")
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            await asyncio.sleep(30)
    _leader_lock_fd = fd
    print(f"[Startup] pid {os.getpid()} runs the digest and the live round sweeper")
    asyncio.create_task(_daily_digest_loop())
    asyncio.create_task(_live_round_sweeper())


# ── Coin & Perk Endpoints ─────────────────────────────────────────────────────

@app.get("/student/coins/{student_id}")
async def get_student_coins(student_id: str):
    safe = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    balance = await _get_balance(safe)
    return {"student_id": safe, "balance": balance}


@app.get("/student/perks/{student_id}")
async def get_student_perks(student_id: str):
    safe = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("student_perks")
                .select("perk_type,quantity")
                .eq("student_id", safe)
                .gt("quantity", 0)
                .execute()
        )
        perks = res.data or []
    except Exception:
        perks = []
    return {"student_id": safe, "perks": perks}


class PerkPurchaseRequest(BaseModel):
    student_id: str
    perk_type: str
    quantity: int = 1


@app.post("/perks/purchase")
async def purchase_perk(req: PerkPurchaseRequest):
    safe = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    perk_def = PERK_CATALOG.get(req.perk_type)
    if not perk_def:
        raise HTTPException(status_code=422, detail=f"Unknown perk: {req.perk_type}")

    qty = max(1, min(req.quantity, 3))
    total_cost = perk_def["cost"] * qty

    balance = await _get_balance(safe)
    if balance < total_cost:
        raise HTTPException(status_code=400, detail=f"Need {total_cost} coins, have {balance}.")

    current_qty = 0
    try:
        existing = await asyncio.to_thread(
            lambda: supabase.table("student_perks")
                .select("quantity").eq("student_id", safe).eq("perk_type", req.perk_type).execute()
        )
        current_qty = int(existing.data[0]["quantity"] or 0) if existing.data else 0
    except Exception as e:
        print(f"[Perks] qty check failed: {e}")

    if current_qty + qty > perk_def["max_qty"]:
        raise HTTPException(
            status_code=400,
            detail=f"Max {perk_def['max_qty']} allowed. You own {current_qty}.",
        )

    await _award_coins(safe, -total_cost, "perk_purchase", {"perk_type": req.perk_type, "qty": qty})

    try:
        await asyncio.to_thread(
            lambda: supabase.table("student_perks").upsert(
                {"student_id": safe, "perk_type": req.perk_type, "quantity": current_qty + qty},
                on_conflict="student_id,perk_type",
            ).execute()
        )
    except Exception as e:
        await _award_coins(safe, total_cost, "purchase_refund", {"perk_type": req.perk_type})
        raise HTTPException(status_code=500, detail=f"Inventory update failed: {e}")

    new_balance = await _get_balance(safe)
    return {"success": True, "perk_type": req.perk_type, "quantity_purchased": qty, "new_balance": new_balance}


class PerkUseRequest(BaseModel):
    student_id: str
    perk_type: str
    session_id: Optional[str] = None
    topic: Optional[str] = None
    subject: Optional[str] = None


@app.post("/perks/use")
async def use_perk(req: PerkUseRequest):
    safe = "00000000-0000-0000-0000-000000000001" if req.student_id == "undefined" else req.student_id
    if req.perk_type not in PERK_CATALOG:
        raise HTTPException(status_code=422, detail=f"Unknown perk: {req.perk_type}")

    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("student_perks")
                .select("id,quantity").eq("student_id", safe).eq("perk_type", req.perk_type).execute()
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    current_qty = int(res.data[0]["quantity"] or 0) if res.data else 0
    if current_qty < 1:
        raise HTTPException(status_code=400, detail=f"No {req.perk_type} perks remaining.")

    row_id = res.data[0]["id"]
    new_qty = current_qty - 1
    try:
        await asyncio.to_thread(
            lambda: supabase.table("student_perks").update({"quantity": new_qty}).eq("id", row_id).execute()
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    if req.perk_type == "skip_question":
        try:
            await asyncio.to_thread(
                lambda: supabase.table("question_skips").insert({
                    "student_id": safe,
                    "session_id": req.session_id,
                    "topic": req.topic,
                    "subject": req.subject,
                }).execute()
            )
        except Exception as e:
            print(f"[Perks] skip log failed (non-fatal): {e}")

    return {"success": True, "perk_type": req.perk_type, "remaining_quantity": new_qty}


@app.get("/teacher/skips")
async def get_teacher_skips(limit: int = 50, teacher_uid: str = Depends(_teacher_auth)):
    """Question skip log for the caller's students — who skipped what and when."""
    ids = await _teacher_student_ids(teacher_uid)
    if ids is not None and not ids:
        return {"skips": []}
    try:
        q = supabase.table("question_skips").select("student_id,topic,subject,skipped_at")
        if ids is not None:
            q = q.in_("student_id", sorted(ids))
        rows = (
            q
                .order("skipped_at", desc=True)
                .limit(limit)
                .execute()
                .data or []
        )
        return {"skips": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────────────────────────────────────
# Google Classroom Integration
# ─────────────────────────────────────────────────────────────────────────────

try:
    from agents.google_classroom_agent import (
        configured as gc_configured,
        create_auth_url,
        exchange_code,
        list_courses,
        list_course_students,
        push_grades as gc_push_grades,
        FRONTEND_URL as GC_FRONTEND_URL,
    )
    _GC_AVAILABLE = True
except ImportError:
    _GC_AVAILABLE = False


def _gc_unavailable():
    raise HTTPException(503, "Google Classroom packages not installed (pip install google-auth-oauthlib google-api-python-client)")


def _gc_not_configured():
    raise HTTPException(503, "GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set in environment")


@app.post("/google/auth_url")
async def google_auth_url(request: Request):
    """Return the Google OAuth URL for the calling teacher. Requires Supabase Bearer token."""
    if not _GC_AVAILABLE:
        _gc_unavailable()
    if not gc_configured():
        _gc_not_configured()
    teacher_id = await _require_teacher_id(request)
    url = await asyncio.to_thread(create_auth_url, teacher_id)
    return {"url": url}


async def _require_teacher_id(request: Request) -> str:
    """Verify Supabase JWT and return the user's UUID."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(401, "Missing Authorization header")
    token = auth_header.split(" ", 1)[1]
    uid = await _token_uid(token)
    if not uid:
        raise HTTPException(401, "Invalid or expired token")
    return uid


@app.get("/google/callback")
async def google_callback(code: str = "", state: str = "", error: str = ""):
    """OAuth 2.0 callback from Google. Stores tokens and redirects teacher to frontend."""
    from fastapi.responses import RedirectResponse
    if not _GC_AVAILABLE:
        return RedirectResponse(f"{GC_FRONTEND_URL if _GC_AVAILABLE else '/teacher'}?google_error=packages_missing")

    if error or not code:
        return RedirectResponse(f"{GC_FRONTEND_URL}?google_error={error or 'no_code'}")

    teacher_id = state
    try:
        token_data = await asyncio.to_thread(exchange_code, code)
        await asyncio.to_thread(
            lambda: supabase.table("google_tokens").upsert(
                {
                    "user_id": teacher_id,
                    "access_token": token_data["access_token"],
                    "refresh_token": token_data.get("refresh_token"),
                    "token_expiry": token_data.get("token_expiry"),
                    "scopes": token_data.get("scopes", []),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="user_id",
            ).execute()
        )
        return RedirectResponse(f"{GC_FRONTEND_URL}?google_connected=1")
    except Exception as exc:
        return RedirectResponse(f"{GC_FRONTEND_URL}?google_error={str(exc)[:80]}")


@app.get("/google/status")
async def google_status(request: Request):
    """Check if the calling teacher has connected their Google account."""
    teacher_id = await _require_teacher_id(request)
    row = await asyncio.to_thread(
        lambda: supabase.table("google_tokens")
        .select("user_id, token_expiry, updated_at")
        .eq("user_id", teacher_id)
        .maybe_single()
        .execute()
    )
    # maybe_single() returns None (not an empty result) when there is no row.
    connected = bool(row and row.data)
    return {"connected": connected, "updated_at": row.data.get("updated_at") if connected else None}


@app.get("/google/courses")
async def google_courses(request: Request):
    """List the teacher's active Google Classroom courses."""
    if not _GC_AVAILABLE:
        _gc_unavailable()
    teacher_id = await _require_teacher_id(request)
    token_row = await asyncio.to_thread(
        lambda: supabase.table("google_tokens").select("*").eq("user_id", teacher_id).maybe_single().execute()
    )
    if not (token_row and token_row.data):
        raise HTTPException(401, "Google account not connected. Call /google/auth_url first.")
    courses = await asyncio.to_thread(list_courses, token_row.data)
    return {"courses": courses}


class ImportRosterRequest(BaseModel):
    google_course_id: str
    classroom_id: str


@app.post("/google/import_roster")
async def google_import_roster(body: ImportRosterRequest, request: Request):
    """
    Import students from a Google Classroom course into a KuasaPrestij classroom.
    Matches by email against auth.users. Returns enrolled + unmatched lists.
    """
    if not _GC_AVAILABLE:
        _gc_unavailable()
    teacher_id = await _require_teacher_id(request)

    token_row = await asyncio.to_thread(
        lambda: supabase.table("google_tokens").select("*").eq("user_id", teacher_id).maybe_single().execute()
    )
    if not (token_row and token_row.data):
        raise HTTPException(401, "Google account not connected.")

    google_students = await asyncio.to_thread(
        list_course_students, token_row.data, body.google_course_id
    )

    # Build email → user_id map via auth admin API
    all_users_resp = await asyncio.to_thread(lambda: supabase.auth.admin.list_users())
    email_to_uid: dict[str, str] = {}
    if all_users_resp:
        users = all_users_resp if isinstance(all_users_resp, list) else getattr(all_users_resp, "users", [])
        for u in users:
            email = getattr(u, "email", None) or (u.get("email") if isinstance(u, dict) else None)
            uid = getattr(u, "id", None) or (u.get("id") if isinstance(u, dict) else None)
            if email and uid:
                email_to_uid[email.lower()] = str(uid)

    enrolled = []
    unmatched = []
    for gs in google_students:
        uid = email_to_uid.get(gs["email"].lower())
        if uid:
            try:
                await asyncio.to_thread(
                    lambda _uid=uid: supabase.table("classroom_members").upsert(
                        {"classroom_id": body.classroom_id, "student_id": _uid},
                        on_conflict="classroom_id,student_id",
                    ).execute()
                )
                enrolled.append({"email": gs["email"], "full_name": gs["full_name"], "user_id": uid})
            except Exception:
                unmatched.append({**gs, "reason": "enroll_failed"})
        else:
            unmatched.append({**gs, "reason": "no_account"})

    # Save the link
    await asyncio.to_thread(
        lambda: supabase.table("classroom_google_links").upsert(
            {"classroom_id": body.classroom_id, "google_course_id": body.google_course_id},
            on_conflict="classroom_id",
        ).execute()
    )

    return {"enrolled": enrolled, "unmatched": unmatched}


class LinkCourseRequest(BaseModel):
    classroom_id: str
    google_course_id: str
    google_course_name: str = ""


@app.post("/google/link_course")
async def google_link_course(body: LinkCourseRequest, request: Request):
    """Save the classroom ↔ Google course mapping without importing students."""
    await _require_teacher_id(request)
    await asyncio.to_thread(
        lambda: supabase.table("classroom_google_links").upsert(
            {
                "classroom_id": body.classroom_id,
                "google_course_id": body.google_course_id,
                "google_course_name": body.google_course_name,
            },
            on_conflict="classroom_id",
        ).execute()
    )
    return {"ok": True}


class PushGradesRequest(BaseModel):
    classroom_id: str


@app.post("/google/push_grades")
async def google_push_grades(body: PushGradesRequest, request: Request):
    """
    Push each student's average mastery score (from dskp_mastery) to Google Classroom
    as a grade on the 'KuasaPrestij Progress' assignment (created if absent).
    """
    if not _GC_AVAILABLE:
        _gc_unavailable()
    teacher_id = await _require_teacher_id(request)

    token_row = await asyncio.to_thread(
        lambda: supabase.table("google_tokens").select("*").eq("user_id", teacher_id).maybe_single().execute()
    )
    if not (token_row and token_row.data):
        raise HTTPException(401, "Google account not connected.")

    link_row = await asyncio.to_thread(
        lambda: supabase.table("classroom_google_links")
        .select("google_course_id")
        .eq("classroom_id", body.classroom_id)
        .maybe_single()
        .execute()
    )
    if not (link_row and link_row.data):
        raise HTTPException(400, "Classroom not linked to a Google Classroom course.")
    google_course_id = link_row.data["google_course_id"]

    # Fetch classroom members
    members_resp = await asyncio.to_thread(
        lambda: supabase.table("classroom_members")
        .select("student_id")
        .eq("classroom_id", body.classroom_id)
        .execute()
    )
    student_ids = [m["student_id"] for m in (members_resp.data or [])]
    if not student_ids:
        return {"succeeded": 0, "failed": 0, "reason": "no_students"}

    # Fetch mastery scores and average per student
    mastery_resp = await asyncio.to_thread(
        lambda: supabase.table("dskp_mastery")
        .select("student_id, mastery_score")
        .in_("student_id", student_ids)
        .execute()
    )
    from collections import defaultdict
    totals: dict[str, list[float]] = defaultdict(list)
    for row in (mastery_resp.data or []):
        totals[row["student_id"]].append(float(row.get("mastery_score", 0)))
    avg_mastery: dict[str, float] = {sid: (sum(v) / len(v) * 100) for sid, v in totals.items()}

    # Get Google user IDs by matching emails via auth admin
    all_users_resp = await asyncio.to_thread(lambda: supabase.auth.admin.list_users())
    uid_to_email: dict[str, str] = {}
    if all_users_resp:
        users = all_users_resp if isinstance(all_users_resp, list) else getattr(all_users_resp, "users", [])
        for u in users:
            email = getattr(u, "email", None) or (u.get("email") if isinstance(u, dict) else None)
            uid = getattr(u, "id", None) or (u.get("id") if isinstance(u, dict) else None)
            if email and uid:
                uid_to_email[str(uid)] = email

    # Get Google students for this course to map email → google_user_id
    google_students = await asyncio.to_thread(
        list_course_students, token_row.data, google_course_id
    )
    email_to_google_uid = {s["email"].lower(): s["google_user_id"] for s in google_students}

    grades = []
    for sid in student_ids:
        email = uid_to_email.get(sid, "")
        google_uid = email_to_google_uid.get(email.lower(), "")
        pct = avg_mastery.get(sid, 0.0)
        if google_uid:
            grades.append({"google_user_id": google_uid, "mastery_pct": pct})

    if not grades:
        return {"succeeded": 0, "failed": 0, "reason": "no_matched_google_accounts"}

    result = await asyncio.to_thread(gc_push_grades, token_row.data, google_course_id, grades)

    # Update last_synced_at
    await asyncio.to_thread(
        lambda: supabase.table("classroom_google_links")
        .update({"last_synced_at": datetime.now(timezone.utc).isoformat()})
        .eq("classroom_id", body.classroom_id)
        .execute()
    )
    return result


@app.delete("/google/disconnect")
async def google_disconnect(request: Request):
    """Remove the teacher's stored Google tokens."""
    teacher_id = await _require_teacher_id(request)
    await asyncio.to_thread(
        lambda: supabase.table("google_tokens").delete().eq("user_id", teacher_id).execute()
    )
    return {"ok": True}


@app.get("/question_history/{student_id}")
async def get_question_history(
    student_id: str,
    subject: Optional[str] = None,
    topic: Optional[str] = None,
    limit: int = 40,
    offset: int = 0,
):
    """Return the student's answered question history for the audit overlay.

    Each row contains the full question snapshot (text, options, correct answer,
    student's answer, feedback) so it can be rendered read-only in the UI.
    Ordered most-recent first.
    """
    safe_id = "00000000-0000-0000-0000-000000000001" if student_id == "undefined" else student_id
    limit = min(max(limit, 1), 100)
    try:
        q = (
            supabase.table("event_logs")
            .select(
                "id, topic, subject, kbat_level, is_correct, created_at, "
                "question_text, question_type, options_json, correct_answer, "
                "student_answer, feedback_text, error_category, root_cause, "
                "time_spent_seconds, session_id"
            )
            .eq("student_id", safe_id)
            .not_.is_("question_text", "null")
            .order("created_at", desc=True)
        )
        if subject:
            q = q.eq("subject", subject)
        if topic:
            q = q.eq("topic", topic)
        res = await asyncio.to_thread(lambda: q.range(offset, offset + limit - 1).execute())
        rows = res.data or []
        return {"total": len(rows), "offset": offset, "limit": limit, "records": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/class_question_history")
async def get_class_question_history(
    subject: Optional[str] = None,
    topic: Optional[str] = None,
    limit: int = 60,
    offset: int = 0,
    teacher_uid: str = Depends(_teacher_auth),
):
    """Teacher audit: recent question history across the caller's students for a subject/topic.

    Returns the same shape as /question_history/{student_id} but adds student_id
    so the teacher can group or filter by student.
    """
    limit = min(max(limit, 1), 100)
    ids = await _teacher_student_ids(teacher_uid)
    if ids is not None and not ids:
        return {"total": 0, "offset": offset, "limit": limit, "records": []}
    try:
        q = (
            supabase.table("event_logs")
            .select(
                "id, student_id, topic, subject, kbat_level, is_correct, created_at, "
                "question_text, question_type, options_json, correct_answer, "
                "student_answer, feedback_text, error_category, time_spent_seconds"
            )
            .not_.is_("question_text", "null")
            .order("created_at", desc=True)
        )
        if ids is not None:
            q = q.in_("student_id", sorted(ids))
        if subject:
            q = q.eq("subject", subject)
        if topic:
            q = q.eq("topic", topic)
        res = await asyncio.to_thread(lambda: q.range(offset, offset + limit - 1).execute())
        rows = res.data or []
        return {"total": len(rows), "offset": offset, "limit": limit, "records": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def require_any_auth(authorization: Optional[str] = Header(default=None)) -> tuple:
    """Validate any authenticated user. Returns (uid, role)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    uid = await _token_uid(token)
    if not uid:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("profiles").select("role").eq("id", uid).single().execute()
        )
        role = (res.data or {}).get("role", "student")
    except Exception:
        role = "student"
    return uid, role


@app.get("/content_library")
async def content_library(
    subject: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 60,
    auth: tuple = Depends(require_any_auth),
):
    """Content library: returns cached questions and slides scoped to the caller's role.

    - student: their own event_log question history + generated_lessons for their topics
    - teacher/admin: topic_anchors + generated_lessons (admin sees all; teacher filtered by classroom subjects)
    """
    limit = min(max(limit, 1), 200)
    uid, role = auth
    questions: list = []
    slides: list = []

    try:
        if role == "admin":
            q_res = await asyncio.to_thread(
                lambda: supabase.table("topic_anchors")
                .select("id,topic,subject,language,form_level,question_bank,mnemonic_lyrics,created_at")
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            questions = q_res.data or []

            l_res = await asyncio.to_thread(
                lambda: supabase.table("generated_lessons")
                .select("id,topic,subject,form_level,language,title,created_at")
                .is_("owner_id", "null")
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            slides = l_res.data or []

        elif role == "teacher":
            cls_res = await asyncio.to_thread(
                lambda: supabase.table("classrooms").select("id,subject").eq("teacher_id", uid).execute()
            )
            classrooms = cls_res.data or []
            subjects = list({c.get("subject") for c in classrooms if c.get("subject")})

            if subjects:
                q_res = await asyncio.to_thread(
                    lambda: supabase.table("topic_anchors")
                    .select("id,topic,subject,language,form_level,question_bank,mnemonic_lyrics,created_at")
                    .in_("subject", subjects)
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
                questions = q_res.data or []

                l_res = await asyncio.to_thread(
                    lambda: supabase.table("generated_lessons")
                    .select("id,topic,subject,form_level,language,title,created_at")
                    .is_("owner_id", "null")
                    .in_("subject", subjects)
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
                slides = l_res.data or []

        else:
            # Student: past questions from event_logs + slides for their studied topics
            log_res = await asyncio.to_thread(
                lambda: supabase.table("event_logs")
                .select("topic,subject,question_text,question_type,options_json,correct_answer,is_correct,created_at")
                .eq("student_id", uid)
                .not_.is_("question_text", "null")
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            logs = log_res.data or []

            seen_q: set = set()
            topics: set = set()
            for log in logs:
                qt = (log.get("question_text") or "").strip()
                topic = log.get("topic") or ""
                if topic:
                    topics.add(topic)
                if qt and qt not in seen_q:
                    seen_q.add(qt)
                    questions.append({
                        "topic": topic,
                        "subject": log.get("subject"),
                        "question_text": qt,
                        "question_type": log.get("question_type"),
                        "options_json": log.get("options_json"),
                        "correct_answer": log.get("correct_answer"),
                        "is_correct": log.get("is_correct"),
                        "created_at": log.get("created_at"),
                    })

            if topics:
                topic_list = list(topics)[:30]
                l_res = await asyncio.to_thread(
                    lambda: supabase.table("generated_lessons")
                    .select("id,topic,subject,form_level,language,title,created_at")
                    .is_("owner_id", "null")
                    .in_("topic", topic_list)
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
                slides = l_res.data or []

        # Text search across topic + subject + title
        if search:
            s = search.lower()
            questions = [
                q for q in questions
                if s in (q.get("topic") or "").lower()
                or s in (q.get("subject") or "").lower()
                or s in (q.get("question_text") or "").lower()
            ]
            slides = [
                sl for sl in slides
                if s in (sl.get("topic") or "").lower()
                or s in (sl.get("subject") or "").lower()
                or s in (sl.get("title") or "").lower()
            ]

        if subject:
            questions = [q for q in questions if q.get("subject") == subject]
            slides = [sl for sl in slides if sl.get("subject") == subject]

        return {"questions": questions, "slides": slides, "role": role}

    except Exception as e:
        log_error(e, context="GET /content_library")
        raise HTTPException(status_code=500, detail=str(e))


# ── Platform Integrations (admin-only connector CRUD) ────────────────────────

class IntegrationIn(BaseModel):
    name: str
    connection_type: str = "rest"      # "rest" | "postgres"
    # REST fields
    base_url: str = ""
    api_key: str = ""
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    field_map: dict = {}
    # Direct-TCP (Postgres) fields
    db_host: Optional[str] = None
    db_port: Optional[int] = None
    db_name: Optional[str] = None
    db_user: Optional[str] = None
    db_password: Optional[str] = None
    db_query: Optional[str] = None
    enabled: bool = True


def _mask_key(key: str) -> str:
    return ("••••••••" + key[-4:]) if len(key) > 4 else "••••"


@app.get("/admin/integrations")
async def list_integrations(_admin: str = Depends(require_admin)):
    res = await asyncio.to_thread(
        lambda: supabase.table("platform_integrations").select("*").order("created_at").execute()
    )
    rows = res.data or []
    for row in rows:
        row["api_key"] = _mask_key(row.get("api_key", ""))
    return rows


@app.post("/admin/integrations")
async def create_integration(body: IntegrationIn, _admin: str = Depends(require_admin)):
    res = await asyncio.to_thread(
        lambda: supabase.table("platform_integrations").insert(body.dict()).execute()
    )
    row = (res.data or [{}])[0]
    row["api_key"] = _mask_key(row.get("api_key", ""))
    return row


@app.put("/admin/integrations/{integration_id}")
async def update_integration(
    integration_id: str, body: IntegrationIn, _admin: str = Depends(require_admin)
):
    data = body.dict()
    if data.get("api_key", "").startswith("••"):
        data.pop("api_key")
    res = await asyncio.to_thread(
        lambda: supabase.table("platform_integrations")
            .update(data)
            .eq("id", integration_id)
            .execute()
    )
    row = (res.data or [{}])[0]
    row["api_key"] = _mask_key(row.get("api_key", ""))
    return row


@app.delete("/admin/integrations/{integration_id}")
async def delete_integration(integration_id: str, _admin: str = Depends(require_admin)):
    await asyncio.to_thread(
        lambda: supabase.table("platform_integrations")
            .delete()
            .eq("id", integration_id)
            .execute()
    )
    return {"ok": True}


class ImportStudentsRequest(BaseModel):
    selected_classes: Optional[List[str]] = None  # None = import all classes


@app.post("/admin/integrations/{integration_id}/import-students")
async def import_students_from_staging(
    integration_id: str,
    body: ImportStudentsRequest = ImportStudentsRequest(),
    _admin: str = Depends(require_admin),
):
    """
    Read rows from integration_staging and upsert them into the students table.
    MoEIS field mapping:
      names         -> full_name
      kodtingkatan  -> grade_level
      nokp          -> external_id  (dedup key)
      idkelas, namakelas, alirankelas, bidangkelas, kod_sekolah, nama_sekolah, taggingoku
                    -> metadata JSONB
    Groups students by namakelas and returns a class summary.
    If selected_classes is provided, only rows whose namakelas is in that list are imported.
    """
    res = await asyncio.to_thread(
        lambda: supabase.table("integration_staging")
            .select("row_data")
            .eq("integration_id", integration_id)
            .execute()
    )
    all_rows = [r["row_data"] for r in (res.data or [])]
    if not all_rows:
        return {"ok": False, "error": "No staged data found. Pull data first."}

    if body.selected_classes is not None:
        allowed = set(body.selected_classes)
        def _class_key(r: dict) -> str:
            namakelas = str(r.get("namakelas") or "").strip()
            kod = str(r.get("kod_sekolah") or "").strip()
            return f"{namakelas} · {kod}" if kod else namakelas
        rows = [r for r in all_rows if _class_key(r) in allowed]
    else:
        rows = all_rows

    imported = 0
    skipped = 0
    classes: dict[str, int] = {}

    for row in rows:
        full_name = (row.get("names") or "").strip()
        if not full_name:
            skipped += 1
            continue

        grade_level = str(row.get("kodtingkatan") or "").strip() or "Unknown"
        external_id = str(row.get("nokp") or "").strip() or None
        namakelas = str(row.get("namakelas") or "").strip()
        metadata = {
            "source": "moe_integration",
            "integration_id": integration_id,
            "external_id": external_id,
            "idkelas": row.get("idkelas"),
            "namakelas": namakelas,
            "alirankelas": row.get("alirankelas"),
            "bidangkelas": row.get("bidangkelas"),
            "kod_sekolah": row.get("kod_sekolah"),
            "nama_sekolah": row.get("nama_sekolah"),
            "taggingoku": row.get("taggingoku"),
            "id_delima": row.get("id_delima"),
            "id_pelajar_moeis": row.get("id_pelajar_moeis"),
        }

        # Try to upsert by external_id (nokp) if available, else by name
        try:
            existing = None
            if external_id:
                ex_res = await asyncio.to_thread(
                    lambda: supabase.table("students")
                        .select("id")
                        .eq("external_id", external_id)
                        .limit(1)
                        .execute()
                )
                existing = (ex_res.data or [None])[0]

            if existing:
                await asyncio.to_thread(
                    lambda: supabase.table("students")
                        .update({"full_name": full_name, "grade_level": grade_level, "metadata": metadata})
                        .eq("id", existing["id"])
                        .execute()
                )
            else:
                insert_row = {
                    "full_name": full_name,
                    "grade_level": grade_level,
                    "metadata": metadata,
                }
                if external_id:
                    insert_row["external_id"] = external_id
                await asyncio.to_thread(
                    lambda: supabase.table("students").insert(insert_row).execute()
                )
            imported += 1
            if namakelas:
                classes[namakelas] = classes.get(namakelas, 0) + 1
        except Exception as e:
            print(f"[import-students] skip row '{full_name}': {e}")
            skipped += 1

    return {
        "ok": True,
        "imported": imported,
        "skipped": skipped,
        "classes": [{"name": k, "count": v} for k, v in sorted(classes.items())],
    }


@app.get("/admin/external-students")
async def list_external_students(_admin: str = Depends(require_admin)):
    """Return all students imported from external connectors, grouped by class."""
    res = await asyncio.to_thread(
        lambda: supabase.table("students")
            .select("id, full_name, grade_level, metadata, external_id")
            .not_.is_("metadata", "null")
            .execute()
    )
    rows = res.data or []
    # Only rows that came from MoE integration
    external = [r for r in rows if isinstance(r.get("metadata"), dict) and r["metadata"].get("source") == "moe_integration"]

    classes: dict[str, list] = {}
    for r in external:
        meta = r.get("metadata") or {}
        namakelas = meta.get("namakelas") or "Unassigned"
        kod_sekolah = meta.get("kod_sekolah") or ""
        cls = f"{namakelas} · {kod_sekolah}" if kod_sekolah else namakelas
        classes.setdefault(cls, []).append({
            "id": r["id"],
            "full_name": r["full_name"],
            "grade_level": r["grade_level"],
            "external_id": r.get("external_id"),
            "idkelas": meta.get("idkelas"),
            "alirankelas": meta.get("alirankelas"),
            "kod_sekolah": kod_sekolah,
            "nama_sekolah": meta.get("nama_sekolah"),
            "taggingoku": meta.get("taggingoku"),
        })

    return {
        "total": len(external),
        "classes": [
            {"name": k, "count": len(v), "students": v}
            for k, v in sorted(classes.items())
        ],
    }


@app.post("/admin/integrations/{integration_id}/test")
async def test_integration(integration_id: str, _admin: str = Depends(require_admin)):
    res = await asyncio.to_thread(
        lambda: supabase.table("platform_integrations")
            .select("*")
            .eq("id", integration_id)
            .single()
            .execute()
    )
    row = res.data
    if not row:
        raise HTTPException(status_code=404, detail="Integration not found")

    if row.get("connection_type") == "postgres":
        logger.info("[pg_test] testing connection to %s:%s/%s as %s",
                    row.get("db_host"), row.get("db_port") or 5432, row.get("db_name"), row.get("db_user"))
        try:
            import psycopg2
            conn = await asyncio.to_thread(
                lambda: psycopg2.connect(
                    host=row["db_host"],
                    port=row["db_port"] or 5432,
                    dbname=row["db_name"],
                    user=row["db_user"],
                    password=row["db_password"],
                    connect_timeout=10,
                    options="-c statement_timeout=0",
                )
            )
            conn.close()
            logger.info("[pg_test] connection OK")
            return {"ok": True, "status": 200, "preview": "Connection successful"}
        except Exception as exc:
            logger.error("[pg_test] FAILED: %s", exc)
            return {"ok": False, "error": str(exc)}

    # REST path
    base_url = (row.get("base_url") or "").strip()
    if not base_url.startswith(("http://", "https://")):
        return {"ok": False, "error": "Integration not configured: switch to Direct Postgres in Settings and fill in the connection fields."}
    scheme = (row.get("auth_scheme") or "").strip()
    raw_key = row.get("api_key", "")
    auth_value = f"{scheme} {raw_key}".strip() if scheme else raw_key
    headers = {row["auth_header"]: auth_value} if auth_value else {}
    import httpx
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(base_url, headers=headers)
        ok = resp.status_code < 400
        return {"ok": ok, "status": resp.status_code, "preview": resp.text[:300]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/admin/integrations/{integration_id}/sync")
async def sync_integration(
    integration_id: str,
    background_tasks: BackgroundTasks,
    _admin: str = Depends(require_admin),
):
    res = await asyncio.to_thread(
        lambda: supabase.table("platform_integrations")
            .select("*")
            .eq("id", integration_id)
            .single()
            .execute()
    )
    row = res.data
    if not row:
        raise HTTPException(status_code=404, detail="Integration not found")

    def _stamp_sync(ok: bool, msg: str):
        supabase.table("platform_integrations").update({
            "last_sync_status": "ok" if ok else "error",
            "last_sync_message": msg,
            "last_synced_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", integration_id).execute()

    # ── Postgres direct-TCP pull (async background) ───────────────────────────
    if row.get("connection_type") == "postgres":
        query = (row.get("db_query") or "").strip()
        if not query:
            raise HTTPException(status_code=400, detail="No SQL query configured for this connector.")

        def _pg_pull_bg():
            import psycopg2
            import psycopg2.extras
            logger.info("[pg_sync] connecting to %s:%s/%s as %s",
                        row["db_host"], row["db_port"] or 5432, row["db_name"], row["db_user"])
            try:
                conn = psycopg2.connect(
                    host=row["db_host"],
                    port=row["db_port"] or 5432,
                    dbname=row["db_name"],
                    user=row["db_user"],
                    password=row["db_password"],
                    connect_timeout=30,
                    options="-c statement_timeout=0",
                )
                conn.autocommit = True
                logger.info("[pg_sync] connected — running query")
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute("SET statement_timeout = 0")
                    cur.execute(query)
                    rows_pulled = [dict(r) for r in cur.fetchall()]
                conn.close()
                logger.info("[pg_sync] query returned %d rows", len(rows_pulled))

                supabase.table("integration_staging").delete().eq("integration_id", integration_id).execute()
                if rows_pulled:
                    staging_rows = [{"integration_id": integration_id, "row_data": r} for r in rows_pulled]
                    chunk_size = 100
                    for i in range(0, len(staging_rows), chunk_size):
                        supabase.table("integration_staging").insert(staging_rows[i:i + chunk_size]).execute()
                logger.info("[pg_sync] staged %d rows for integration %s", len(rows_pulled), integration_id)
                _stamp_sync(True, f"Pulled {len(rows_pulled)} rows")
            except Exception as exc:
                logger.error("[pg_sync] FAILED for integration %s: %s", integration_id, exc)
                _stamp_sync(False, str(exc))

        # Mark as pulling immediately, run the actual pull in background
        await asyncio.to_thread(
            lambda: supabase.table("platform_integrations").update({
                "last_sync_status": "pulling",
                "last_sync_message": "Pull in progress…",
                "last_synced_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", integration_id).execute()
        )
        background_tasks.add_task(_pg_pull_bg)
        return {"ok": True, "status": "pulling"}

    # ── REST pull ─────────────────────────────────────────────────────────────
    base_url = (row.get("base_url") or "").strip()
    if not base_url.startswith(("http://", "https://")):
        await _stamp(False, "Integration not configured: switch to Direct Postgres in Settings and fill in the connection fields.")
        return {"ok": False, "error": "Integration not configured: switch to Direct Postgres in Settings and fill in the connection fields."}
    scheme = (row.get("auth_scheme") or "").strip()
    raw_key = row.get("api_key", "")
    auth_value = f"{scheme} {raw_key}".strip() if scheme else raw_key
    headers = {row["auth_header"]: auth_value} if auth_value else {}
    field_map: dict = row.get("field_map") or {}

    import httpx

    async def _do_rest_sync():
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(row["base_url"], headers=headers)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            data = data.get("data") or data.get("students") or data.get("results") or [data]
        if not isinstance(data, list):
            data = [data]

        synced = 0
        for item in data:
            if not isinstance(item, dict):
                continue
            profile_data: dict = {}
            for ext_field, int_field in field_map.items():
                if ext_field in item:
                    profile_data[str(int_field)] = item[ext_field]
            if not profile_data:
                continue
            email = item.get("email") or profile_data.get("email")
            if email:
                existing = await asyncio.to_thread(
                    lambda: supabase.table("profiles")
                        .select("id")
                        .eq("email", email)
                        .limit(1)
                        .execute()
                )
                if existing.data:
                    uid = existing.data[0]["id"]
                    await asyncio.to_thread(
                        lambda: supabase.table("profiles")
                            .update(profile_data)
                            .eq("id", uid)
                            .execute()
                    )
                    synced += 1
        return synced

    try:
        synced = await _do_rest_sync()
        await _stamp(True, f"Synced {synced} records")
        return {"ok": True, "synced": synced}
    except Exception as exc:
        await _stamp(False, str(exc))
        return {"ok": False, "error": str(exc)}


@app.get("/admin/integrations/{integration_id}/data")
async def get_integration_staging(integration_id: str, _admin: str = Depends(require_admin)):
    """Return staged rows pulled by a direct-TCP connector."""
    res = await asyncio.to_thread(
        lambda: supabase.table("integration_staging")
            .select("id, row_data, pulled_at")
            .eq("integration_id", integration_id)
            .order("pulled_at", desc=False)
            .execute()
    )
    rows = res.data or []
    return {"count": len(rows), "rows": [r["row_data"] for r in rows], "pulled_at": rows[0]["pulled_at"] if rows else None}


@app.delete("/admin/integrations/{integration_id}/data")
async def clear_integration_staging(integration_id: str, _admin: str = Depends(require_admin)):
    """Delete all staged rows for this connector."""
    await asyncio.to_thread(
        lambda: supabase.table("integration_staging")
            .delete()
            .eq("integration_id", integration_id)
            .execute()
    )
    await asyncio.to_thread(
        lambda: supabase.table("platform_integrations").update({
            "last_sync_status": None,
            "last_sync_message": None,
            "last_synced_at": None,
        }).eq("id", integration_id).execute()
    )
    return {"ok": True}


# ── API Key management (admin-only) + public API ────────────────────────────

import secrets as _secrets
import hashlib as _hashlib
import csv as _csv
import io as _io


def _generate_raw_key() -> str:
    return "kp_" + _secrets.token_urlsafe(32)


def _hash_key(raw: str) -> str:
    return _hashlib.sha256(raw.encode()).hexdigest()


async def require_api_key(request: Request, x_api_key: Optional[str] = Header(default=None)) -> dict:
    """
    Validate an API key passed as X-API-Key header or ?apiKey= query param.
    The latter allows iframe embeds (which cannot set custom headers) to authenticate.
    Returns the key row dict (includes id, name, scopes, enabled).
    """
    raw = x_api_key or request.query_params.get("apiKey")
    if not raw:
        raise HTTPException(status_code=401, detail="API key required (X-API-Key header or ?apiKey=)")
    key_hash = _hash_key(raw)
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("api_keys")
                .select("id, name, scopes, enabled")
                .eq("key_hash", key_hash)
                .single()
                .execute()
        )
        row = res.data
    except Exception:
        row = None
    if not row or not row.get("enabled"):
        raise HTTPException(status_code=403, detail="Invalid or disabled API key")
    void = asyncio.create_task(asyncio.to_thread(
        lambda: supabase.table("api_keys")
            .update({"last_used_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", row["id"])
            .execute()
    ))
    _ = void  # fire and forget
    return row


def require_scope(scope: str):
    """Return a FastAPI dependency that enforces a specific scope on the resolved API key."""
    async def _check(key: dict = Depends(require_api_key)):
        granted: list = key.get("scopes") or []
        if scope not in granted:
            raise HTTPException(
                status_code=403,
                detail=f"API key lacks required scope '{scope}'. Granted: {granted}",
            )
        return key
    return _check


class ApiKeyIn(BaseModel):
    name: str
    scopes: List[str] = ["questions:read", "games:embed"]


@app.post("/admin/api-keys")
async def create_api_key(body: ApiKeyIn, admin_uid: str = Depends(require_admin)):
    raw = _generate_raw_key()
    key_hash = _hash_key(raw)
    key_prefix = raw[:10]
    res = await asyncio.to_thread(
        lambda: supabase.table("api_keys").insert({
            "name": body.name,
            "key_hash": key_hash,
            "key_prefix": key_prefix,
            "scopes": body.scopes,
            "created_by": admin_uid,
        }).execute()
    )
    row = (res.data or [{}])[0]
    return {**row, "raw_key": raw}   # raw key returned ONCE — never stored


@app.get("/admin/api-keys")
async def list_api_keys(_admin: str = Depends(require_admin)):
    res = await asyncio.to_thread(
        lambda: supabase.table("api_keys")
            .select("id, name, key_prefix, scopes, enabled, last_used_at, created_at")
            .order("created_at", desc=True)
            .execute()
    )
    return res.data or []


@app.delete("/admin/api-keys/{key_id}")
async def revoke_api_key(key_id: str, _admin: str = Depends(require_admin)):
    await asyncio.to_thread(
        lambda: supabase.table("api_keys").delete().eq("id", key_id).execute()
    )
    return {"ok": True}


@app.patch("/admin/api-keys/{key_id}/toggle")
async def toggle_api_key(key_id: str, _admin: str = Depends(require_admin)):
    res = await asyncio.to_thread(
        lambda: supabase.table("api_keys").select("enabled").eq("id", key_id).single().execute()
    )
    current = (res.data or {}).get("enabled", True)
    await asyncio.to_thread(
        lambda: supabase.table("api_keys").update({"enabled": not current}).eq("id", key_id).execute()
    )
    return {"enabled": not current}


# ── Public API: question export ───────────────────────────────────────────────

@app.get("/api/v1/questions")
async def export_questions(
    request: Request,
    subject: Optional[str] = None,
    topic: Optional[str] = None,
    form_level: Optional[int] = None,
    lang: Optional[str] = None,
    limit: int = 200,
    format: str = "json",   # json | csv | qti
    _key: dict = Depends(require_scope("questions:read")),
):
    """
    Export cached KSSM questions from the question bank.
    Returns one row per question (flattened from the question_bank JSONB array).
    Auth: X-API-Key header or ?apiKey= query param.
    """
    query = (
        supabase.table("topic_anchors")
        .select("topic, subject, language, form_level, question_bank, mnemonic_lyrics")
        .not_.is_("question_bank", "null")
        .limit(limit)
    )
    if subject:
        query = query.eq("subject", subject)
    if topic:
        query = query.eq("topic", topic)
    if form_level:
        query = query.eq("form_level", form_level)
    if lang:
        query = query.eq("language", lang)

    res = await asyncio.to_thread(lambda: query.execute())
    rows = res.data or []

    # Flatten: one output row per question in each question_bank
    flat: List[dict] = []
    for row in rows:
        bank = row.get("question_bank") or []
        for q in bank:
            if not isinstance(q, dict) or not q.get("question"):
                continue
            opts = q.get("options") or {}
            flat.append({
                "topic":         row.get("topic", ""),
                "subject":       row.get("subject", ""),
                "language":      row.get("language", ""),
                "form_level":    row.get("form_level", ""),
                "question":      q.get("question", ""),
                "option_a":      opts.get("A", ""),
                "option_b":      opts.get("B", ""),
                "option_c":      opts.get("C", ""),
                "option_d":      opts.get("D", ""),
                "correct":       q.get("correct_letter", ""),
                "explanation":   q.get("explanation", ""),
                "mnemonic":      row.get("mnemonic_lyrics", ""),
            })

    if format == "csv":
        buf = _io.StringIO()
        if flat:
            writer = _csv.DictWriter(buf, fieldnames=flat[0].keys())
            writer.writeheader()
            writer.writerows(flat)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=kuasaprestij_questions.csv"},
        )

    if format == "qti":
        # QTI 2.1 XML — standard EdTech question format (Moodle, Canvas, etc.)
        items_xml = ""
        for i, q in enumerate(flat):
            opts_xml = ""
            for letter in ("A", "B", "C", "D"):
                val = q.get(f"option_{letter.lower()}", "")
                if not val:
                    continue
                correct_attr = ' correct="true"' if letter == q["correct"] else ""
                opts_xml += f"""
          <simpleChoice identifier="{letter}"{correct_attr}>{val}</simpleChoice>"""
            items_xml += f"""
  <assessmentItem identifier="q{i}" title="{q['topic']} — Q{i+1}" adaptive="false" timeDependent="false">
    <itemBody>
      <p>{q['question']}</p>
      <choiceInteraction responseIdentifier="RESPONSE" shuffle="false" maxChoices="1">
        {opts_xml}
      </choiceInteraction>
    </itemBody>
    <responseDeclaration identifier="RESPONSE" cardinality="single" baseType="identifier">
      <correctResponse><value>{q['correct']}</value></correctResponse>
    </responseDeclaration>
  </assessmentItem>"""

        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<assessmentTest xmlns="http://www.imsglobal.org/xsd/imsqti_v2p1"
  title="KuasaPrestij — {subject or 'All Subjects'}">
  {items_xml}
</assessmentTest>"""
        return Response(
            content=xml,
            media_type="application/xml",
            headers={"Content-Disposition": "attachment; filename=kuasaprestij_questions.xml"},
        )

    return {"count": len(flat), "questions": flat}


# ── Public API: mastery snapshot ──────────────────────────────────────────────

@app.get("/api/v1/mastery")
async def export_mastery(
    request: Request,
    student_id: Optional[str] = None,
    subject: Optional[str] = None,
    _key: dict = Depends(require_scope("questions:read")),
):
    """
    Export mastery scores. Filterable by student_id or subject.
    Auth: X-API-Key header or ?apiKey= query param.
    """
    query = supabase.table("dskp_mastery").select(
        "student_id, topic, subject, mastery_score, updated_at"
    )
    if student_id:
        query = query.eq("student_id", student_id)
    if subject:
        query = query.eq("subject", subject)
    query = query.order("updated_at", desc=True).limit(1000)
    res = await asyncio.to_thread(lambda: query.execute())
    return {"count": len(res.data or []), "mastery": res.data or []}


# ── Classroom Live Arena (multiplayer Q&A + game rounds) ─────────────────────
# A teacher runs an "arena" (arena_id) made of rounds. Each round is one
# classroom_live_sessions row: kind="question" (MCQ, points for correct + speed)
# or kind="game" (timed arcade round, best run counts). Question points and
# game points are scored and ranked separately. Schema: schema/classroom_arena.sql

LIVE_QUESTION_SECONDS = 30
LIVE_GAME_SECONDS = 60
LIVE_GAMES = {"dino": "Dino Run", "flappy": "Flappy Bird", "catch": "Catch Stars"}  # keep in sync with frontend src/lib/liveGames.ts

# teacher_id / student_id in these bodies are ignored: the caller comes from the bearer
# token. They stay optional so older open tabs still validate.
class LiveStartRequest(BaseModel):
    classroom_id: str
    teacher_id: Optional[str] = None
    question: str = ""
    options: Optional[dict] = None   # {A, B, C, D}
    correct_answer: str = ""
    # Preferred: the quiz session the question was generated in. /start_session
    # never sends the answer key to the browser, so the server reads the question,
    # stimulus and key from that session's draft and shuffles the options itself.
    source_session_id: Optional[str] = None
    question_type: str = "mcq"
    subject: Optional[str] = None
    topic: Optional[str] = None
    object_lesson: Optional[str] = None
    arena_id: Optional[str] = None
    duration_s: Optional[int] = None
    # A prepared match (/classroom_live/prepare_match): broadcast question #question_index
    # of that quiz. The key stays server-side, like source_session_id.
    quiz_id: Optional[str] = None
    question_index: Optional[int] = None

class LiveGameStartRequest(BaseModel):
    classroom_id: str
    teacher_id: Optional[str] = None
    arena_id: Optional[str] = None
    game: str = "dino"
    duration_s: int = LIVE_GAME_SECONDS

class LiveAnswerRequest(BaseModel):
    live_session_id: str
    student_id: Optional[str] = None
    student_name: Optional[str] = None
    answer: str

# ── SPM Exam proctoring ─────────────────────────────────────────────────────
PROCTOR_EVENTS = {
    "start", "end", "tab_hidden", "window_blur", "fullscreen_exit", "fullscreen_unsupported",
    "copy", "cut", "paste", "context_menu", "strike_limit",
    "paste_blocked", "bulk_insert", "timeout", "typing_summary",
}
PROCTOR_STRIKE_EVENTS = {"tab_hidden", "window_blur", "fullscreen_exit", "copy", "cut", "paste", "context_menu",
                         "paste_blocked", "bulk_insert"}
# typing_summary.detail = {q, keys, chars, blocked, secs}; more characters entered than
# keystrokes made means text arrived some way other than typing (autofill, injected, dictated).
def _typing_suspicious(d: Optional[dict]) -> bool:
    if not isinstance(d, dict):
        return False
    try:
        chars, keys = int(d.get("chars") or 0), int(d.get("keys") or 0)
    except (TypeError, ValueError):
        return False
    return chars >= 60 and chars > 2 * max(keys, 1)


class ProctorEvent(BaseModel):
    event: str
    ts: Optional[str] = None
    detail: Optional[dict] = None


class ProctorBatch(BaseModel):
    attempt_id: str
    subject: Optional[str] = None
    events: list[ProctorEvent]


@app.post("/proctor/events")
async def proctor_events(req: ProctorBatch, auth: tuple = Depends(require_any_auth)):
    """Student's browser reports integrity signals while SPM Exam mode is active."""
    uid, _role = auth
    attempt = req.attempt_id[:64]
    rows = []
    for ev in req.events[:25]:
        if ev.event not in PROCTOR_EVENTS:
            continue
        detail = ev.detail if ev.detail and len(json.dumps(ev.detail)) < 500 else None
        client_ts = None
        if ev.ts:
            try:
                client_ts = _parse_ts(ev.ts).isoformat()
            except Exception:
                client_ts = None
        rows.append({"student_id": uid, "attempt_id": attempt, "event": ev.event,
                     "subject": (req.subject or "")[:80] or None, "detail": detail, "client_ts": client_ts})
    if rows:
        await asyncio.to_thread(lambda: supabase.table("proctor_events").insert(rows).execute())
    return {"stored": len(rows)}


class ScaffoldRequest(BaseModel):
    subject: str
    topic: str = ""
    language: Optional[str] = None
    question: str = ""
    stimulus: Optional[str] = None
    question_type: str = "mcq"
    marks: Optional[int] = None


@app.post("/scaffold")
async def scaffold(req: ScaffoldRequest, auth: tuple = Depends(require_any_auth)):
    """Start-here prompts for a student who is stuck in practice mode (built from cached
    syllabus notes / worked examples, no LLM call). Never returns the current answer."""
    from agents.scaffold import build_scaffold
    return await asyncio.to_thread(
        build_scaffold, supabase,
        subject=req.subject[:80], topic=req.topic[:160], language=req.language or "",
        question=req.question[:2000], stimulus=(req.stimulus or "")[:3000],
        question_type=req.question_type, marks=req.marks,
    )


@app.get("/teacher/proctor/{student_id}")
async def teacher_proctor_report(student_id: str, limit: int = 20, teacher_uid: str = Depends(require_teacher)):
    """Integrity report: recent SPM Exam attempts for one of the teacher's students."""
    if not await _is_admin(teacher_uid) and not await _teacher_owns_student(teacher_uid, student_id):
        raise HTTPException(403, "Not your student")
    res = await asyncio.to_thread(
        lambda: supabase.table("proctor_events").select("attempt_id,event,subject,detail,created_at")
            .eq("student_id", student_id).order("created_at", desc=True).limit(1000).execute()
    )
    attempts: dict = {}
    for r in res.data or []:
        a = attempts.setdefault(r["attempt_id"], {"attempt_id": r["attempt_id"], "subject": r["subject"],
                                                  "last_at": r["created_at"], "strikes": 0, "events": []})
        if r["event"] in PROCTOR_STRIKE_EVENTS:
            a["strikes"] += 1
        if r["event"] == "typing_summary" and _typing_suspicious(r["detail"]):
            a["odd_typing"] = a.get("odd_typing", 0) + 1
        a["events"].append({"event": r["event"], "at": r["created_at"], "detail": r["detail"]})
    out = sorted(attempts.values(), key=lambda a: a["last_at"], reverse=True)[:max(1, min(limit, 50))]
    for a in out:
        a["events"].reverse()
        a["odd_typing"] = a.get("odd_typing", 0)
        a["flagged"] = a["strikes"] >= 3 or a["odd_typing"] >= 2
        # Server-side clock: first to last event, independent of the browser timer.
        try:
            a["duration_s"] = int((_parse_ts(a["events"][-1]["at"]) - _parse_ts(a["events"][0]["at"])).total_seconds())
        except Exception:
            a["duration_s"] = None
    return {"student_id": student_id, "attempts": out}


class LiveGameScoreRequest(BaseModel):
    live_session_id: str
    student_id: Optional[str] = None
    student_name: Optional[str] = None
    score: int

_LIVE_PUBLIC_COLS = (
    "id,classroom_id,teacher_id,question,options,question_type,subject,topic,"
    "object_lesson,status,started_at,ended_at,kind,game,duration_s,arena_id"
)

def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))

async def _end_active_rounds(classroom_id: str) -> None:
    """Only one round runs per classroom: close any still-active one first."""
    await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .update({"status": "complete", "ended_at": datetime.now(timezone.utc).isoformat()})
            .eq("classroom_id", classroom_id)
            .eq("status", "active")
            .execute()
    )

# Rounds close themselves at started_at + duration_s. Without this, a round whose
# host never calls /end (a student challenge, or a teacher whose laptop closed)
# stays "active" forever: no reveal, and every classmate is stuck in a dead round.
LIVE_SWEEP_GRACE_SECONDS = 5
LIVE_SWEEP_INTERVAL_SECONDS = 10

def _round_expired(sess: dict, grace_s: float) -> bool:
    dur = sess.get("duration_s")
    if not dur or not sess.get("started_at"):
        return False
    deadline = _parse_ts(sess["started_at"]) + timedelta(seconds=dur + grace_s)
    return datetime.now(timezone.utc) > deadline

async def _close_rounds(ids: list) -> None:
    if not ids:
        return
    await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .update({"status": "complete", "ended_at": datetime.now(timezone.utc).isoformat()})
            .in_("id", ids)
            .eq("status", "active")
            .execute()
    )

async def _close_expired_rounds(classroom_id: Optional[str] = None) -> None:
    def _q():
        q = (supabase.table("classroom_live_sessions")
             .select("id,started_at,duration_s").eq("status", "active"))
        if classroom_id:
            q = q.eq("classroom_id", classroom_id)
        return q.execute()
    res = await asyncio.to_thread(_q)
    await _close_rounds([s["id"] for s in (res.data or []) if _round_expired(s, LIVE_SWEEP_GRACE_SECONDS)])

async def _close_expired_rounds_in(classroom_ids: list) -> None:
    res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions").select("id,started_at,duration_s")
            .in_("classroom_id", classroom_ids).eq("status", "active").execute()
    )
    await _close_rounds([s["id"] for s in (res.data or []) if _round_expired(s, LIVE_SWEEP_GRACE_SECONDS)])

async def _live_round_sweeper() -> None:
    while True:
        try:
            await _close_expired_rounds()
        except Exception as e:
            print(f"[LiveArena] round sweep failed (non-fatal): {e}")
        await asyncio.sleep(LIVE_SWEEP_INTERVAL_SECONDS)

async def _is_live_host(classroom_id: str, user_id: str) -> bool:
    """The classroom's own teacher, or an admin, runs the arena."""
    cls = await asyncio.to_thread(
        lambda: supabase.table("classrooms").select("teacher_id")
            .eq("id", classroom_id).limit(1).execute()
    )
    if not cls.data:
        raise HTTPException(404, "Classroom not found")
    if cls.data[0].get("teacher_id") == user_id:
        return True
    prof = await asyncio.to_thread(
        lambda: supabase.table("profiles").select("role").eq("id", user_id).limit(1).execute()
    )
    return bool(prof.data) and prof.data[0].get("role") == "admin"

_live_access_cache: dict = {}  # (classroom_id, uid) -> (role, expires); positive results only
_LIVE_ACCESS_TTL = 60

async def _live_access(classroom_id: str, uid: str, host_only: bool = False) -> str:
    """'host' or 'member' for this classroom, else 403. Game scores arrive every
    second or so per phone, so a positive answer is cached for a minute."""
    hit = _live_access_cache.get((classroom_id, uid))
    if hit and hit[1] > time.time() and (hit[0] == "host" or not host_only):
        return hit[0]
    role = None
    if not host_only:
        mem = await asyncio.to_thread(
            lambda: supabase.table("classroom_members").select("student_id")
                .eq("classroom_id", classroom_id).eq("student_id", uid).limit(1).execute()
        )
        role = "member" if mem.data else None
    if role is None and await _is_live_host(classroom_id, uid):
        role = "host"
    if role is None:
        raise HTTPException(403, "Only the class teacher can do this" if host_only else "Not a member of this class")
    _live_access_cache[(classroom_id, uid)] = (role, time.time() + _LIVE_ACCESS_TTL)
    return role

async def _live_session_access(live_session_id: str, uid: str, host_only: bool = False) -> dict:
    """The round's public columns, once the caller is its host (or a member)."""
    res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .select(_LIVE_PUBLIC_COLS).eq("id", live_session_id).limit(1).execute()
    )
    if not res.data:
        raise HTTPException(404, "Live session not found")
    await _live_access(res.data[0]["classroom_id"], uid, host_only)
    return res.data[0]

async def _guard_live_start(classroom_id: str, starter_id: str, allow_members: bool) -> None:
    """Hosts replace whatever round is running. A student may only start a round
    (a class challenge) in a class they belong to, and never over a running one —
    otherwise a challenge could kill the teacher's arena round mid-question."""
    if await _is_live_host(classroom_id, starter_id):
        await _end_active_rounds(classroom_id)
        return
    if not allow_members:
        raise HTTPException(403, "Only the class teacher can start this round")
    member = await asyncio.to_thread(
        lambda: supabase.table("classroom_members").select("student_id")
            .eq("classroom_id", classroom_id).eq("student_id", starter_id).limit(1).execute()
    )
    if not member.data:
        raise HTTPException(403, "Not a member of this class")
    await _close_expired_rounds(classroom_id)
    active = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions").select("id")
            .eq("classroom_id", classroom_id).eq("status", "active").limit(1).execute()
    )
    if active.data:
        raise HTTPException(409, "A live round is already running in this class")

async def _live_question_from_session(session_id: str) -> dict:
    """Build a broadcastable MCQ (question, shuffled A–D options, answer letter)
    from a quiz session's server-side draft."""
    res = await asyncio.to_thread(
        lambda: supabase.table("quiz_sessions")
            .select("current_draft").eq("id", session_id).limit(1).execute()
    )
    draft = (res.data[0].get("current_draft") if res.data else None) or {}
    return _live_mcq(draft)


def _live_mcq(draft: dict) -> dict:
    """Shuffle a 4-option MCQ into A–D and resolve its answer key to a letter.
    Raises 422 if it isn't a usable 4-option MCQ with a key."""
    opts = draft.get("options")
    if isinstance(opts, dict):
        opts = [opts.get(k, "") for k in "ABCD"]
    if not isinstance(opts, list) or len(opts) < 4 or not draft.get("question"):
        raise HTTPException(422, "That question can't be used live (not a 4-option MCQ)")
    opts = [str(o) for o in opts[:4]]
    key = str(draft.get("correct_answer") or "").strip()
    if key.upper() in ("A", "B", "C", "D") and key not in opts:
        key = opts["ABCD".index(key.upper())]
    if key not in opts:
        raise HTTPException(422, "That question has no usable answer key")
    random.shuffle(opts)
    question = str(draft["question"]).strip()
    stimulus = str(draft.get("stimulus") or "").strip()
    if stimulus and stimulus.lower() != "none":
        question = f"{stimulus}\n\n{question}"
    return {
        "question": question,
        "options": dict(zip("ABCD", opts)),
        "correct_answer": "ABCD"[opts.index(key)],
    }

LIVE_MATCH_MAX_QUESTIONS = 10


def _match_question_ok(q: dict) -> bool:
    try:
        _live_mcq(q)
        return True
    except HTTPException:
        return False


def _cached_match_questions(subject: str, topic: str, form_level: int, language: str) -> list:
    """Already-reviewed MCQs for this topic from topic_anchors (anchor question + question
    bank) in the right subject/form/language. Skips listening questions and long
    reading passages, which don't work on a projector in 20 seconds."""
    try:
        rows = supabase.table("topic_anchors").select("anchor_question, question_bank, form_level")\
            .eq("subject", subject).eq("topic", topic).eq("language", language).execute().data or []
    except Exception as e:
        print(f"[live_match] anchor lookup failed: {e}")
        return []
    rows.sort(key=lambda r: r.get("form_level") != form_level)  # same form first
    out = []
    for r in rows:
        for q in [r.get("anchor_question")] + list(r.get("question_bank") or []):
            if not isinstance(q, dict) or (q.get("question_type") or "mcq") != "mcq" or q.get("audio_url"):
                continue
            if len(str(q.get("passage") or "")) > 600:
                continue
            if q.get("passage") and not q.get("stimulus"):
                q = {**q, "stimulus": q["passage"]}
            out.append(q)
    return out


def _build_match_questions(subject: str, topic: str, form_level: int, language: str, count: int) -> list:
    """`count` distinct, usable MCQs for a live match. Cached, reviewed questions for the
    topic come first; the rest are generated, grounded in the topic's cached lesson notes
    when there are some, otherwise the DSKP syllabus extracts. Never generates a whole
    lesson: that is slow and too big a prompt for the free fallback models."""
    from agents.lesson_agent import _fetch_dskp_chunks
    pool: list = []
    seen: set = set()

    def add(questions):
        for q in questions or []:
            key = re.sub(r"\W+", " ", str(q.get("question") or "")).strip().lower()
            if key and key not in seen and _match_question_ok(q):
                seen.add(key)
                pool.append(q)

    cached = _cached_match_questions(subject, topic, form_level, language)
    random.shuffle(cached)
    add(cached)
    if len(pool) >= count:
        random.shuffle(pool)
        return pool[:count]

    lesson = get_cached_lesson(topic, subject, form_level, language) or {}
    notes = (lesson.get("notes_content") or "")[:6000]
    if lesson.get("id"):
        add(generate_quiz(lesson_id=lesson["id"], topic=topic, num_questions=min(count, 8),
                          language=language, question_type="mcq").get("questions"))
    if not notes:
        chunks = _fetch_dskp_chunks(topic, subject, form_level)
        extract = "\n\n".join(c.get("content", "") for c in chunks)[:3500]
        notes = f"KSSM {subject}, Form {form_level}. Topic: {topic}.\n\n{extract}".strip()
    # The DSKP extracts also describe KBAT levels and teaching standards; keep the
    # questions on the subject matter itself.
    notes = (f"QUIZ BRIEF: every question must test {subject} (Form {form_level}) content for the "
             f"topic '{topic}'. The reference text below may be loosely related or off-topic: use only "
             f"what fits '{topic}', otherwise rely on standard KSSM knowledge of '{topic}'. Never ask "
             f"about KBAT levels, DSKP codes or teaching methods. Each question must stand on its own: "
             f"never refer to 'the notes', 'the text', a profile, passage or any other source.\n\nREFERENCE TEXT:\n{notes}")
    for _ in range(3):
        if len(pool) >= count:
            break
        add(generate_quiz(notes_content=notes, topic=topic,
                          num_questions=min(count - len(pool) + 2, 8),
                          language=language, question_type="mcq").get("questions"))
    pool = pool[:count]  # cached questions were added first, so they are always kept
    random.shuffle(pool)
    return pool


class LiveMatchPrepareRequest(BaseModel):
    classroom_id: str
    subject: str
    topic: str
    form_level: int = 4
    language: str = "English"
    count: int = 5


@app.post("/classroom_live/prepare_match")
async def classroom_live_prepare_match(req: LiveMatchPrepareRequest,
                                       teacher_uid: str = Depends(_teacher_auth)):
    """Generate the question set for a whole Live Arena match in one go. Stored as a
    quiz row (keys never leave the server); rounds are then broadcast by index."""
    if not await _is_live_host(req.classroom_id, teacher_uid):
        raise HTTPException(403, "Only the class teacher can run this arena")
    count = max(1, min(LIVE_MATCH_MAX_QUESTIONS, req.count))
    # Language subjects are always taught in their own language (Bahasa Inggeris → English).
    language = _effective_language(req.subject, req.language)
    questions = await asyncio.to_thread(
        _build_match_questions, req.subject, req.topic, req.form_level, language, count)
    if not questions:
        raise HTTPException(502, "Couldn't generate questions for that topic. Try again or pick another topic.")
    res = await asyncio.to_thread(
        lambda: supabase.table("quizzes").insert({
            "topic": req.topic,
            "questions_jsonb": questions,
            # Not "easy/medium/hard", so generate_quiz's cache never serves this subset.
            "difficulty_level": "live_match",
            "question_type": "mcq",
            "num_questions": len(questions),
            "language": language,
        }).execute()
    )
    if not res.data:
        raise HTTPException(500, "Failed to save the match questions")
    return {"quiz_id": res.data[0]["id"], "count": len(questions),
            "subject": req.subject, "topic": req.topic, "language": language}


async def _live_question_from_quiz(quiz_id: str, index: int) -> dict:
    res = await asyncio.to_thread(
        lambda: supabase.table("quizzes").select("questions_jsonb, question_type")
            .eq("id", quiz_id).limit(1).execute()
    )
    questions = (res.data[0].get("questions_jsonb") if res.data else None) or []
    if not (0 <= index < len(questions)):
        raise HTTPException(404, "No such question in this match")
    return _live_mcq(questions[index])


@app.post("/classroom_live/start")
async def classroom_live_start(req: LiveStartRequest, authorization: Optional[str] = Header(default=None)):
    """Teacher broadcasts a question to the class. Returns the live session."""
    uid = await _bearer_uid(authorization)
    if req.source_session_id:
        q = await _live_question_from_session(req.source_session_id)
    elif req.quiz_id and req.question_index is not None:
        q = await _live_question_from_quiz(req.quiz_id, req.question_index)
    elif req.question and req.options and req.correct_answer:
        q = {"question": req.question, "options": req.options, "correct_answer": req.correct_answer}
    else:
        raise HTTPException(400, "Need source_session_id, or question + options + correct_answer")
    await _guard_live_start(req.classroom_id, uid, allow_members=True)
    row = {
        "classroom_id": req.classroom_id,
        "teacher_id": uid,
        "question": q["question"],
        "options": q["options"],
        "correct_answer": None,   # kept in classroom_live_keys — students can read this row
        "question_type": req.question_type,
        "subject": req.subject,
        "topic": req.topic,
        "object_lesson": req.object_lesson,
        "status": "active",
        "kind": "question",
        "arena_id": req.arena_id,
        "duration_s": max(5, min(300, req.duration_s or LIVE_QUESTION_SECONDS)),
    }
    res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions").insert(row).execute()
    )
    if not res.data:
        raise HTTPException(500, "Failed to create live session")
    sess = res.data[0]
    await asyncio.to_thread(
        lambda: supabase.table("classroom_live_keys")
            .upsert({"live_session_id": sess["id"], "correct_answer": q["correct_answer"]},
                    on_conflict="live_session_id")
            .execute()
    )
    return sess

@app.post("/classroom_live/start_game")
async def classroom_live_start_game(req: LiveGameStartRequest, authorization: Optional[str] = Header(default=None)):
    """Teacher starts a timed arcade round; everyone plays the same game."""
    uid = await _bearer_uid(authorization)
    if req.game not in LIVE_GAMES:
        raise HTTPException(400, f"Unknown game '{req.game}'")
    await _guard_live_start(req.classroom_id, uid, allow_members=False)
    row = {
        "classroom_id": req.classroom_id,
        "teacher_id": uid,
        "question": LIVE_GAMES[req.game],
        "question_type": "game",
        "status": "active",
        "kind": "game",
        "game": req.game,
        "arena_id": req.arena_id,
        "duration_s": max(15, min(300, req.duration_s)),
    }
    res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions").insert(row).execute()
    )
    if not res.data:
        raise HTTPException(500, "Failed to start game round")
    return res.data[0]

@app.post("/classroom_live/answer")
async def classroom_live_answer(req: LiveAnswerRequest, authorization: Optional[str] = Header(default=None)):
    """Student submits an answer. Marked server-side; first answer is final.

    Points: 0 if wrong; correct = 500 + up to 500 speed bonus, scaled linearly
    over the round's time limit (Kahoot-style)."""
    uid = await _bearer_uid(authorization)
    sess_res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .select("classroom_id, correct_answer, status, started_at, duration_s, kind")
            .eq("id", req.live_session_id)
            .limit(1)
            .execute()
    )
    if not sess_res.data:
        raise HTTPException(404, "Live session not found")
    sess = sess_res.data[0]
    await _live_access(sess["classroom_id"], uid)
    if sess["status"] != "active":
        raise HTTPException(409, "Session already ended")
    if sess.get("kind") == "game":
        raise HTTPException(400, "This round is a game, not a question")

    existing = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_answers")
            .select("is_correct, points")
            .eq("live_session_id", req.live_session_id)
            .eq("student_id", uid)
            .limit(1)
            .execute()
    )
    if existing.data:
        return {**existing.data[0], "already_answered": True}

    key_res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_keys")
            .select("correct_answer")
            .eq("live_session_id", req.live_session_id)
            .limit(1)
            .execute()
    )
    correct = (key_res.data[0]["correct_answer"] if key_res.data else sess.get("correct_answer")) or ""
    is_correct = req.answer.strip().upper() == correct.strip().upper()

    points = 0
    if is_correct:
        limit_s = sess.get("duration_s") or LIVE_QUESTION_SECONDS
        elapsed = (datetime.now(timezone.utc) - _parse_ts(sess["started_at"])).total_seconds()
        speed = max(0.0, 1.0 - elapsed / limit_s)
        points = 500 + round(500 * speed)

    ans_row = {
        "live_session_id": req.live_session_id,
        "student_id": uid,
        "student_name": req.student_name,
        "answer": req.answer,
        "is_correct": is_correct,
        "points": points,
    }
    await asyncio.to_thread(
        lambda: supabase.table("classroom_live_answers")
            .upsert(ans_row, on_conflict="live_session_id,student_id", ignore_duplicates=True)
            .execute()
    )
    return {"is_correct": is_correct, "points": points}

@app.post("/classroom_live/game_score")
async def classroom_live_game_score(req: LiveGameScoreRequest, authorization: Optional[str] = Header(default=None)):
    """Student reports a run score during a game round; only their best counts."""
    uid = await _bearer_uid(authorization)
    sess_res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .select("classroom_id, status, kind, arena_id, started_at, duration_s")
            .eq("id", req.live_session_id)
            .limit(1)
            .execute()
    )
    if not sess_res.data:
        raise HTTPException(404, "Live session not found")
    sess = sess_res.data[0]
    await _live_access(sess["classroom_id"], uid)
    if sess.get("kind") != "game":
        raise HTTPException(400, "Not a game round")
    # Small grace window so the last score sent as the timer hits zero still counts.
    deadline = _parse_ts(sess["started_at"]) + timedelta(seconds=(sess.get("duration_s") or LIVE_GAME_SECONDS) + 3)
    if sess["status"] != "active" and datetime.now(timezone.utc) > deadline:
        raise HTTPException(409, "Round already ended")
    score = max(0, min(10_000, int(req.score)))

    existing = await asyncio.to_thread(
        lambda: supabase.table("classroom_game_scores")
            .select("score")
            .eq("live_session_id", req.live_session_id)
            .eq("student_id", uid)
            .limit(1)
            .execute()
    )
    best = max(score, existing.data[0]["score"]) if existing.data else score
    if existing.data and best == existing.data[0]["score"]:
        return {"best": best}
    await asyncio.to_thread(
        lambda: supabase.table("classroom_game_scores")
            .upsert({
                "live_session_id": req.live_session_id,
                "arena_id": sess.get("arena_id"),
                "student_id": uid,
                "student_name": req.student_name,
                "score": best,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }, on_conflict="live_session_id,student_id")
            .execute()
    )
    return {"best": best}

@app.post("/classroom_live/expire/{live_session_id}")
async def classroom_live_expire(live_session_id: str):
    """Any player may call this once the round timer hits zero. The server checks the
    deadline itself, so it can only close a round that has really run out of time."""
    res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .select("id,status,kind,started_at,duration_s").eq("id", live_session_id).limit(1).execute()
    )
    if not res.data:
        raise HTTPException(404, "Live session not found")
    sess = res.data[0]
    # Games keep the same 3 s grace /game_score gives the last run.
    grace = 3 if sess.get("kind") == "game" else 1
    if sess["status"] == "active" and _round_expired(sess, grace):
        await _close_rounds([live_session_id])
        return {"status": "complete"}
    return {"status": sess["status"]}

@app.get("/classroom_live/now")
async def classroom_live_now(authorization: Optional[str] = Header(default=None)):
    """Student home "Live now": the caller's classes and every round running in them,
    with how many have answered (or are playing) and whether the caller already has.
    Counts only — never which option anyone picked."""
    uid = await _bearer_uid(authorization)
    mem = await asyncio.to_thread(
        lambda: supabase.table("classroom_members").select("classroom_id").eq("student_id", uid).execute()
    )
    cids = [m["classroom_id"] for m in (mem.data or [])]
    if not cids:
        return {"classes": [], "rounds": []}
    await _close_expired_rounds_in(cids)
    cls_res, rounds_res = await asyncio.gather(
        asyncio.to_thread(lambda: supabase.table("classrooms").select("id,name,teacher_id").in_("id", cids).execute()),
        asyncio.to_thread(
            lambda: supabase.table("classroom_live_sessions").select(_LIVE_PUBLIC_COLS)
                .in_("classroom_id", cids).eq("status", "active").order("started_at", desc=True).execute()
        ),
    )
    classes = cls_res.data or []
    teacher_ids = list({c["teacher_id"] for c in classes if c.get("teacher_id")})
    names: dict = {}
    if teacher_ids:
        prof = await asyncio.to_thread(
            lambda: supabase.table("profiles").select("id,full_name").in_("id", teacher_ids).execute()
        )
        names = {p["id"]: p.get("full_name") for p in (prof.data or [])}
    by_id = {c["id"]: c for c in classes}

    rounds = rounds_res.data or []
    q_ids = [r["id"] for r in rounds if r.get("kind") != "game"]
    g_ids = [r["id"] for r in rounds if r.get("kind") == "game"]
    ans, games = [], []
    if q_ids:
        ans = (await asyncio.to_thread(
            lambda: supabase.table("classroom_live_answers").select("live_session_id,student_id")
                .in_("live_session_id", q_ids).execute()
        )).data or []
    if g_ids:
        games = (await asyncio.to_thread(
            lambda: supabase.table("classroom_game_scores").select("live_session_id,student_id")
                .in_("live_session_id", g_ids).execute()
        )).data or []
    taken = ans + games
    now = datetime.now(timezone.utc)
    out = []
    for r in rounds:
        room = by_id.get(r["classroom_id"], {})
        left = None
        if r.get("duration_s") and r.get("started_at"):
            left = max(0, int((_parse_ts(r["started_at"]) + timedelta(seconds=r["duration_s"]) - now).total_seconds()))
        out.append({
            **r,
            "classroom_name": room.get("name"),
            "by_teacher": r.get("teacher_id") == room.get("teacher_id"),
            "seconds_left": left,
            "participants": sum(1 for a in taken if a["live_session_id"] == r["id"]),
            "i_took_part": any(a["live_session_id"] == r["id"] and a["student_id"] == uid for a in taken),
        })
    return {
        "classes": [
            {"classroom_id": c["id"], "classroom_name": c["name"], "teacher_name": names.get(c.get("teacher_id"))}
            for c in classes
        ],
        "rounds": out,
    }

@app.get("/classroom_live/current/{classroom_id}")
async def classroom_live_current(classroom_id: str, authorization: Optional[str] = Header(default=None)):
    """Get the current active live session for a classroom (student polling)."""
    await _live_access(classroom_id, await _bearer_uid(authorization))
    res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .select(_LIVE_PUBLIC_COLS)
            .eq("classroom_id", classroom_id)
            .eq("status", "active")
            .order("started_at", desc=True)
            .limit(1)
            .execute()
    )
    return res.data[0] if res.data else None

@app.post("/classroom_live/end/{live_session_id}")
async def classroom_live_end(live_session_id: str, authorization: Optional[str] = Header(default=None)):
    """Teacher ends the round. Returns its final leaderboard and the answer key."""
    await _live_session_access(live_session_id, await _bearer_uid(authorization), host_only=True)
    await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .update({"status": "complete", "ended_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", live_session_id)
            .execute()
    )
    lb_res, key_res = await asyncio.gather(
        asyncio.to_thread(
            lambda: supabase.table("classroom_live_answers")
                .select("student_id,student_name,answer,is_correct,points,answered_at")
                .eq("live_session_id", live_session_id)
                .order("answered_at")
                .execute()
        ),
        asyncio.to_thread(
            lambda: supabase.table("classroom_live_keys")
                .select("correct_answer")
                .eq("live_session_id", live_session_id)
                .limit(1)
                .execute()
        ),
    )
    correct = key_res.data[0]["correct_answer"] if key_res.data else None
    return {"leaderboard": lb_res.data or [], "correct_answer": correct}

@app.get("/classroom_live/leaderboard/{live_session_id}")
async def classroom_live_leaderboard(live_session_id: str, authorization: Optional[str] = Header(default=None)):
    """Get current leaderboard for a live session."""
    await _live_session_access(live_session_id, await _bearer_uid(authorization))
    res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_answers")
            .select("student_id,student_name,answer,is_correct,points,answered_at")
            .eq("live_session_id", live_session_id)
            .order("answered_at")
            .execute()
    )
    return {"leaderboard": res.data or []}

@app.get("/classroom_live/reveal/{live_session_id}")
async def classroom_live_reveal(live_session_id: str, authorization: Optional[str] = Header(default=None)):
    """Correct answer for a round — only once the round has ended."""
    sess = await _live_session_access(live_session_id, await _bearer_uid(authorization))
    if sess["status"] != "complete":
        raise HTTPException(409, "Round still running")
    key_res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_keys")
            .select("correct_answer").eq("live_session_id", live_session_id).limit(1).execute()
    )
    return {"correct_answer": key_res.data[0]["correct_answer"] if key_res.data else None}

@app.get("/classroom_live/round/{live_session_id}")
async def classroom_live_round(live_session_id: str, authorization: Optional[str] = Header(default=None)):
    """Teacher projector view of one round: answers (question) or best runs (game)."""
    sess = await _live_session_access(live_session_id, await _bearer_uid(authorization))
    if sess.get("kind") == "game":
        g_res = await asyncio.to_thread(
            lambda: supabase.table("classroom_game_scores")
                .select("student_id,student_name,score,updated_at")
                .eq("live_session_id", live_session_id)
                .order("score", desc=True).execute()
        )
        return {"session": sess, "scores": g_res.data or []}
    a_res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_answers")
            .select("student_id,student_name,answer,is_correct,points,answered_at")
            .eq("live_session_id", live_session_id)
            .order("answered_at").execute()
    )
    return {"session": sess, "answers": a_res.data or []}

@app.get("/classroom_live/arena/{arena_id}/scoreboard")
async def classroom_live_arena_scoreboard(arena_id: str, authorization: Optional[str] = Header(default=None)):
    """Two independent leaderboards for an arena: question points and game points."""
    uid = await _bearer_uid(authorization)
    rounds_res = await asyncio.to_thread(
        lambda: supabase.table("classroom_live_sessions")
            .select("id,kind,classroom_id").eq("arena_id", arena_id).execute()
    )
    rounds = rounds_res.data or []
    if rounds:  # an arena belongs to one class; no rounds yet means nothing to reveal
        await _live_access(rounds[0]["classroom_id"], uid)
    q_ids = [r["id"] for r in rounds if r.get("kind") != "game"]
    answers, games = [], []
    if q_ids:
        a_res = await asyncio.to_thread(
            lambda: supabase.table("classroom_live_answers")
                .select("student_id,student_name,is_correct,points")
                .in_("live_session_id", q_ids).execute()
        )
        answers = a_res.data or []
    g_res = await asyncio.to_thread(
        lambda: supabase.table("classroom_game_scores")
            .select("student_id,student_name,score").eq("arena_id", arena_id).execute()
    )
    games = g_res.data or []

    q_board: dict = {}
    for a in answers:
        e = q_board.setdefault(a["student_id"], {"student_id": a["student_id"], "name": a.get("student_name") or "Student", "points": 0, "correct": 0, "answered": 0})
        e["points"] += a.get("points") or 0
        e["correct"] += 1 if a.get("is_correct") else 0
        e["answered"] += 1
    g_board: dict = {}
    for g in games:
        e = g_board.setdefault(g["student_id"], {"student_id": g["student_id"], "name": g.get("student_name") or "Student", "points": 0, "rounds": 0})
        e["points"] += g.get("score") or 0
        e["rounds"] += 1
    return {
        "question_rounds": len(q_ids),
        "game_rounds": len(rounds) - len(q_ids),
        "questions": sorted(q_board.values(), key=lambda e: -e["points"]),
        "games": sorted(g_board.values(), key=lambda e: -e["points"]),
    }


# ── Quick Join (guest accounts for live demos / classroom events) ────────────
# A visitor scans the class QR, types a name and is playing in seconds: the
# backend creates a pre-confirmed student account (no email round-trip),
# enrolls it in the classroom, and hands back one-time credentials that the
# browser immediately signs in with. Guests are tagged school="Guest (Quick Join)".

QUICK_JOIN_EMAIL_DOMAIN = "guest.kuasa.tech"
_quick_join_hits: dict = {}

def _quick_join_allow(key: str, limit: int, window_s: int) -> bool:
    now = time.time()
    hits = [t for t in _quick_join_hits.get(key, []) if now - t < window_s]
    if len(hits) >= limit:
        _quick_join_hits[key] = hits
        return False
    hits.append(now)
    _quick_join_hits[key] = hits
    return True

class QuickJoinRequest(BaseModel):
    code: str
    name: str = Field(..., min_length=1, max_length=40)

ARENA_PIN_TTL_HOURS = 4

async def _bearer_uid(authorization: Optional[str]) -> str:
    """User id from a verified Supabase access token (no unsigned-JWT fallback)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    uid = await _token_uid(token)
    if not uid:
        raise HTTPException(401, "Invalid or expired session")
    return uid

async def _classroom_by_code(code: str):
    """Resolve a 6-digit Live Arena game PIN (unexpired) or a class invite code."""
    code = code.strip()
    if re.fullmatch(r"\d{6}", code):
        now_iso = datetime.now(timezone.utc).isoformat()
        pin = await asyncio.to_thread(
            lambda: supabase.table("arena_pins").select("classroom_id")
                .eq("pin", code).gt("expires_at", now_iso).limit(1).execute()
        )
        if not pin.data:
            return None
        cid = pin.data[0]["classroom_id"]
        res = await asyncio.to_thread(
            lambda: supabase.table("classrooms")
                .select("id,name,subject").eq("id", cid).limit(1).execute()
        )
    else:
        res = await asyncio.to_thread(
            lambda: supabase.table("classrooms")
                .select("id,name,subject").eq("invite_code", code).limit(1).execute()
        )
    return res.data[0] if res.data else None

def _is_pin(code: str) -> bool:
    return bool(re.fullmatch(r"\d{6}", code.strip()))

async def _pin_seats(pin: str) -> dict:
    """Player limit for a game PIN and how many students have joined with it."""
    row, joined = await asyncio.gather(
        asyncio.to_thread(lambda: supabase.table("arena_pins").select("max_players").eq("pin", pin).limit(1).execute()),
        asyncio.to_thread(
            lambda: supabase.table("arena_pin_players").select("student_id", count="exact").eq("pin", pin).limit(1).execute()
        ),
    )
    limit = row.data[0].get("max_players") if row.data else None
    n = joined.count or 0
    return {"max_players": limit, "joined": n, "full": limit is not None and n >= limit}

async def _claim_seat(pin: str, uid: str) -> bool:
    """Take a seat in the game (atomic in Postgres). Rejoining keeps the seat."""
    res = await asyncio.to_thread(
        lambda: supabase.rpc("claim_arena_seat", {"p_pin": pin.strip(), "p_student": uid}).execute()
    )
    return res.data is True

GAME_FULL = "This game is full. Ask your teacher to raise the player limit."

class ArenaPinRequest(BaseModel):
    classroom_id: str
    teacher_id: Optional[str] = None  # ignored: the caller comes from the bearer token

@app.post("/classroom_live/pin")
async def classroom_live_pin(req: ArenaPinRequest, authorization: Optional[str] = Header(default=None)):
    """Teacher opens Live Arena: reuse the class's unexpired game PIN (extending it)
    or issue a new 6-digit one. PINs expire so old codes stop letting guests in."""
    uid = await _bearer_uid(authorization)
    if not await _is_live_host(req.classroom_id, uid):
        raise HTTPException(403, "Only the class teacher can open a game PIN")
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(hours=ARENA_PIN_TTL_HOURS)).isoformat()
    existing = await asyncio.to_thread(
        lambda: supabase.table("arena_pins").select("pin")
            .eq("classroom_id", req.classroom_id).gt("expires_at", now.isoformat())
            .order("created_at").limit(1).execute()
    )
    if existing.data:
        pin = existing.data[0]["pin"]
        await asyncio.to_thread(
            lambda: supabase.table("arena_pins").update({"expires_at": expires}).eq("pin", pin).execute()
        )
        return {"pin": pin, "expires_at": expires, **await _pin_seats(pin)}
    # Expired PINs free their number up again.
    await asyncio.to_thread(
        lambda: supabase.table("arena_pins").delete().lt("expires_at", now.isoformat()).execute()
    )
    for _ in range(8):
        pin = f"{secrets.randbelow(900_000) + 100_000}"
        try:
            await asyncio.to_thread(
                lambda: supabase.table("arena_pins").insert({
                    "pin": pin, "classroom_id": req.classroom_id,
                    "created_by": uid, "expires_at": expires,
                }).execute()
            )
            break
        except Exception:
            continue  # PIN taken by another class — draw again
    else:
        raise HTTPException(503, "Couldn't issue a game PIN — try again")
    # Two screens opening at once can each issue a PIN; both settle on the oldest.
    active = await _active_pins(req.classroom_id)
    for extra in active[1:]:
        await asyncio.to_thread(lambda p=extra: supabase.table("arena_pins").delete().eq("pin", p).execute())
    pin = active[0] if active else pin
    return {"pin": pin, "expires_at": expires, **await _pin_seats(pin)}

async def _active_pins(classroom_id: str) -> list:
    """The class's unexpired game PINs, oldest first (the first one is the real one)."""
    res = await asyncio.to_thread(
        lambda: supabase.table("arena_pins").select("pin")
            .eq("classroom_id", classroom_id).gt("expires_at", datetime.now(timezone.utc).isoformat())
            .order("created_at").execute()
    )
    return [r["pin"] for r in res.data or []]

# ── Classroom scoreboard: teacher-visible reward scores, teacher-editable ─────
# The score is the student's lifetime reward total from the coin ledger. Spending coins on perks
# does not lower it; teacher awards and corrections (reason 'teacher_award') count.
_SCORE_EXCLUDED_REASONS = {"perk_purchase", "purchase_refund"}


class ScoreAwardRequest(BaseModel):
    amount: int = Field(ge=-100, le=100)
    note: Optional[str] = Field(default=None, max_length=120)


async def _score_totals(student_ids: list) -> dict:
    """{student_id: {"score": lifetime reward total, "balance": spendable coins}} for the given students."""
    totals = {sid: {"score": 0, "balance": 0} for sid in student_ids}
    if not student_ids:
        return totals
    rows = await asyncio.to_thread(
        lambda: _fetch_pages(lambda lo, hi: supabase.table("coin_transactions")
            .select("student_id,amount,reason").in_("student_id", student_ids).range(lo, hi).execute())
    )
    for r in rows:
        t = totals.get(r["student_id"])
        if t is None:
            continue
        amt = int(r.get("amount") or 0)
        t["balance"] += amt
        if r.get("reason") not in _SCORE_EXCLUDED_REASONS:
            t["score"] += amt
    return totals


async def _classroom_student_ids(classroom_id: str) -> list:
    res = await asyncio.to_thread(
        lambda: _fetch_pages(lambda lo, hi: supabase.table("classroom_members")
            .select("student_id").eq("classroom_id", classroom_id).range(lo, hi).execute())
    )
    return [r["student_id"] for r in res]


@app.get("/classroom/{classroom_id}/scoreboard")
async def classroom_scoreboard(classroom_id: str, authorization: Optional[str] = Header(default=None)):
    """Reward score and spendable balance for every student in the class (class teacher or admin only)."""
    uid = await _bearer_uid(authorization)
    if not await _is_live_host(classroom_id, uid):
        raise HTTPException(403, "Only the class teacher can view this scoreboard")
    totals = await _score_totals(await _classroom_student_ids(classroom_id))
    return {"classroom_id": classroom_id,
            "students": [{"student_id": sid, **t} for sid, t in totals.items()]}


@app.post("/classroom/{classroom_id}/students/{student_id}/award")
async def classroom_award_score(classroom_id: str, student_id: str, req: ScoreAwardRequest,
                                authorization: Optional[str] = Header(default=None)):
    """Teacher adds (or, with a negative amount, corrects) a student's reward score. Logged in the coin ledger."""
    uid = await _bearer_uid(authorization)
    if not await _is_live_host(classroom_id, uid):
        raise HTTPException(403, "Only the class teacher can change scores")
    if req.amount == 0:
        raise HTTPException(400, "Amount can't be zero")
    if student_id not in await _classroom_student_ids(classroom_id):
        raise HTTPException(404, "That student isn't in this classroom")
    before = (await _score_totals([student_id]))[student_id]
    if before["balance"] + req.amount < 0:
        raise HTTPException(400, f"That would take the student below zero (they have {before['balance']} coins to spend)")
    note = (req.note or "").strip()
    await asyncio.to_thread(
        lambda: supabase.table("coin_transactions").insert({
            "student_id": student_id, "amount": req.amount, "reason": "teacher_award",
            "meta": {"teacher_id": uid, "classroom_id": classroom_id, "note": note},
        }).execute()
    )
    return {"student_id": student_id, "score": before["score"] + req.amount, "balance": before["balance"] + req.amount}


class ArenaPinLimitRequest(BaseModel):
    classroom_id: str
    teacher_id: Optional[str] = None  # ignored: the caller comes from the bearer token
    max_players: Optional[int] = Field(default=None, ge=1, le=500)  # None = no limit

@app.post("/classroom_live/pin/limit")
async def classroom_live_pin_limit(req: ArenaPinLimitRequest, authorization: Optional[str] = Header(default=None)):
    """Teacher sets how many students may join with the class's game PIN. Lowering it
    below the number already in only stops new joins; nobody is removed."""
    if not await _is_live_host(req.classroom_id, await _bearer_uid(authorization)):
        raise HTTPException(403, "Only the class teacher can change the player limit")
    now_iso = datetime.now(timezone.utc).isoformat()
    res = await asyncio.to_thread(
        lambda: supabase.table("arena_pins").update({"max_players": req.max_players})
            .eq("classroom_id", req.classroom_id).gt("expires_at", now_iso).execute()
    )
    pins = await _active_pins(req.classroom_id)
    if not res.data or not pins:
        raise HTTPException(404, "No active game PIN — reopen Live Arena")
    return await _pin_seats(pins[0])

@app.get("/quick_join/{code}")
async def quick_join_lookup(code: str):
    """Public: resolve a game PIN or invite code to the classroom for the join screen."""
    room = await _classroom_by_code(code)
    if not room:
        raise HTTPException(404, "Invalid class code")
    seats = await _pin_seats(code.strip()) if _is_pin(code) else {"max_players": None, "joined": 0, "full": False}
    return {"classroom_id": room["id"], "classroom_name": room["name"], "subject": room.get("subject"), **seats}

class QuickJoinEnrollRequest(BaseModel):
    code: str

@app.post("/quick_join/enroll")
async def quick_join_enroll(req: QuickJoinEnrollRequest, authorization: Optional[str] = Header(default=None)):
    """A signed-in student joins by game PIN or invite code (the Supabase RPC only
    understands invite codes)."""
    uid = await _bearer_uid(authorization)
    room = await _classroom_by_code(req.code)
    if not room:
        raise HTTPException(404, "Invalid class code")
    if _is_pin(req.code) and not await _claim_seat(req.code, uid):
        raise HTTPException(409, GAME_FULL)
    await asyncio.to_thread(
        lambda: supabase.table("classroom_members")
            .upsert({"classroom_id": room["id"], "student_id": uid},
                    on_conflict="classroom_id,student_id", ignore_duplicates=True)
            .execute()
    )
    return {"classroom_id": room["id"], "classroom_name": room["name"]}

@app.post("/quick_join")
async def quick_join(req: QuickJoinRequest, request: Request):
    name = re.sub(r"\s+", " ", req.name).strip()
    if not name:
        raise HTTPException(400, "Please enter your name")
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "?")
    # A whole room often shares one NAT'd IP, so the per-IP cap is generous;
    # the per-class cap bounds total guest creation.
    if not _quick_join_allow(f"ip:{ip}", 80, 600) or not _quick_join_allow(f"code:{req.code}", 300, 3600):
        raise HTTPException(429, "Too many joins right now — try again in a minute")
    room = await _classroom_by_code(req.code)
    if not room:
        raise HTTPException(404, "Invalid class code")
    pin = req.code.strip() if _is_pin(req.code) else None
    # Cheap check first so a full game doesn't create a guest account at all.
    if pin and (await _pin_seats(pin))["full"]:
        raise HTTPException(409, GAME_FULL)

    email = f"guest-{_uuid.uuid4().hex[:12]}@{QUICK_JOIN_EMAIL_DOMAIN}"
    password = secrets.token_urlsafe(18)
    try:
        created = await asyncio.to_thread(lambda: supabase.auth.admin.create_user({
            "email": email,
            "password": password,
            "email_confirm": True,
            "user_metadata": {"full_name": name, "role": "student", "school": "Guest (Quick Join)"},
        }))
    except Exception as e:
        log_error(e, "quick_join.create_user")
        raise HTTPException(500, "Could not create a guest account")
    user_id = created.user.id
    if pin and not await _claim_seat(pin, user_id):
        # Someone took the last seat between the check and now.
        await asyncio.to_thread(lambda: supabase.auth.admin.delete_user(user_id))
        raise HTTPException(409, GAME_FULL)
    await asyncio.to_thread(
        lambda: supabase.table("classroom_members")
            .upsert({"classroom_id": room["id"], "student_id": user_id},
                    on_conflict="classroom_id,student_id", ignore_duplicates=True)
            .execute()
    )
    return {"email": email, "password": password, "classroom_id": room["id"], "classroom_name": room["name"]}


# ── Command Centre: edit AI slides/quizzes and send them to classes ──────────
# Shared AI content (owner_id NULL) is never changed in place: the first edit saves a
# copy owned by the teacher (lesson decks are cached per topic and served to everyone).
# Later edits update that copy. The teacher's Command Centre cards are repointed to it.

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_CC_THREAD = "00000000-0000-0000-0000-000000000001"   # thread the Command Centre reads


def _check_uuid(value: str, what: str) -> None:
    if not _UUID_RE.match(value or ""):
        raise HTTPException(status_code=404, detail=f"{what} not found.")


async def _editable_row(table: str, row_id: str, uid: str, what: str) -> dict:
    _check_uuid(row_id, what)
    res = await asyncio.to_thread(lambda: supabase.table(table).select("*").eq("id", row_id).limit(1).execute())
    if not res.data:
        raise HTTPException(status_code=404, detail=f"{what} not found.")
    row = res.data[0]
    if row.get("owner_id") and row["owner_id"] != uid and not await _is_admin(uid):
        raise HTTPException(status_code=403, detail=f"This {what.lower()} belongs to another teacher.")
    return row


async def _repoint_cc_cards(uid: str, key: str, old_id: str, new_id: str, extra: dict) -> None:
    """Point the teacher's Command Centre cards for old_id at their edited copy."""
    try:
        res = await asyncio.to_thread(
            lambda: supabase.table("teacher_chat").select("id, artifacts")
            .eq("teacher_id", uid).filter("artifacts", "cs", json.dumps([{key: old_id}])).execute()
        )
        for msg in res.data or []:
            arts = [
                {**a, key: new_id, "edited": True, **extra} if a.get(key) == old_id else a
                for a in (msg.get("artifacts") or [])
            ]
            await asyncio.to_thread(
                lambda m=msg, a=arts: supabase.table("teacher_chat").update({"artifacts": a}).eq("id", m["id"]).execute()
            )
    except Exception as e:
        print(f"[command_centre] repoint cards failed: {e}")


class LessonEditRequest(BaseModel):
    title: Optional[str] = None
    slides: List[dict] = Field(..., min_length=1, max_length=40)


@app.put("/teacher/lesson/{lesson_id}")
async def teacher_edit_lesson(lesson_id: str, req: LessonEditRequest,
                              teacher_uid: str = Depends(_teacher_auth)):
    row = await _editable_row("generated_lessons", lesson_id, teacher_uid, "Lesson")
    slides = []
    for s in req.slides:
        title = str(s.get("title") or "").strip()
        bullets = [str(b).strip() for b in (s.get("bullets") or []) if str(b).strip()]
        if not title and not bullets:
            continue
        slides.append({**s, "title": title, "bullets": bullets})
    if not slides:
        raise HTTPException(status_code=400, detail="Add at least one slide with a title or bullet.")

    notes_json = dict(row.get("notes_json") or {})
    title = (req.title or "").strip() or row.get("title") or row.get("topic")
    notes_json.update({"slides": slides, "title": title})
    fields = {"title": title, "notes_json": notes_json, "updated_at": "now()"}

    if row.get("owner_id"):
        await asyncio.to_thread(lambda: supabase.table("generated_lessons").update(fields).eq("id", lesson_id).execute())
        return {"lesson_id": lesson_id, "copied": False}

    # Shared deck → the teacher's own copy (one per deck key; re-editing the original updates it).
    copy = {
        "topic": row["topic"], "subject": row["subject"], "form_level": row["form_level"],
        "language": row["language"], "dskp_code": row.get("dskp_code"),
        "notes_content": row.get("notes_content"), "owner_id": teacher_uid,
        "source_lesson_id": lesson_id, **fields,
    }
    res = await asyncio.to_thread(
        lambda: supabase.table("generated_lessons")
        .upsert(copy, on_conflict="topic,subject,form_level,language,owner_id").execute()
    )
    new_id = res.data[0]["id"]
    await _repoint_cc_cards(teacher_uid, "lesson_id", lesson_id, new_id, {"title": title})
    return {"lesson_id": new_id, "copied": True}


class QuizEditRequest(BaseModel):
    topic: Optional[str] = None
    questions: List[dict] = Field(..., min_length=1, max_length=50)


def _clean_quiz_questions(questions: List[dict], qtype: str) -> List[dict]:
    out = []
    for i, q in enumerate(questions, 1):
        text = str(q.get("question") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail=f"Question {i} is empty.")
        q = {**q, "question": text}
        if (q.get("question_type") or qtype) == "mcq":
            opts = [str(o).strip() for o in (q.get("options") or []) if str(o).strip()]
            if len(opts) < 2:
                raise HTTPException(status_code=400, detail=f"Question {i} needs at least 2 options.")
            if len(set(opts)) != len(opts):
                raise HTTPException(status_code=400, detail=f"Question {i} has two identical options.")
            correct = str(q.get("correct_answer") or "").strip()
            if correct not in opts:
                raise HTTPException(status_code=400, detail=f"Question {i}: pick which option is correct.")
            q.update({"options": opts, "correct_answer": correct})
        out.append(q)
    return out


@app.put("/teacher/quiz/{quiz_id}")
async def teacher_edit_quiz(quiz_id: str, req: QuizEditRequest,
                            teacher_uid: str = Depends(_teacher_auth)):
    row = await _editable_row("quizzes", quiz_id, teacher_uid, "Quiz")
    questions = _clean_quiz_questions(req.questions, row.get("question_type") or "mcq")
    topic = (req.topic or "").strip() or row.get("topic")
    fields = {"topic": topic, "questions_jsonb": questions, "num_questions": len(questions), "updated_at": "now()"}

    if row.get("owner_id"):
        await asyncio.to_thread(lambda: supabase.table("quizzes").update(fields).eq("id", quiz_id).execute())
        return {"quiz_id": quiz_id, "copied": False}

    copy = {k: row.get(k) for k in ("lesson_id", "difficulty_level", "question_type", "language")}
    copy.update({**fields, "owner_id": teacher_uid, "source_quiz_id": quiz_id})
    res = await asyncio.to_thread(lambda: supabase.table("quizzes").insert(copy).execute())
    new_id = res.data[0]["id"]
    await _repoint_cc_cards(teacher_uid, "quiz_id", quiz_id, new_id,
                            {"topic": topic, "num_questions": len(questions)})
    return {"quiz_id": new_id, "copied": True}


class DistributeRequest(BaseModel):
    kind: str                                   # "lesson" | "quiz"
    content_id: str
    classroom_ids: List[str] = Field(..., min_length=1)
    subject: str = ""                           # quizzes have no subject column
    instructions: str = ""
    due_at: Optional[str] = None


@app.post("/teacher/distribute")
async def teacher_distribute(req: DistributeRequest, teacher_uid: str = Depends(_teacher_auth)):
    """Assign a slide deck or quiz to every student in the chosen classes (skips students
    who already have it pending), and log it in the Command Centre."""
    if req.kind not in ("lesson", "quiz"):
        raise HTTPException(status_code=400, detail="kind must be 'lesson' or 'quiz'.")
    table, what = ("generated_lessons", "Lesson") if req.kind == "lesson" else ("quizzes", "Quiz")
    row = await _editable_row(table, req.content_id, teacher_uid, what)

    q = supabase.table("classrooms").select("id, name").in_("id", req.classroom_ids)
    if not await _is_admin(teacher_uid):
        q = q.eq("teacher_id", teacher_uid)
    classes = (await asyncio.to_thread(lambda: q.execute())).data or []
    if not classes:
        raise HTTPException(status_code=400, detail="Pick at least one of your classes.")
    mem = await asyncio.to_thread(
        lambda: supabase.table("classroom_members").select("student_id")
        .in_("classroom_id", [c["id"] for c in classes]).execute()
    )
    student_ids = sorted({m["student_id"] for m in (mem.data or [])})
    if not student_ids:
        raise HTTPException(status_code=400, detail="Those classes have no students yet.")

    id_col = "lesson_id" if req.kind == "lesson" else "quiz_id"
    already = await asyncio.to_thread(
        lambda: supabase.table("assigned_tasks").select("student_id").eq(id_col, req.content_id)
        .in_("status", ["pending", "in_progress"]).in_("student_id", student_ids).execute()
    )
    skip = {r["student_id"] for r in (already.data or [])}
    targets = [s for s in student_ids if s not in skip]

    topic = row.get("topic") or ""
    subject = row.get("subject") or req.subject
    if not subject and row.get("lesson_id"):
        les = await asyncio.to_thread(
            lambda: supabase.table("generated_lessons").select("subject").eq("id", row["lesson_id"]).limit(1).execute()
        )
        subject = (les.data or [{}])[0].get("subject") or ""
    instructions = req.instructions.strip() or (
        f"Go through the slides on {topic}." if req.kind == "lesson" else f"Answer the quiz on {topic}."
    )
    if targets:
        base = {
            "subject": subject, "topic": topic, "task_type": req.kind, "instructions": instructions,
            "teacher_note": "Sent from Command Centre", "priority_score": 0.7, "status": "pending",
            id_col: req.content_id,
        }
        if req.due_at:
            base["due_at"] = req.due_at
        await asyncio.to_thread(
            lambda: supabase.table("assigned_tasks").insert([{**base, "student_id": s} for s in targets]).execute()
        )

    class_names = [c["name"] for c in classes]
    label = "slides" if req.kind == "lesson" else "quiz"
    reply = (f"Sent '{topic}' {label} to {len(targets)} student(s) in {', '.join(class_names)}."
             + (f" {len(skip)} already had it." if skip else ""))
    if targets:
        await asyncio.to_thread(
            save_teacher_turn, teacher_uid, _CC_THREAD, "assistant", reply,
            [{"type": "assignment", "topic": topic, "subject": subject, "task_type": req.kind,
              "student_count": len(targets), "classes": class_names, id_col: req.content_id}],
        )
    return {"assigned": len(targets), "skipped": len(skip), "classes": class_names, "message": reply}


async def _student_quiz_access(quiz_id: str, uid: str, role: str) -> dict:
    _check_uuid(quiz_id, "Quiz")
    res = await asyncio.to_thread(lambda: supabase.table("quizzes").select("*").eq("id", quiz_id).limit(1).execute())
    if not res.data:
        raise HTTPException(status_code=404, detail="Quiz not found.")
    if role not in ("teacher", "admin"):
        task = await asyncio.to_thread(
            lambda: supabase.table("assigned_tasks").select("id").eq("quiz_id", quiz_id)
            .eq("student_id", uid).limit(1).execute()
        )
        if not task.data:
            raise HTTPException(status_code=403, detail="This quiz wasn't assigned to you.")
    return res.data[0]


@app.get("/student/quiz/{quiz_id}")
async def student_get_quiz(quiz_id: str, auth: tuple = Depends(require_any_auth)):
    """An assigned quiz without its answers (graded server-side on submit)."""
    quiz = await _student_quiz_access(quiz_id, *auth)
    return {
        "id": quiz["id"], "topic": quiz.get("topic"), "language": quiz.get("language"),
        "question_type": quiz.get("question_type") or "mcq",
        "questions": [_strip_answer_fields(q) for q in (quiz.get("questions_jsonb") or [])],
    }


class QuizSubmitRequest(BaseModel):
    answers: List[str]
    task_id: Optional[str] = None


@app.post("/student/quiz/{quiz_id}/submit")
async def student_submit_quiz(quiz_id: str, req: QuizSubmitRequest, auth: tuple = Depends(require_any_auth)):
    uid, role = auth
    quiz = await _student_quiz_access(quiz_id, uid, role)
    questions = quiz.get("questions_jsonb") or []
    qtype = quiz.get("question_type") or "mcq"
    results, score, gradable = [], 0, 0
    for i, q in enumerate(questions):
        ans = (req.answers[i] if i < len(req.answers) else "").strip()
        is_mcq = (q.get("question_type") or qtype) == "mcq"
        correct = None
        if is_mcq:
            gradable += 1
            opts = q.get("options") or []
            key = q.get("correct_answer") or ""
            # correct_answer is the option text; tolerate a bare letter from older rows.
            if len(key) == 1 and key.upper() in "ABCDEF" and ord(key.upper()) - 65 < len(opts):
                key = opts[ord(key.upper()) - 65]
            correct = ans == key
            score += int(correct)
        results.append({
            "correct": correct, "your_answer": ans,
            "correct_answer": q.get("correct_answer"),
            "model_answer": q.get("model_answer") or q.get("model_essay"),
            "explanation": (q.get("distractor_rationale") or {}).get(ans) if is_mcq and not correct else None,
        })
    # Record the score on the caller's task for this quiz (the given task_id, else their
    # latest one). The first attempt counts: a retake gets feedback but keeps the stored score.
    q = supabase.table("assigned_tasks").select("id, score, max_score")\
        .eq("student_id", uid).eq("quiz_id", quiz_id)
    if req.task_id and _UUID_RE.match(req.task_id):
        q = q.eq("id", req.task_id)
    task_rows = (await asyncio.to_thread(lambda: q.order("assigned_at", desc=True).limit(1).execute())).data
    recorded = None
    if task_rows:
        task = task_rows[0]
        if task.get("score") is None:
            await asyncio.to_thread(
                lambda: supabase.table("assigned_tasks").update({
                    "status": "completed", "completed_at": "now()",
                    "score": score, "max_score": gradable, "submitted_answers": req.answers,
                }).eq("id", task["id"]).execute()
            )
            recorded = {"score": score, "max_score": gradable, "first_attempt": True}
        else:
            recorded = {"score": task["score"], "max_score": task.get("max_score"), "first_attempt": False}
    return {"score": score, "total": gradable, "results": results, "recorded": recorded}


# ── Health check ─────────────────────────────────────────────────────────────

@app.get("/health")
async def health_check():
    """Returns service health and the data source backend being used."""
    supabase_url = os.environ.get("SUPABASE_URL", "")
    if "supabase.co" in supabase_url:
        data_source = "supabase"
        data_source_host = supabase_url.split("//")[-1].split(".supabase")[0] + ".supabase.co"
    elif "run.app" in supabase_url:
        data_source = "cloud_sql_via_proxy"
        data_source_host = supabase_url.split("//")[-1].split("/")[0]
    else:
        data_source = "unknown"
        data_source_host = supabase_url.split("//")[-1].split("/")[0] if supabase_url else "not_set"
    try:
        result = await asyncio.to_thread(
            lambda: supabase.table("profiles").select("id").limit(1).execute()
        )
        db_reachable = bool(result.data is not None)
    except Exception:
        db_reachable = False
    return {
        "status": "ok",
        "data_source": data_source,
        "data_source_host": data_source_host,
        "db_reachable": db_reachable,
    }

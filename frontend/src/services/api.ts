export const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "https://api.skor.space";

import { supabase } from "@/integrations/supabase/client";
import { getAnchorItem, putAnchorItem, anchorKey } from "@/lib/offlineDb";

export interface ClassMasteryItem {
  subject: string;
  mastery: number;
  class_average?: number;
  topics_mastered?: string[];
}

export interface RecentAlert {
  student_id?: string;
  student_name?: string;
  subject?: string;
  diagnostic_tag?: string;
  topic?: string;
  severity?: "destructive" | "warning" | "success" | string;
  category?: string;
  observation?: string;
  action?: string;
}

export interface FlaggedStudent {
  student_id: string;
  student_name?: string | null;
  topic: string;
  error_category: string;
  wrong_count: number;
  root_cause: string;
  last_seen: string;
  intervention_script: string;
  suggested_activity: string;
}

export interface MisconceptionCluster {
  error_category: string;
  student_count: number;
  topics_affected: string[];
}

export interface DifferentiatedGroup {
  name: string;
  tier: "support" | "core" | "extension";
  student_ids: string[];
  student_count: number;
  activity_suggestion: string;
  task_type: string;
  instructions: string;
  teacher_tip: string;
}

export interface DifferentiatedPlanResult {
  error_category: string;
  groups: DifferentiatedGroup[];
  tasks_assigned: number;
}

export async function generateDifferentiatedPlan(req: {
  error_category: string;
  topics_affected: string[];
  student_diagnostics: StudentDiagnostic[];
}): Promise<DifferentiatedPlanResult> {
  const res = await fetch(`${BASE_URL}/teacher/generate_differentiated_plan`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(req),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<DifferentiatedPlanResult>;
}

export interface StudentDiagnosticTopic {
  topic: string;
  subject: string;
  error_category: string;
  wrong_count: number;
  root_cause: string;
  intervention_script: string;
  suggested_activity: string;
}

export interface StudentDiagnostic {
  student_id: string;
  student_name: string | null;
  total_errors: number;
  topics: StudentDiagnosticTopic[];
  dominant_error: string;
  intervention_script: string;
  suggested_activity: string;
  last_seen: string | null;
}

export interface StudentWrongAnswer {
  id: string;
  created_at: string;
  topic: string | null;
  subject: string | null;
  kbat_level: string | null;
  question_type: string | null;
  question_text: string | null;   // null for answers logged before questions were stored
  options_json: string[] | Record<string, string> | null;
  correct_answer: string | null;
  student_answer: string | null;
  feedback_text: string | null;
  error_category: string | null;
  root_cause: string | null;
}

/** A student's wrong answers, newest first (teacher's own students only). */
export async function fetchStudentWrongAnswers(studentId: string, limit = 20): Promise<StudentWrongAnswer[]> {
  const res = await fetch(
    `${BASE_URL}/teacher/student/${encodeURIComponent(studentId)}/wrong_answers?limit=${limit}`,
    { headers: await authHeader(), cache: "no-store" },
  );
  if (!res.ok) throw new ApiResponseError(res.status);
  return ((await res.json()) as { questions?: StudentWrongAnswer[] }).questions ?? [];
}

export type RosterStatus = "needs_help" | "some_mistakes" | "doing_fine" | "not_started";

/** Every student in the selected class (only sent for a class or a teacher's own classes). */
export interface RosterStudent {
  student_id: string;
  student_name: string | null;
  status: RosterStatus;
  answered: number;
  correct: number;
  accuracy: number | null; // 0–100
  last_active: string | null;
}

export interface InsightClass {
  id: string;
  name: string;
  member_count: number;
  teacher_name: string | null;
  is_mine: boolean;
}

/** Classes the caller can pick on the Insights tab (own classes; every class for an admin). */
export async function fetchInsightClasses(): Promise<{ role: string; classes: InsightClass[] }> {
  const res = await fetch(`${BASE_URL}/teacher/insight_classes`, { headers: await authHeader(), cache: "no-store" });
  if (!res.ok) throw new ApiResponseError(res.status);
  const raw = (await res.json()) as { role?: string; classes?: InsightClass[] };
  return { role: raw.role ?? "", classes: Array.isArray(raw.classes) ? raw.classes : [] };
}

export interface TeacherInsightsResponse {
  roster: RosterStudent[] | null; // null = not available for this scope (admin "all classes")
  /** true when the server has no figures yet for this scope and is computing them */
  pending: boolean;
  class_mastery: ClassMasteryItem[];
  recent_alerts: RecentAlert[];
  active_students?: number;
  class_average_mastery?: number;
  weakest_topic?: string;
  flagged_students: FlaggedStudent[];
  misconception_clusters: MisconceptionCluster[];
  student_diagnostics: StudentDiagnostic[];
}


export async function fetchTeacherInsights(
  forceRefresh = false,
  classroomId?: string | null,
): Promise<TeacherInsightsResponse> {
  const cls = classroomId ? `&classroom_id=${encodeURIComponent(classroomId)}` : "";
  const url = forceRefresh
    ? `${BASE_URL}/teacher_insights?force_refresh=true${cls}`
    : `${BASE_URL}/teacher_insights?t=${Date.now()}${cls}`;
  const res = await fetch(url, {
    method: "GET",
    cache: "no-store",
    headers: await authHeader(),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  const raw = (await res.json()) as {
    class_mastery?: Array<{
      subject?: string;
      mastery?: number;
      progress?: number;
      class_average?: number;
      topics_mastered?: string[];
    }>;
    recent_alerts?: RecentAlert[];
    active_students?: number;
    class_average_mastery?: number;
    weakest_topic?: string;
    flagged_students?: FlaggedStudent[];
    misconception_clusters?: MisconceptionCluster[];
    student_diagnostics?: StudentDiagnostic[];
    roster?: RosterStudent[] | null;
    cached_at?: number | null;
    refreshing?: boolean;
  };


  const class_mastery: ClassMasteryItem[] = (raw.class_mastery ?? [])
    .map((m) => ({
      subject: (m?.subject ?? "").trim(),
      mastery:
        typeof m?.mastery === "number"
          ? m.mastery
          : typeof m?.progress === "number"
            ? m.progress
            : 0,
      class_average: typeof m?.class_average === "number" ? m.class_average : undefined,
      topics_mastered: Array.isArray(m?.topics_mastered) ? m.topics_mastered : undefined,
    }))
    .filter((m) => m.subject.length > 0);

  // Derive KPIs locally when the backend omits them.
  const nonZero = class_mastery.filter((m) => m.mastery > 0);
  const derivedAvg =
    nonZero.length > 0
      ? Math.round(nonZero.reduce((s, m) => s + m.mastery, 0) / nonZero.length)
      : undefined;
  const weakest = nonZero.length > 0
    ? nonZero.reduce((min, m) => (m.mastery < min.mastery ? m : min), nonZero[0])
    : undefined;

  return {
    roster: Array.isArray(raw.roster) ? raw.roster : null,
    pending: !raw.cached_at && raw.refreshing === true,
    class_mastery,
    recent_alerts: Array.isArray(raw.recent_alerts) ? raw.recent_alerts : [],
    active_students: raw.active_students,
    class_average_mastery:
      typeof raw.class_average_mastery === "number" ? raw.class_average_mastery : derivedAvg,
    weakest_topic:
      typeof raw.weakest_topic === "string" && raw.weakest_topic.trim().length > 0
        ? raw.weakest_topic
        : weakest?.subject,
    flagged_students: Array.isArray(raw.flagged_students) ? raw.flagged_students : [],
    misconception_clusters: Array.isArray(raw.misconception_clusters) ? raw.misconception_clusters : [],
    student_diagnostics: Array.isArray(raw.student_diagnostics) ? raw.student_diagnostics : [],
  };

}

export interface SubjectWithTopics {
  display_label: string;
  name: string;
  subject: string;
  curriculum: string;
  form: number | null;
  topics: string[];
  /** Curated writing themes shown only in essay mode (language subjects only). */
  essay_topics: string[];
}

/**
 * Fetch the catalog of subjects and their topics from the backend.
 * GET /subjects → { subjects: [{ subject, topics: [] }] }
 */
export async function fetchSubjects(formLevel?: number): Promise<SubjectWithTopics[]> {
  const cacheKey = `kp_subjects_cache_${formLevel ?? "all"}`;
  try {
    const out = await fetchSubjectsOnline(formLevel);
    try { localStorage.setItem(cacheKey, JSON.stringify(out)); } catch { /* storage blocked */ }
    return out;
  } catch (err) {
    if (!isOffline() && !isNetworkError(err)) throw err;
    // Offline: the last list this device loaded, else what the downloaded bank covers.
    try {
      const cached = localStorage.getItem(cacheKey);
      if (cached) return JSON.parse(cached) as SubjectWithTopics[];
    } catch { /* fall through */ }
    const { packSubjects } = await import("@/lib/offlinePacks");
    const fromPack = await packSubjects();
    if (!fromPack.length) throw err;
    return fromPack.map(({ subject, topics }) => ({
      display_label: subject, name: subject, subject, curriculum: "KSSM",
      form: formLevel ?? null, topics, essay_topics: [],
    }));
  }
}

async function fetchSubjectsOnline(formLevel?: number): Promise<SubjectWithTopics[]> {
  const qs = typeof formLevel === "number" ? `?form_level=${formLevel}` : "";
  const url = `${BASE_URL}/subjects${qs}`;
  console.log("[Skor API] GET subjects → resolved URL:", url, "(origin:", typeof window !== "undefined" ? window.location.origin : "ssr", ")");
  const res = await fetch(url, { method: "GET" });
  console.log("[Skor API] /subjects status:", res.status, res.statusText);
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    console.error("[Skor API] /subjects error body:", text);
    throw new ApiResponseError(res.status);
  }
  const data = (await res.json()) as {
    subjects?: Array<{
      display_label?: string;
      name?: string;
      subject?: string;
      curriculum?: string;
      form?: number | null;
      topics?: string[];
      essay_topics?: string[];
    }>;
  };
  console.log("[Skor API] /subjects raw response:", data);
  const seen = new Set<string>();
  const out: SubjectWithTopics[] = [];
  for (const item of data?.subjects ?? []) {
    const name = (item?.subject ?? "").trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    const topics = Array.isArray(item?.topics)
      ? item!.topics!.map((t) => (typeof t === "string" ? t.trim() : "")).filter((t) => t.length > 0)
      : [];
    const essayTopics = Array.isArray(item?.essay_topics)
      ? item!.essay_topics!.map((t) => (typeof t === "string" ? t.trim() : "")).filter((t) => t.length > 0)
      : [];
    out.push({
      display_label: (item?.display_label ?? item?.name ?? name).trim(),
      name: (item?.name ?? name).trim(),
      subject: name,
      curriculum: (item?.curriculum ?? "").trim(),
      form: item?.form ?? null,
      topics,
      essay_topics: essayTopics,
    });
  }
  return out.filter((s) => s.subject.length > 0);
}


export type QuestionType = "mcq" | "short_answer" | "essay" | "listening";

export interface LessonKeyTerm {
  term: string;
  definition: string;
}

export interface LessonMindmapBranch {
  label: string;
  children?: string[];
}

export type LessonSlideLayout =
  | "title"
  | "objectives"
  | "concept"
  | "formula"
  | "example"
  | "mistakes"
  | "recap";

export interface LessonSlide {
  layout?: LessonSlideLayout;
  title?: string;
  subtitle?: string;
  bullets?: string[];
  /** Short description of an ideal image/diagram for this slide. */
  visual?: string;
  /** Mermaid definition for a structured diagram (process/hierarchy/comparison). */
  diagram?: string;
  /** Real stock image (Pexels) chosen for this slide, when available. */
  image_url?: string;
  /** Teacher script — what to say aloud on this slide. */
  notes?: string;
}

export interface Lesson {
  id?: string;
  title?: string;
  subject?: string;
  topic?: string;
  summary?: string;
  notes_markdown?: string;
  key_terms?: LessonKeyTerm[];
  worked_example?: string;
  /** Presentation-ready deck authored by the lesson agent (8-12 slides). */
  slides?: LessonSlide[];
  mindmap?: {
    root?: string;
    branches?: LessonMindmapBranch[];
  };
}

export interface SubPart {
  label: string;
  question: string;
  marks: number;
}

export interface SessionResponse {
  session_id?: string;
  question: string;
  options: { A: string; B: string; C: string; D: string };
  correct?: string;
  topic?: string;
  subject?: string;
  media_url?: string;
  video_broll?: string;
  mnemonic_lyrics?: string[];
  question_type?: QuestionType;
  illustrative_notes?: string;
  source_excerpt?: string;
  audio_url?: string;
  passage?: string;
  lesson_id?: string;
  lesson?: Lesson | null;
  h5p_content?: Record<string, unknown> | null;
  interactive?: Record<string, unknown> | null;
  diagram_svg?: string | null;
  worked_example?: string | null;
  question_data?: Record<string, unknown> | null;
  sub_parts?: SubPart[];
  stimulus?: string;
  object_lesson?: string;
  prediction_question?: string;
  prediction_options?: string[];
  prediction_correct_index?: number;
  prediction_reveal?: string;
  kbat_level?: string;
  answered_count?: number;
  mastery_score?: number | null;
  accommodations?: Record<string, boolean> | null;
  pace_profile?: { session_length?: number; break_cadence?: number; feedback_style?: string; time_limits?: number | null } | null;
}




export interface EssayDetail {
  band?: string;
  strengths?: string[];
  improvements?: string[];
  model_answer?: string;
  model_structure?: string;
  component_marks?: Record<string, number>;
  component_max?: Record<string, number>;
}

export interface AnswerResponse {
  correct: boolean;
  is_correct?: boolean;
  correct_answer: string;
  queued?: boolean;       // true when answer was saved offline; server hasn't graded it yet
  feedback: string;
  /** MCQ, wrong answer: why the correct option is right (step by step for calculations). */
  explanation?: string | null;
  misconception?: string;
  // Essay-only: the fuller marked report — strengths, improvements, band, the full
  // model answer and a "how it should look" outline. Absent for MCQ/short-answer.
  essay_detail?: EssayDetail | null;
  next_question?: SessionResponse;
  topic_complete?: boolean;
  next_topic?: string;
  partial_credit?: number;
  marks_awarded?: number;
  max_marks?: number;
  streak?: number;
  wrong_count?: number;
  score?: number;
  points_awarded?: number;
  trigger_penalty_game?: boolean;
  mastery_score?: number;
}

export interface MockBundle {
  question: string;
  optionA: string;
  optionB: string;
  optionC: string;
  optionD: string;
  topic: string;
  subject: string;
  feedbackCorrect: string;
  feedbackWrong: string;
  misconception: string;
}

export class ApiResponseError extends Error {
  status: number;

  constructor(status: number, message?: string) {
    super(message ?? `HTTP ${status}`);
    this.name = "ApiResponseError";
    this.status = status;
  }
}

interface StartSessionApiResponse {
  session_id?: string;
  question?: string;
  options?: { A?: string; B?: string; C?: string; D?: string } | string[];
  correct?: string;
  topic?: string;
  subject?: string;
  media_url?: string;
  video_broll?: string;
  mnemonic_lyrics?: string[];
  question_type?: QuestionType;
  object_lesson?: string;
  question_data?: {
    question?: string;
    options?: string[];
    correct_answer?: string;
    answer?: string;
    explanation?: string;
    question_type?: QuestionType;
    illustrative_notes?: string;
    source_excerpt?: string;
    audio_url?: string;
    passage?: string;
    sub_parts?: SubPart[];
    stimulus?: string;
    object_lesson?: string;
    prediction_question?: string;
    prediction_options?: string[];
    prediction_correct_index?: number;
    prediction_reveal?: string;
    kbat_level?: string;
  };
  audio_url?: string;
  passage?: string;
  lesson_id?: string;
  lesson?: Lesson | null;
  h5p_content?: Record<string, unknown> | null;
  interactive?: Record<string, unknown> | null;
  draft?: {
    question?: string;
    options?: string[];
    correct_answer?: string;
    topic?: string;
    subject?: string;
    question_type?: QuestionType;
  };
}



// ─────────────────────────────────────────────────────────────────────────────
// Google Classroom API helpers
// ─────────────────────────────────────────────────────────────────────────────

async function authHeader(): Promise<Record<string, string>> {
  const { data } = await supabase.auth.getSession();
  const token = data.session?.access_token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export interface GoogleCourse {
  id: string;
  name: string;
  section: string;
  enrollment_code: string;
}

export interface ImportRosterResult {
  enrolled: { email: string; full_name: string; user_id: string }[];
  unmatched: { email: string; full_name: string; reason: string }[];
}

export interface PushGradesResult {
  succeeded: number;
  failed: number;
  coursework_id?: string;
  reason?: string;
}

export async function getGoogleAuthUrl(): Promise<string> {
  const headers = await authHeader();
  const res = await fetch(`${BASE_URL}/google/auth_url`, {
    method: "POST",
    headers,
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  const d = (await res.json()) as { url: string };
  return d.url;
}

export async function getGoogleStatus(): Promise<{ connected: boolean; updated_at: string | null }> {
  const headers = await authHeader();
  const res = await fetch(`${BASE_URL}/google/status`, { headers, cache: "no-store" });
  if (!res.ok) return { connected: false, updated_at: null };
  return res.json() as Promise<{ connected: boolean; updated_at: string | null }>;
}

export async function listGoogleCourses(): Promise<GoogleCourse[]> {
  const headers = await authHeader();
  const res = await fetch(`${BASE_URL}/google/courses`, { headers, cache: "no-store" });
  if (!res.ok) throw new ApiResponseError(res.status);
  const d = (await res.json()) as { courses: GoogleCourse[] };
  return d.courses;
}

export async function importGoogleRoster(
  googleCourseId: string,
  classroomId: string,
): Promise<ImportRosterResult> {
  const headers = await authHeader();
  const res = await fetch(`${BASE_URL}/google/import_roster`, {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify({ google_course_id: googleCourseId, classroom_id: classroomId }),
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<ImportRosterResult>;
}

export async function linkGoogleCourse(
  classroomId: string,
  googleCourseId: string,
  googleCourseName: string,
): Promise<void> {
  const headers = await authHeader();
  await fetch(`${BASE_URL}/google/link_course`, {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify({
      classroom_id: classroomId,
      google_course_id: googleCourseId,
      google_course_name: googleCourseName,
    }),
    cache: "no-store",
  });
}

export async function pushGradesToGoogle(classroomId: string): Promise<PushGradesResult> {
  const headers = await authHeader();
  const res = await fetch(`${BASE_URL}/google/push_grades`, {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify({ classroom_id: classroomId }),
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<PushGradesResult>;
}

export async function disconnectGoogle(): Promise<void> {
  const headers = await authHeader();
  await fetch(`${BASE_URL}/google/disconnect`, { method: "DELETE", headers, cache: "no-store" });
}

async function postJSON<T>(path: string, body: unknown, bustCache: boolean = false, timeoutMs?: number): Promise<T> {
  const url = bustCache ? `${BASE_URL}${path}?t=${Date.now()}` : `${BASE_URL}${path}`;
  const controller = new AbortController();
  const timer = timeoutMs ? setTimeout(() => controller.abort(), timeoutMs) : undefined;
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      cache: "no-store",
      signal: controller.signal,
    });
    if (!res.ok) throw new ApiResponseError(res.status);
    return res.json() as Promise<T>;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

// Missing answers stay empty: filling in "A"/"B"/"C"/"D" showed students four
// letter-only buttons with nothing to choose between.
function normalizeOptions(options?: StartSessionApiResponse["options"] | string[]) {
  const text = (v: unknown) => (typeof v === "string" ? v.trim() : v == null ? "" : String(v));
  if (Array.isArray(options)) {
    return { A: text(options[0]), B: text(options[1]), C: text(options[2]), D: text(options[3]) };
  }
  return { A: text(options?.A), B: text(options?.B), C: text(options?.C), D: text(options?.D) };
}

/** Four real answer texts — not empty and not a bare letter placeholder. */
function hasRealOptions(o: { A: string; B: string; C: string; D: string }) {
  return [o.A, o.B, o.C, o.D].every((t) => t && !/^\(?[A-Da-d][).:]?$/.test(t));
}

function normalizeSessionResponse(
  data: StartSessionApiResponse,
  topic: string,
  subject: string,
): SessionResponse {
  const question = data.question_data?.question ?? data.question ?? data.draft?.question;

  if (!question) {
    throw new Error("Invalid start_session payload");
  }

  const lyricsRaw = data.mnemonic_lyrics as unknown;
  const mnemonic_lyrics: string[] | undefined = Array.isArray(lyricsRaw)
    ? (lyricsRaw.filter((l) => typeof l === "string") as string[])
    : typeof lyricsRaw === "string" && lyricsRaw.trim().length > 0
      ? lyricsRaw.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
      : undefined;

  const options = normalizeOptions(data.options ?? data.question_data?.options ?? data.draft?.options);
  const questionType =
    data.question_type ?? data.question_data?.question_type ?? data.draft?.question_type ?? "mcq";
  if ((questionType === "mcq" || questionType === "listening") && !hasRealOptions(options)) {
    throw new Error("Question arrived without its answer options");
  }

  return {
    session_id: data.session_id,
    question,
    options,
    correct:
      data.correct ??
      data.question_data?.correct_answer ??
      data.question_data?.answer ??
      data.draft?.correct_answer,
    topic: data.topic ?? data.draft?.topic ?? topic,
    subject: data.subject ?? data.draft?.subject ?? subject,
    media_url: data.media_url,
    video_broll: data.video_broll,
    mnemonic_lyrics,
    question_type: questionType,
    illustrative_notes: data.question_data?.illustrative_notes,
    source_excerpt: data.question_data?.source_excerpt,
    audio_url: data.audio_url ?? data.question_data?.audio_url,
    passage: data.passage ?? data.question_data?.passage,
    lesson_id: data.lesson_id,
    lesson: (data as { lesson?: Lesson | null }).lesson ?? null,
    h5p_content: (data as { h5p_content?: Record<string, unknown> | null }).h5p_content ?? null,
    interactive: (data as { interactive?: Record<string, unknown> | null }).interactive ?? null,
    diagram_svg: (data as { diagram_svg?: string | null }).diagram_svg ?? null,
    worked_example: (data as { worked_example?: string | null }).worked_example ?? null,
    question_data: (data.question_data ?? null) as Record<string, unknown> | null,
    sub_parts: data.question_data?.sub_parts,
    stimulus: data.question_data?.stimulus,
    object_lesson: data.question_data?.object_lesson ?? data.object_lesson,
    prediction_question: data.question_data?.prediction_question,
    prediction_options: data.question_data?.prediction_options as string[] | undefined,
    prediction_correct_index: data.question_data?.prediction_correct_index as number | undefined,
    prediction_reveal: data.question_data?.prediction_reveal,
    kbat_level: (data as { kbat_level?: string }).kbat_level ?? data.question_data?.kbat_level,
    answered_count: (data as { answered_count?: number }).answered_count ?? 0,
    mastery_score: (data as { mastery_score?: number | null }).mastery_score ?? null,
  };
}

/** Fetch the correct answer for an active session's current MCQ so the client
 *  can build an on-demand "gamify this" challenge. Returns null on any failure /
 *  non-MCQ. (The correct answer is normally stripped from the session payload.) */
export async function fetchSessionChallenge(sessionId: string): Promise<string | null> {
  const offlineDraft = offlineDrafts.get(sessionId);
  if (offlineDraft) return (offlineDraft.correct_answer as string) ?? null;
  try {
    const res = await fetch(`${BASE_URL}/session_challenge/${sessionId}`);
    if (!res.ok) return null;
    const d = (await res.json()) as { correct_answer?: string | null };
    return d.correct_answer ?? null;
  } catch {
    return null;
  }
}

export async function startSession(
  studentId: string,
  topic: string,
  curriculum: string,
  activeLanguage: string,
  subject: string,
  mock?: MockBundle,
  isAdaptive: boolean = false,
  questionType: QuestionType = "mcq",
  formLevel: number = 4,
): Promise<SessionResponse> {

  const safeStudentId =
    studentId && studentId !== "undefined"
      ? studentId
      : "00000000-0000-0000-0000-000000000001";
  const payload = {
    student_id: safeStudentId,
    topic: topic || "Kinematics",
    curriculum: curriculum || "KSSM",
    language: activeLanguage || "English",
    subject: subject || "Physics",
    is_adaptive: !!isAdaptive,
    question_type: questionType,
    form_level: formLevel,
  };

  if (!payload.topic || !payload.subject) {
    throw new Error("startSession: missing required fields");
  }

  // ── Offline path ────────────────────────────────────────────────────────────
  if (isOffline()) return offlineSession(topic, subject, activeLanguage);

  // ── Online path ─────────────────────────────────────────────────────────────
  try {
    const data = await postJSON<StartSessionApiResponse>("/start_session", payload, true, 90_000);
    console.log("[Skor API] /start_session response:", data);
    const session = normalizeSessionResponse(data, topic, subject);

    // Populate anchor cache for future offline use (fire-and-forget)
    if (session.question && session.question_data && typeof indexedDB !== "undefined") {
      void putAnchorItem({
        key: anchorKey(topic, subject, activeLanguage),
        topic,
        subject,
        language: activeLanguage,
        question_data: {
          ...(session.question_data ?? {}),
          question: session.question,
          options: Object.values(session.options ?? {}),
          correct_answer: session.correct,
          question_type: session.question_type ?? "mcq",
          kbat_level: session.kbat_level ?? "Memahami",
        },
        mnemonic_lyrics: Array.isArray(session.mnemonic_lyrics)
          ? session.mnemonic_lyrics.join("\n")
          : undefined,
        cached_at: Date.now(),
      });
    }

    return session;
  } catch (err) {
    console.warn("[Skor API] startSession failed:", err);
    // No connection even though the browser claims to be online (weak signal):
    // practise from the downloaded bank instead of showing an error.
    if (isNetworkError(err)) return offlineSession(topic, subject, activeLanguage);
    throw err;
  }
}

// ── Offline practice ──────────────────────────────────────────────────────────

function isOffline(): boolean {
  return typeof navigator !== "undefined" && !navigator.onLine;
}

/** fetch() rejects with TypeError when there is no connection at all. */
function isNetworkError(err: unknown): boolean {
  return err instanceof TypeError || (err instanceof Error && /Failed to fetch|NetworkError|Load failed/i.test(err.message));
}

const OFFLINE_SESSION_PREFIX = "offline:";
// Offline session id → the full question (with answer key), for local marking.
const offlineDrafts = new Map<string, Record<string, unknown>>();

async function offlineSession(topic: string, subject: string, activeLanguage: string): Promise<SessionResponse> {
  const { pickOfflineQuestion } = await import("@/lib/offlinePacks");
  const picked = await pickOfflineQuestion(subject, topic, activeLanguage).catch(() => null);
  let draft: Record<string, unknown> | null = picked?.draft ?? null;
  let lyrics: string | null | undefined = picked?.mnemonic_lyrics;
  if (!draft) {
    // Older fallback: the last question this device saw online for the topic.
    const cached = await getAnchorItem(topic, activeLanguage, subject).catch(() => undefined);
    if (cached) {
      draft = cached.question_data;
      lyrics = cached.mnemonic_lyrics;
    }
  }
  const opts = draft?.options as string[] | undefined;
  if (!draft || !opts || opts.length < 4) {
    throw new Error(
      "Tiada internet dan tiada soalan luar talian untuk subjek ini. Muat turun bank soalan di halaman Aplikasi Luar Talian. / " +
      "No internet and no offline questions for this subject. Download the question bank on the Offline app page.",
    );
  }
  const sessionId = `${OFFLINE_SESSION_PREFIX}${crypto.randomUUID?.() ?? Date.now().toString(36)}`;
  offlineDrafts.set(sessionId, draft);
  return {
    session_id: sessionId,
    question: draft.question as string,
    options: { A: opts[0], B: opts[1], C: opts[2], D: opts[3] },
    correct: draft.correct_answer as string,
    topic: (picked?.topic ?? topic),
    subject: (picked?.subject ?? subject),
    question_type: "mcq",
    question_data: draft,
    stimulus: draft.stimulus as string | undefined,
    passage: draft.passage as string | undefined,
    object_lesson: draft.object_lesson as string | undefined,
    illustrative_notes: draft.illustrative_notes as string | undefined,
    worked_example: picked?.worked_example ?? undefined,
    kbat_level: (draft.kbat_level as string) ?? "Memahami",
    answered_count: 0,
    mastery_score: null,
    mnemonic_lyrics: lyrics ? lyrics.split("\n").filter(Boolean) : undefined,
  } as SessionResponse;
}

export async function submitAnswer(
  studentId: string,
  topic: string,
  curriculum: string,
  studentAnswer: string,
  draft: Record<string, unknown> = {},
  mock?: MockBundle,
  language: string = "English",
  subject: string = "",
  sessionId?: string,
  questionType: string = "mcq",
): Promise<AnswerResponse> {
  const safeStudentId =
    studentId && studentId !== "undefined"
      ? studentId
      : "00000000-0000-0000-0000-000000000001";
  const payload: Record<string, unknown> = {
    student_id: safeStudentId,
    topic: topic || "Kinematics",
    subject: subject || "",
    curriculum: curriculum ?? "",
    student_answer: studentAnswer ?? "",
    draft: draft ?? {},
    language: language || "English",
  };
  // An offline session (question served from the downloaded bank) has no server
  // session: send the full question so the server can mark it.
  const offlineDraft = sessionId?.startsWith(OFFLINE_SESSION_PREFIX) ? offlineDrafts.get(sessionId) : undefined;
  if (offlineDraft) payload.draft = offlineDraft;
  else if (sessionId) payload.session_id = sessionId;

  const isEssay = questionType === "essay";
  if (isOffline() || offlineDraft) {
    // Offline sessions are always marked on the device; if the connection is back
    // the queue flushes straight away.
    if (offlineDraft || !isEssay) {
      return queueOfflineAnswer(payload, questionType, language, offlineDraft);
    }
    throw new Error("Essays require an internet connection to mark. Please reconnect and try again.");
  }

  // Essays are marked by a live LLM generation (band rubric, written feedback AND a
  // worked "how it should look" model) which can legitimately take minutes — allow
  // 9 min before aborting so a slow provider chain never truncates the report. MCQ/
  // short answers stay at 60s. nginx proxy_read_timeout is 600s, so 9 min is safe.
  const timeoutMs = isEssay ? 540_000 : 60_000;
  try {
    return await postJSON<AnswerResponse>("/submit_answer", payload, false, timeoutMs);
  } catch (err) {
    console.warn("[Skor API] submitAnswer failed:", err);
    // Connection dropped mid-practice: keep the answer instead of losing it.
    if (isNetworkError(err) && !isEssay) return queueOfflineAnswer(payload, questionType, language);
    // NEVER fabricate a grade for an essay — a mock "answer is C" verdict would
    // silently mark a real composition wrong. Surface the failure so the student
    // can retry and the real marking + feedback is preserved.
    if (!mock || err instanceof ApiResponseError || isEssay) throw err;
    const correct = studentAnswer === "C";
    return {
      correct,
      correct_answer: "C",
      feedback: correct ? mock.feedbackCorrect : mock.feedbackWrong,
      misconception: mock.misconception,
    };
  }
}

async function queueOfflineAnswer(
  payload: Record<string, unknown>,
  questionType: string,
  language: string,
  draft?: Record<string, unknown>,
): Promise<AnswerResponse> {
  const { enqueueAnswer, flushQueue } = await import("@/lib/syncQueue");
  await enqueueAnswer({
    student_id: payload.student_id as string,
    topic: payload.topic as string,
    subject: payload.subject as string,
    curriculum: payload.curriculum as string,
    language: payload.language as string,
    student_answer: payload.student_answer as string,
    draft: payload.draft as Record<string, unknown>,
    question_type: questionType,
    ...(payload.session_id ? { session_id: payload.session_id as string } : {}),
  });
  if (!isOffline()) void flushQueue().catch(() => undefined);

  const isBM = /melayu|^ms$/i.test(language);
  const { markOffline } = await import("@/lib/offlinePacks");
  const verdict = draft ? markOffline(draft, payload.student_answer as string, isBM) : null;
  if (verdict) {
    return { ...verdict, is_correct: verdict.correct, queued: true };
  }
  return {
    correct: false,
    correct_answer: "",
    feedback: isBM
      ? "📶 Tiada sambungan internet. Jawapan disimpan dan akan dihantar bila sambungan pulih."
      : "📶 No internet. Your answer is saved and will be sent when you're back online.",
    queued: true,
  };
}

// ===== Study Coach =====

export interface DiagnosticStatus {
  student_id: string;
  questions_answered: number;
  threshold: number;
  diagnostic_complete: boolean;
  report_available: boolean;
}

export interface CoachFocusArea {
  topic: string;
  subject: string;
  why: string;
  tip: string;
}

export interface CoachNarrative {
  greeting: string;
  strengths: string[];
  focus_areas: CoachFocusArea[];
  next_step: string;
}

export type StudentCoachResponse =
  | {
      ready: true;
      student_id: string;
      questions_answered: number;
      narrative: CoachNarrative;
      focus_areas?: unknown;
    }
  | {
      ready: false;
      questions_answered: number;
      threshold: number;
      message: string;
    };

export async function fetchDiagnosticStatus(studentId: string): Promise<DiagnosticStatus | null> {
  const safe = studentId && studentId !== "undefined" ? studentId : "00000000-0000-0000-0000-000000000001";
  try {
    const res = await fetch(`${BASE_URL}/diagnostic_status/${encodeURIComponent(safe)}?t=${Date.now()}`, {
      method: "GET",
      cache: "no-store",
    });
    if (!res.ok) return null;
    return (await res.json()) as DiagnosticStatus;
  } catch (err) {
    console.warn("[Skor API] fetchDiagnosticStatus failed:", err);
    return null;
  }
}

export async function requestStudentCoach(studentId: string): Promise<StudentCoachResponse> {
  const safe = studentId && studentId !== "undefined" ? studentId : "00000000-0000-0000-0000-000000000001";
  const res = await fetch(`${BASE_URL}/student_coach/${encodeURIComponent(safe)}?t=${Date.now()}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    cache: "no-store",
    body: JSON.stringify({}),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return (await res.json()) as StudentCoachResponse;
}

// ===== Diagnostic Test =====

export interface DiagnosticProgress {
  student_id: string;
  form_level: number;
  questions_answered: number;
  total: number;
  diagnostic_complete: boolean;
  completed_topics?: Array<{ subject: string; topic: string }>;
  next_topic?: { subject: string; topic: string } | null;
}

export interface DiagnosticStartProgress {
  questions_answered: number;
  total: number;
  topic_index?: number;
  completed_subjects?: string[];
}

export type StartDiagnosticResponse =
  | ({
      diagnostic_complete: false;
      diagnostic_progress: DiagnosticStartProgress;
    } & SessionResponse)
  | {
      diagnostic_complete: true;
      questions_answered: number;
      total: number;
      message?: string;
    };

export async function fetchDiagnosticProgress(
  studentId: string,
  formLevel: number = 4,
): Promise<DiagnosticProgress | null> {
  const safe = studentId && studentId !== "undefined" ? studentId : "00000000-0000-0000-0000-000000000001";
  try {
    const res = await fetch(
      `${BASE_URL}/diagnostic_progress/${encodeURIComponent(safe)}?form_level=${formLevel}&t=${Date.now()}`,
      { method: "GET", cache: "no-store" },
    );
    if (!res.ok) return null;
    return (await res.json()) as DiagnosticProgress;
  } catch (err) {
    console.warn("[Skor API] fetchDiagnosticProgress failed:", err);
    return null;
  }
}

export async function startDiagnosticSession(
  studentId: string,
  language: string,
  formLevel: number = 4,
): Promise<StartDiagnosticResponse> {
  const safe = studentId && studentId !== "undefined" ? studentId : "00000000-0000-0000-0000-000000000001";
  const payload = { student_id: safe, language: language || "English", form_level: formLevel };
  const raw = await postJSON<Record<string, unknown>>("/start_diagnostic_session", payload, true);
  console.log("[Skor API] /start_diagnostic_session response:", raw);
  if (raw && raw.diagnostic_complete === true) {
    return {
      diagnostic_complete: true,
      questions_answered: Number(raw.questions_answered ?? 0),
      total: Number(raw.total ?? 10),
      message: typeof raw.message === "string" ? raw.message : undefined,
    };
  }
  const session = normalizeSessionResponse(
    raw as StartSessionApiResponse,
    (raw.topic as string) ?? "",
    (raw.subject as string) ?? "",
  );
  const progressRaw = (raw.diagnostic_progress ?? {}) as Record<string, unknown>;
  return {
    diagnostic_complete: false,
    diagnostic_progress: {
      questions_answered: Number(progressRaw.questions_answered ?? 0),
      total: Number(progressRaw.total ?? 10),
      topic_index: typeof progressRaw.topic_index === "number" ? progressRaw.topic_index : undefined,
      completed_subjects: Array.isArray(progressRaw.completed_subjects)
        ? (progressRaw.completed_subjects as string[])
        : undefined,
    },
    ...session,
  };
}

export async function fetchStudentCoach(studentId: string): Promise<StudentCoachResponse | null> {
  const safe = studentId && studentId !== "undefined" ? studentId : "00000000-0000-0000-0000-000000000001";
  try {
    const res = await fetch(`${BASE_URL}/student_coach/${encodeURIComponent(safe)}?t=${Date.now()}`, {
      method: "GET",
      cache: "no-store",
    });
    if (!res.ok) return null;
    return (await res.json()) as StudentCoachResponse;
  } catch (err) {
    console.warn("[Skor API] fetchStudentCoach failed:", err);
    return null;
  }
}

export interface ChatMessage {
  id?: string;
  role: "student" | "tutor";
  content: string;
  created_at?: string;
  audio_url?: string;
}

export interface ChatReply {
  reply: string;
  audio_url?: string;
  tts_lang?: string;
  message?: ChatMessage;
}

export interface TutorQuestionContext {
  session_id?: string;
  question?: string;
  options?: { A?: string; B?: string; C?: string; D?: string };
  correct_answer?: string;
  topic?: string;
  subject?: string;
  passage?: string;
  // Set after the student has submitted — lets the tutor reference their answer + feedback
  student_answer?: string;
  is_correct?: boolean;
  feedback?: string;
}

export async function sendChatMessage(
  studentId: string,
  lessonId: string | null | undefined,
  message: string,
  context?: TutorQuestionContext,
  history?: ChatMessage[],
  uiLanguage?: string,
): Promise<ChatReply> {
  const safeStudentId =
    studentId && studentId !== "undefined"
      ? studentId
      : "00000000-0000-0000-0000-000000000001";
  const offlineReply = async () => {
    const { offlineTutorReply } = await import("@/lib/offlineLlm");
    return { reply: await offlineTutorReply(message, context, uiLanguage) };
  };
  if (isOffline()) return offlineReply();
  let res: Response;
  try {
    res = await fetch(`${BASE_URL}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        student_id: safeStudentId,
        lesson_id: lessonId || null,
        message,
        ...(context ?? {}),
        language: uiLanguage || "English",
        history: (history ?? []).map((m) => ({ role: m.role, content: m.content })),
      }),
      cache: "no-store",
    });
  } catch (err) {
    // No connection (or Wi-Fi without internet): answer on the device.
    if (isNetworkError(err)) return offlineReply();
    throw err;
  }
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = (await res.json()) as { reply?: string; audio_url?: string; tts_lang?: string; message?: ChatMessage; content?: string };
  return { reply: data.reply ?? data.content ?? data.message?.content ?? "", audio_url: data.audio_url, tts_lang: data.tts_lang, message: data.message };
}

export async function fetchChatHistory(
  lessonId: string,
  studentId: string,
): Promise<ChatMessage[]> {
  const safeStudentId =
    studentId && studentId !== "undefined"
      ? studentId
      : "00000000-0000-0000-0000-000000000001";
  const res = await fetch(
    `${BASE_URL}/chat/history/${encodeURIComponent(lessonId)}/${encodeURIComponent(safeStudentId)}`,
    { method: "GET", cache: "no-store" },
  );
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = (await res.json()) as { messages?: ChatMessage[] } | ChatMessage[];
  const list = Array.isArray(data) ? data : (data.messages ?? []);
  return list.filter((m) => m && typeof m.content === "string" && (m.role === "student" || m.role === "tutor"));
}

export async function fetchChatHistoryBySession(
  sessionId: string,
  studentId: string,
): Promise<ChatMessage[]> {
  const safeStudentId =
    studentId && studentId !== "undefined"
      ? studentId
      : "00000000-0000-0000-0000-000000000001";
  const res = await fetch(
    `${BASE_URL}/chat/history/session/${encodeURIComponent(sessionId)}/${encodeURIComponent(safeStudentId)}`,
    { method: "GET", cache: "no-store" },
  );
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = (await res.json()) as { messages?: ChatMessage[] } | ChatMessage[];
  const list = Array.isArray(data) ? data : (data.messages ?? []);
  return list.filter((m) => m && typeof m.content === "string" && (m.role === "student" || m.role === "tutor"));
}

export async function generateLesson(
  topic: string,
  subject: string,
  language: string,
  formLevel: number = 4,
): Promise<Lesson> {
  const payload: Record<string, unknown> = {
    topic,
    subject,
    language,
    form_level: formLevel,
  };
  return postJSON<Lesson>("/generate_lesson", payload, true);
}

/**
 * Fetch an already-generated lesson by id — no regeneration.
 * GET /lesson/{id} spreads notes_json at the top level, so the response
 * already carries notes_markdown / key_terms / worked_example / mindmap,
 * exactly what LessonNotesModal reads. Used by the teacher AI Controller to
 * preview a "Slides ready" artifact card without hitting /generate_lesson.
 */
export async function fetchLessonById(lessonId: string): Promise<Lesson> {
  const res = await fetch(`${BASE_URL}/lesson/${encodeURIComponent(lessonId)}`, {
    method: "GET",
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return (await res.json()) as Lesson;
}

// ===== Penalty Game =====

export interface PenaltyGameResultResponse {
  points_awarded?: number;
  total_score?: number;
  game_wins?: number;
  /** New mastery score after an assessment-integrated win credited recovery (0–1). */
  mastery_score?: number | null;
  /** Mastery delta applied by the win (0 when none). */
  mastery_delta?: number;
}

export async function recordPenaltyGameResult(params: {
  studentId: string;
  sessionId?: string;
  gameType: "catch_stars" | "dino_runner" | "flappy_bird" | "sentence_builder" | "connector_catch";
  result: "win" | "loss";
  durationMs?: number;
  /** Set for assessment-integrated games so a win credits partial mastery recovery. */
  topic?: string;
  subject?: string;
}): Promise<PenaltyGameResultResponse | null> {
  try {
    const res = await fetch(`${BASE_URL}/penalty_game_result`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        student_id: params.studentId,
        quiz_session_id: params.sessionId,
        game_type: params.gameType,
        result: params.result,
        duration_ms: params.durationMs,
        topic: params.topic,
        subject: params.subject,
      }),
    });
    if (!res.ok) return null;
    return (await res.json()) as PenaltyGameResultResponse;
  } catch (err) {
    console.warn("[Skor API] recordPenaltyGameResult failed:", err);
    return null;
  }
}

// ===== Writing mini-game =====

import type { WritingChallenge } from "@/components/games/writing";

/** Fetch a writing-native mini-game payload for a composition penalty game. */
export async function fetchWritingChallenge(params: {
  subject: string;
  topic: string;
  language?: string;
}): Promise<WritingChallenge | null> {
  try {
    const res = await fetch(`${BASE_URL}/writing_game_challenge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        subject: params.subject,
        topic: params.topic,
        language: params.language ?? "English",
      }),
    });
    if (!res.ok) return null;
    return (await res.json()) as WritingChallenge;
  } catch (err) {
    console.warn("[Skor API] fetchWritingChallenge failed:", err);
    return null;
  }
}

// ===== Leaderboard =====

export interface LeaderboardEntry {
  rank: number;
  /** Only present for the signed-in student's own row, or for rows a teacher/admin may identify. */
  student_id: string;
  student_name?: string | null;
  /** Pseudonym the server assigns (students never receive other students' names or ids). */
  display_name?: string;
  is_me?: boolean;
  total_score: number;
  quiz_sessions: number;
  game_wins: number;
}

export interface LeaderboardResponse {
  subject: string | null;
  leaderboard: LeaderboardEntry[];
}

export async function fetchLeaderboard(
  subject?: string,
  limit: number = 10,
): Promise<LeaderboardResponse> {
  const params = new URLSearchParams();
  if (subject) params.set("subject", subject);
  params.set("limit", String(limit));
  params.set("t", String(Date.now()));
  try {
    const res = await fetch(`${BASE_URL}/leaderboard?${params.toString()}`, {
      method: "GET",
      headers: await authHeader(),
      cache: "no-store",
    });
    if (!res.ok) return { subject: subject ?? null, leaderboard: [] };
    const raw = (await res.json()) as Partial<LeaderboardResponse>;
    return {
      subject: raw.subject ?? subject ?? null,
      leaderboard: Array.isArray(raw.leaderboard)
        ? raw.leaderboard.map((e, i) => ({
            rank: typeof e?.rank === "number" ? e.rank : i + 1,
            student_id: String(e?.student_id ?? ""),
            student_name: e?.student_name ?? null,
            display_name: typeof e?.display_name === "string" ? e.display_name : undefined,
            is_me: e?.is_me === true,
            total_score: Number(e?.total_score ?? 0),
            quiz_sessions: Number(e?.quiz_sessions ?? 0),
            game_wins: Number(e?.game_wins ?? 0),
          }))
        : [],
    };
  } catch (err) {
    console.warn("[Skor API] fetchLeaderboard failed:", err);
    return { subject: subject ?? null, leaderboard: [] };
  }
}

export async function joinClassroom(
  _studentId: string,
  inviteCode: string,
): Promise<{ success: boolean; classroomName?: string; message: string }> {
  const code = inviteCode.trim();
  if (!code) return { success: false, message: "Enter an invite code." };

  const { data, error } = await supabase.rpc("join_classroom_by_code", { _code: code });
  if (error) {
    const msg = String(error.message ?? "");
    if (/invalid_code/.test(msg))
      return { success: false, message: "Invalid invite code. Check with your teacher." };
    if (/not_authenticated/.test(msg))
      return { success: false, message: "Please sign in first." };
    return { success: false, message: msg || "Couldn't join the class." };
  }
  const row = Array.isArray(data) ? data[0] : data;
  const name = (row?.classroom_name as string) ?? "the class";
  if (row?.already_member) {
    return { success: true, classroomName: name, message: `You're already in ${name}.` };
  }
  return { success: true, classroomName: name, message: `Joined ${name}!` };
}

// ============= Assignments =============
export interface Assignment {
  id: string;
  classroom_id: string;
  teacher_id: string;
  title: string;
  instructions: string | null;
  subject: string | null;
  topic: string | null;
  form_level: number | null;
  question_type: string | null;
  due_at: string | null;
  created_at: string;
}

export async function fetchAssignmentsForStudent(studentId: string): Promise<Assignment[]> {
  const { data: members, error: mErr } = await supabase
    .from("classroom_members")
    .select("classroom_id")
    .eq("student_id", studentId);
  if (mErr || !members?.length) return [];
  const ids = members.map((m) => m.classroom_id);
  const { data, error } = await supabase
    .from("assignments")
    .select("*")
    .in("classroom_id", ids)
    .order("created_at", { ascending: false });
  if (error) {
    console.warn("[Skor] fetchAssignmentsForStudent failed:", error.message);
    return [];
  }
  return (data ?? []) as Assignment[];
}

/** True when the student belongs to at least one classroom (drives the empty-state copy). */
export async function isStudentInAnyClass(studentId: string): Promise<boolean> {
  const { count, error } = await supabase
    .from("classroom_members")
    .select("classroom_id", { count: "exact", head: true })
    .eq("student_id", studentId);
  return !error && (count ?? 0) > 0;
}

export async function fetchAssignmentsForTeacher(teacherId: string): Promise<Assignment[]> {
  const { data, error } = await supabase
    .from("assignments")
    .select("*")
    .eq("teacher_id", teacherId)
    .order("created_at", { ascending: false });
  if (error) {
    console.warn("[Skor] fetchAssignmentsForTeacher failed:", error.message);
    return [];
  }
  return (data ?? []) as Assignment[];
}

export async function createAssignment(input: {
  classroom_id: string;
  teacher_id: string;
  title: string;
  instructions?: string;
  subject?: string;
  topic?: string;
  form_level?: number;
  question_type?: string;
  due_at?: string | null;
}): Promise<{ success: boolean; message: string }> {
  const { error } = await supabase.from("assignments").insert(input);
  if (error) return { success: false, message: error.message };
  return { success: true, message: "Assignment created." };
}

export async function deleteAssignment(id: string): Promise<{ success: boolean; message: string }> {
  const { error } = await supabase.from("assignments").delete().eq("id", id);
  if (error) return { success: false, message: error.message };
  return { success: true, message: "Deleted." };
}

// ============= AI-personalised tasks (assigned_tasks table via backend API) =============

export interface AiTask {
  id: string;
  student_id: string;
  student_name?: string;
  subject: string;
  topic: string;
  task_type: "quiz" | "lesson" | "practice";
  instructions: string;
  teacher_note?: string;
  error_context?: string[];
  priority_score?: number;
  status: "pending" | "in_progress" | "completed";
  assigned_at: string;
  due_at?: string | null;
  lesson_id?: string | null;
  quiz_id?: string | null;
  /** quiz tasks: first-attempt score (MCQ only) */
  score?: number | null;
  max_score?: number | null;
}

export interface GenerateTaskResult {
  student_id: string;
  topic: string;
  subject: string;
  task_type: string;
  instructions: string;
  teacher_tip: string;
  error_context: string[];
  priority_score: number;
  /** Already a percentage (0–100). */
  current_mastery: number;
  /** "cached": built from cached questions + object lessons and adapted by the AI;
   *  "ai_text": no cached questions for the topic, so a text-only task. */
  source?: "cached" | "ai_text";
  quiz_id?: string | null;
  ai_adapted?: boolean;
  supports_applied?: string[];
  mistakes_targeted?: string[];
  questions?: SupportTaskQuestion[];
}

/** A cached question as adapted for one student (teacher preview, includes the answer). */
export interface SupportTaskQuestion {
  question: string;
  original_question?: string | null; // set when the wording was simplified
  options: string[];
  correct_answer: string;
  object_lesson: string;
  support_hint: string;
  kbat_level?: string | null;
  has_worked_example?: boolean;
}

/**
 * Teacher view of the AI-personalised tasks (assigned_tasks table, enriched with student name).
 * Throws on network/HTTP failure so callers can distinguish "backend down" from "no tasks yet"
 * — do not swallow to `[]`, or an outage looks identical to an empty list.
 */
export async function fetchTeacherAiTasks(status?: string): Promise<AiTask[]> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  const res = await fetch(`${BASE_URL}/teacher/tasks${qs}`, { cache: "no-store", headers: await authHeader() });
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = (await res.json()) as { tasks?: AiTask[] };
  return data.tasks ?? [];
}

export async function fetchStudentAiTasks(studentId: string): Promise<AiTask[]> {
  const safe = studentId && studentId !== "undefined" ? studentId : "00000000-0000-0000-0000-000000000001";
  try {
    const res = await fetch(`${BASE_URL}/student/tasks/${encodeURIComponent(safe)}`, {
      cache: "no-store",
    });
    if (!res.ok) return [];
    const data = await res.json() as { tasks?: AiTask[] };
    return data.tasks ?? [];
  } catch {
    return [];
  }
}

export async function startAiTask(taskId: string): Promise<void> {
  await fetch(`${BASE_URL}/student/tasks/${encodeURIComponent(taskId)}/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
}

export async function completeAiTask(taskId: string, sessionId?: string): Promise<void> {
  const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  await fetch(`${BASE_URL}/student/tasks/${encodeURIComponent(taskId)}/complete${qs}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
}

export async function generateAiTask(
  studentId: string,
  topic: string,
  subject: string,
): Promise<GenerateTaskResult> {
  const res = await fetch(`${BASE_URL}/teacher/generate_task`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify({ student_id: studentId, topic, subject }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiResponseError(res.status, (body as { detail?: string }).detail);
  }
  return res.json() as Promise<GenerateTaskResult>;
}

export async function assignAiTask(req: {
  student_id: string;
  subject: string;
  topic: string;
  task_type: string;
  instructions: string;
  teacher_note?: string;
  error_context?: string[];
  priority_score?: number;
  quiz_id?: string | null;
}): Promise<{ task_id: string | null }> {
  const res = await fetch(`${BASE_URL}/teacher/assign_task`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(req),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<{ task_id: string | null }>;
}

// ── Accommodations: teacher supplies condition → AI derives support + pace profile ──
export type ConditionKey =
  | "adhd" | "dyslexia" | "autism" | "dyscalculia" | "anxiety" | "low_working_memory" | "other";

export interface PaceProfileResult {
  session_length: number;
  break_cadence: number;
  difficulty_ramp: "gentle" | "normal" | "fast";
  time_limits: "off" | "extended" | "normal";
  feedback_style: "instant" | "paused_explanation";
}

export interface DeriveAccommodationsResult {
  student_id: string;
  accommodations: Record<string, boolean>;
  pace_profile: PaceProfileResult;
  rationale: string;
  derived_by: "rules" | "ai";
}

/** Teacher-only: derive & save a student's accommodation + pace profile from their condition(s). */
export async function deriveAccommodations(req: {
  student_id: string;
  conditions: ConditionKey[];
  severity: "mild" | "moderate" | "significant";
  notes?: string;
}): Promise<DeriveAccommodationsResult> {
  const { data } = await supabase.auth.getSession();
  const token = data.session?.access_token;
  if (!token) throw new Error("Not signed in");
  const res = await fetch(`${BASE_URL}/derive_accommodations`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(req),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<DeriveAccommodationsResult>;
}

export interface MasteryEntry {
  topic: string;
  mastery_score: number;
  status: "available" | "started" | "complete";
}
export interface MasteryMapResult {
  student_id: string;
  overall_progress: number;
  mastery_map: Record<string, MasteryEntry[]>;
}
export async function fetchMasteryMap(studentId: string): Promise<MasteryMapResult> {
  const res = await fetch(`${BASE_URL}/mastery_map/${studentId}`, { headers: await authHeader() });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<MasteryMapResult>;
}

export interface StudentInsight {
  topic: string;
  subject: string;
  error_category: string;
  root_cause: string;
  count: number;
}
export async function fetchStudentInsights(studentId: string): Promise<StudentInsight[]> {
  const res = await fetch(`${BASE_URL}/student_insights/${studentId}`, { headers: await authHeader() });
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = await res.json() as { insights: StudentInsight[] };
  return data.insights;
}

export interface StudentDashboard {
  student_id: string;
  overall_progress: number;
  answered?: number;        // total answers logged
  topics_started?: number;  // topics with a mastery record
  radar: { subject: string; mastery: number }[];
  insights: StudentInsight[];
}
/** The student themself, a teacher of one of their classes, or an admin. */
export async function fetchStudentDashboard(studentId: string): Promise<StudentDashboard> {
  const res = await fetch(`${BASE_URL}/student_dashboard/${studentId}`, { headers: await authHeader(), cache: "no-store" });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<StudentDashboard>;
}

// --- Teacher AI Controller (chat-driven dashboard) ---

export interface AssignProposalClass {
  id: string;
  name: string;
  subject?: string | null;
  student_count: number;
  suggested: boolean;
}

export interface TeacherChatArtifact {
  type: "lesson" | "quiz" | "assignment" | "assignment_proposal";
  lesson_id?: string;
  quiz_id?: string;
  topic?: string;
  subject?: string;
  title?: string;
  num_questions?: number;
  question_type?: string;
  task_type?: string;
  student_count?: number;
  students?: string[];
  /** set once the teacher has saved their own edited copy */
  edited?: boolean;
  /** assignment: the classes it went to */
  classes?: string[] | AssignProposalClass[];
  // assignment_proposal fields
  status?: "pending" | "confirmed" | "cancelled";
  task?: { subject?: string; topic?: string; task_type?: string; instructions?: string };
  target_label?: string;
  assigned_classes?: string[];
  /** quiz: the teacher's own uploaded files it was grounded in */
  grounded_in?: string[];
}

export interface TeacherChatReply {
  reply: string;
  artifacts: TeacherChatArtifact[];
  steps?: number;
  /** id of the saved assistant message (needed to confirm a proposal) */
  message_id?: string;
}

export interface TeacherChatMessage {
  id?: string;
  role: "teacher" | "assistant";
  content: string;
  artifacts?: TeacherChatArtifact[];
  created_at?: string;
}

const TEACHER_THREAD_DEFAULT = "00000000-0000-0000-0000-000000000001";

export async function sendTeacherChat(
  message: string,
  threadId: string = TEACHER_THREAD_DEFAULT,
): Promise<TeacherChatReply> {
  // The planner loop may generate lessons/quizzes — allow a generous timeout.
  // 300s matches the Cloud Run request timeout; lesson generation with provider
  // fallbacks can take 2-3 minutes without the 402-cooldown fix (llm_client.py).
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 300_000);
  try {
    const res = await fetch(`${BASE_URL}/teacher/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(await authHeader()) },
      body: JSON.stringify({ message, thread_id: threadId }),
      cache: "no-store",
      signal: controller.signal,
    });
    if (!res.ok) throw new ApiResponseError(res.status);
    const data = (await res.json()) as Partial<TeacherChatReply>;
    return { reply: data.reply ?? "", artifacts: data.artifacts ?? [], steps: data.steps, message_id: data.message_id };
  } finally {
    clearTimeout(timer);
  }
}

export async function fetchTeacherChatHistory(
  threadId: string = TEACHER_THREAD_DEFAULT,
): Promise<TeacherChatMessage[]> {
  const res = await fetch(
    `${BASE_URL}/teacher/chat/history?thread_id=${encodeURIComponent(threadId)}`,
    { method: "GET", cache: "no-store", headers: await authHeader() },
  );
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = (await res.json()) as { messages?: TeacherChatMessage[] };
  return data.messages ?? [];
}

/** Confirm (for the chosen classes) or cancel an assignment the AI controller proposed. */
export async function confirmTeacherAssign(
  messageId: string,
  artifactIndex: number,
  classroomIds: string[],
  cancel = false,
): Promise<{ reply: string; artifacts: TeacherChatArtifact[]; proposal: TeacherChatArtifact }> {
  const res = await fetch(`${BASE_URL}/teacher/chat/assign_confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify({ message_id: messageId, artifact_index: artifactIndex, classroom_ids: classroomIds, cancel }),
    cache: "no-store",
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error((body as { detail?: string }).detail || `Request failed (${res.status})`);
  }
  return res.json();
}

export interface QuizQuestion {
  question_type?: string;
  kbat_level?: string;
  question: string;
  options?: string[];
  correct_answer?: string;
  distractor_rationale?: Record<string, string>;
  source_excerpt?: string;
  model_answer?: string;
  marking_criteria?: string;
  marks?: number;
  model_essay?: string;
  // Cached questions adapted for one student (AI Task practice sets):
  stimulus?: string | null;
  passage?: string | null;
  object_lesson?: string;
  support_hint?: string;
  worked_example?: string;
}

export interface QuizRecord {
  id: string;
  topic?: string;
  subject?: string;
  difficulty_level?: string;
  question_type?: string;
  language?: string;
  num_questions?: number;
  questions_jsonb?: QuizQuestion[];
  created_at?: string;
}

export async function fetchQuizById(quizId: string): Promise<QuizRecord | null> {
  try {
    const res = await fetch(`${BASE_URL}/quiz/${encodeURIComponent(quizId)}`, {
      method: "GET",
      cache: "no-store",
      headers: await authHeader(),
    });
    if (!res.ok) return null;
    return (await res.json()) as QuizRecord;
  } catch {
    return null;
  }
}

// ── Command Centre: edit + send to classes ─────────────────────────────────

async function teacherJson<T>(path: string, method: string, body: unknown): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(body),
    cache: "no-store",
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const detail = (err as { detail?: unknown }).detail;
    throw new Error(typeof detail === "string" ? detail : `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

/** Save edited slides. Shared AI decks are copied for this teacher; returns the id to use from now on. */
export function saveLessonEdits(lessonId: string, title: string, slides: LessonSlide[]) {
  return teacherJson<{ lesson_id: string; copied: boolean }>(
    `/teacher/lesson/${encodeURIComponent(lessonId)}`, "PUT", { title, slides },
  );
}

/** Save edited questions. Shared AI quizzes are copied for this teacher; returns the id to use from now on. */
export function saveQuizEdits(quizId: string, topic: string, questions: QuizQuestion[]) {
  return teacherJson<{ quiz_id: string; copied: boolean }>(
    `/teacher/quiz/${encodeURIComponent(quizId)}`, "PUT", { topic, questions },
  );
}

export function distributeContent(body: {
  kind: "lesson" | "quiz";
  content_id: string;
  classroom_ids: string[];
  subject?: string;
  instructions?: string;
  due_at?: string | null;
}) {
  return teacherJson<{ assigned: number; skipped: number; classes: string[]; message: string }>(
    "/teacher/distribute", "POST", body,
  );
}

export interface AssignedQuiz {
  id: string;
  topic?: string;
  language?: string;
  question_type: string;
  questions: QuizQuestion[];
}

export interface AssignedQuizResult {
  score: number;
  total: number;
  results: {
    correct: boolean | null;
    your_answer: string;
    correct_answer?: string;
    model_answer?: string;
    explanation?: string | null;
  }[];
  /** score stored on the task; first_attempt=false means a retake (stored score unchanged) */
  recorded?: { score: number; max_score: number | null; first_attempt: boolean } | null;
}

/** A teacher-sent quiz for the signed-in student (answers stripped server-side). */
export async function fetchAssignedQuiz(quizId: string): Promise<AssignedQuiz> {
  const res = await fetch(`${BASE_URL}/student/quiz/${encodeURIComponent(quizId)}`, {
    cache: "no-store",
    headers: await authHeader(),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || `Request failed (${res.status})`);
  }
  return res.json();
}

export function submitAssignedQuiz(quizId: string, answers: string[], taskId?: string) {
  return teacherJson<AssignedQuizResult>(
    `/student/quiz/${encodeURIComponent(quizId)}/submit`, "POST", { answers, task_id: taskId },
  );
}

// ── Question History Audit ─────────────────────────────────────────────────

export interface HistoryRecord {
  id: string;
  topic: string;
  subject: string;
  kbat_level: string;
  is_correct: boolean;
  created_at: string;
  question_text: string;
  question_type: string;
  options_json: Record<string, string> | null;
  correct_answer: string | null;
  student_answer: string | null;
  feedback_text: string | null;
  error_category: string | null;
  root_cause: string | null;
  time_spent_seconds: number | null;
  session_id: string | null;
  // teacher view only
  student_id?: string;
}

export interface HistoryResponse {
  total: number;
  offset: number;
  limit: number;
  records: HistoryRecord[];
}

export async function fetchQuestionHistory(
  studentId: string,
  opts?: { subject?: string; topic?: string; limit?: number; offset?: number },
): Promise<HistoryResponse> {
  const safe = studentId && studentId !== "undefined"
    ? studentId
    : "00000000-0000-0000-0000-000000000001";
  const p = new URLSearchParams({ limit: String(opts?.limit ?? 40), offset: String(opts?.offset ?? 0) });
  if (opts?.subject) p.set("subject", opts.subject);
  if (opts?.topic) p.set("topic", opts.topic);
  const res = await fetch(`${BASE_URL}/question_history/${encodeURIComponent(safe)}?${p}`, {
    method: "GET",
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<HistoryResponse>;
}

export async function fetchClassQuestionHistory(
  opts?: { subject?: string; topic?: string; limit?: number; offset?: number },
): Promise<HistoryResponse> {
  const p = new URLSearchParams({ limit: String(opts?.limit ?? 60), offset: String(opts?.offset ?? 0) });
  if (opts?.subject) p.set("subject", opts.subject);
  if (opts?.topic) p.set("topic", opts.topic);
  const res = await fetch(`${BASE_URL}/class_question_history?${p}`, {
    method: "GET",
    cache: "no-store",
    headers: await authHeader(),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<HistoryResponse>;
}

// ── Classroom Live Quiz (multiplayer) ────────────────────────────────────────

export interface LiveSession {
  id: string;
  classroom_id: string;
  teacher_id: string;
  question: string;
  options: { A: string; B: string; C: string; D: string } | null;
  question_type: string;
  subject?: string;
  topic?: string;
  object_lesson?: string;
  status: "active" | "complete";
  started_at: string;
  ended_at?: string;
  /** "question" (MCQ round) or "game" (timed arcade round). */
  kind?: "question" | "game";
  game?: string | null;
  duration_s?: number | null;
  arena_id?: string | null;
}

export interface LiveNowRound extends LiveSession {
  classroom_name: string | null;
  /** false = a student's class challenge. */
  by_teacher: boolean;
  seconds_left: number | null;
  /** Answers so far (question) or players with a score (game). */
  participants: number;
  i_took_part: boolean;
}

export interface LiveNow {
  classes: { classroom_id: string; classroom_name: string; teacher_name: string | null }[];
  rounds: LiveNowRound[];
}

/** Student home "Live now": rounds running in my classes, with counts only. */
export async function getLiveNow(): Promise<LiveNow> {
  const res = await fetch(`${BASE_URL}/classroom_live/now`, { cache: "no-store", headers: await authHeader() });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

export interface LiveAnswer {
  student_id: string;
  student_name?: string;
  answer: string;
  is_correct: boolean;
  points?: number;
  answered_at: string;
}

export interface LiveGameScore {
  student_id: string;
  student_name?: string;
  score: number;
  updated_at?: string;
}

export interface ArenaScoreboard {
  question_rounds: number;
  game_rounds: number;
  questions: { student_id: string; name: string; points: number; correct: number; answered: number }[];
  games: { student_id: string; name: string; points: number; rounds: number }[];
}

export async function startLiveSession(payload: {
  classroom_id: string;
  teacher_id: string;
  /** Preferred: the server reads question, stimulus + answer key from this session. */
  source_session_id?: string;
  question?: string;
  options?: { A: string; B: string; C: string; D: string } | null;
  correct_answer?: string;
  question_type?: string;
  subject?: string;
  topic?: string;
  object_lesson?: string | null;
  arena_id?: string;
  duration_s?: number;
  /** A prepared match: broadcast question #question_index of this quiz (key stays server-side). */
  quiz_id?: string;
  question_index?: number;
}): Promise<LiveSession> {
  const res = await fetch(`${BASE_URL}/classroom_live/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<LiveSession>;
}

/** Generate the question set for a whole Live Arena match (teacher only). */
export async function prepareLiveMatch(payload: {
  classroom_id: string;
  subject: string;
  topic: string;
  form_level: number;
  language: string;
  count: number;
}): Promise<{ quiz_id: string; count: number; subject: string; topic: string }> {
  const res = await fetch(`${BASE_URL}/classroom_live/prepare_match`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error((body as { detail?: string }).detail || `Request failed (${res.status})`);
  }
  return res.json();
}

export async function submitLiveAnswer(payload: {
  live_session_id: string;
  student_id: string;
  student_name?: string;
  answer: string;
}): Promise<{ is_correct: boolean; points?: number; already_answered?: boolean }> {
  const res = await fetch(`${BASE_URL}/classroom_live/answer`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<{ is_correct: boolean; points?: number; already_answered?: boolean }>;
}

export async function startLiveGame(payload: {
  classroom_id: string;
  teacher_id: string;
  arena_id?: string;
  game?: string;
  duration_s?: number;
}): Promise<LiveSession> {
  const res = await fetch(`${BASE_URL}/classroom_live/start_game`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<LiveSession>;
}

export async function submitLiveGameScore(payload: {
  live_session_id: string;
  student_id: string;
  student_name?: string;
  score: number;
}): Promise<{ best: number }> {
  const res = await fetch(`${BASE_URL}/classroom_live/game_score`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<{ best: number }>;
}

export async function getLiveRound(live_session_id: string): Promise<{
  session: LiveSession;
  answers?: LiveAnswer[];
  scores?: LiveGameScore[];
}> {
  const res = await fetch(`${BASE_URL}/classroom_live/round/${encodeURIComponent(live_session_id)}`, {
    headers: await authHeader(),
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

export async function getLiveReveal(live_session_id: string): Promise<string | null> {
  const res = await fetch(`${BASE_URL}/classroom_live/reveal/${encodeURIComponent(live_session_id)}`, {
    headers: await authHeader(),
    cache: "no-store",
  });
  if (!res.ok) return null;
  const data = (await res.json()) as { correct_answer: string | null };
  return data.correct_answer ?? null;
}

export async function getArenaScoreboard(arena_id: string): Promise<ArenaScoreboard> {
  const res = await fetch(`${BASE_URL}/classroom_live/arena/${encodeURIComponent(arena_id)}/scoreboard`, {
    headers: await authHeader(),
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<ArenaScoreboard>;
}

// ── Quick Join (guest accounts for live classroom events) ───────────────────

/** Player limit on a game PIN (max_players null = no limit). */
export interface ArenaSeats {
  max_players: number | null;
  joined: number;
  full: boolean;
}

export async function quickJoinLookup(code: string): Promise<{ classroom_id: string; classroom_name: string; subject?: string | null } & ArenaSeats> {
  const res = await fetch(`${BASE_URL}/quick_join/${encodeURIComponent(code)}`, { cache: "no-store" });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

export async function quickJoin(code: string, name: string): Promise<{ email: string; password: string; classroom_id: string; classroom_name: string }> {
  const res = await fetch(`${BASE_URL}/quick_join`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, name }),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

/** Signed-in student joins by game PIN or class invite code. */
export async function quickJoinEnroll(code: string): Promise<{ classroom_id: string; classroom_name: string }> {
  const res = await fetch(`${BASE_URL}/quick_join/enroll`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify({ code }),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

/** Teacher's Live Arena: get (or extend) the class's short-lived 6-digit game PIN. */
export async function openArenaPin(classroom_id: string, teacher_id: string): Promise<{ pin: string; expires_at: string } & ArenaSeats> {
  const res = await fetch(`${BASE_URL}/classroom_live/pin`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify({ classroom_id, teacher_id }),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

/** Teacher sets how many students may join with the game PIN (null = no limit). */
export async function setArenaPlayerLimit(classroom_id: string, teacher_id: string, max_players: number | null): Promise<ArenaSeats> {
  const res = await fetch(`${BASE_URL}/classroom_live/pin/limit`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify({ classroom_id, teacher_id, max_players }),
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

export async function getCurrentLiveSession(classroom_id: string): Promise<LiveSession | null> {
  const res = await fetch(`${BASE_URL}/classroom_live/current/${encodeURIComponent(classroom_id)}`, {
    headers: await authHeader(),
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = await res.json() as LiveSession | null;
  return data ?? null;
}

export async function endLiveSession(live_session_id: string): Promise<{ leaderboard: LiveAnswer[]; correct_answer?: string | null }> {
  const res = await fetch(`${BASE_URL}/classroom_live/end/${encodeURIComponent(live_session_id)}`, {
    headers: await authHeader(),
    method: "POST",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<{ leaderboard: LiveAnswer[]; correct_answer?: string | null }>;
}

/** Ask the server to close a round whose timer has run out. The server checks the
 *  deadline itself, so calling early is harmless — it just reports the status. */
export async function expireLiveRound(live_session_id: string): Promise<{ status: string }> {
  const res = await fetch(`${BASE_URL}/classroom_live/expire/${encodeURIComponent(live_session_id)}`, {
    headers: await authHeader(),
    method: "POST",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json() as Promise<{ status: string }>;
}

export async function getLiveLeaderboard(live_session_id: string): Promise<LiveAnswer[]> {
  const res = await fetch(`${BASE_URL}/classroom_live/leaderboard/${encodeURIComponent(live_session_id)}`, {
    headers: await authHeader(),
    cache: "no-store",
  });
  if (!res.ok) throw new ApiResponseError(res.status);
  const data = await res.json() as { leaderboard: LiveAnswer[] };
  return data.leaderboard ?? [];
}



// ── AI Controller personalization (backend agents/teacher_memory.py) ─────────

export interface TeacherAiFact {
  fact: string;
  source: "chat" | "explicit";
  created_at: string;
}

export interface TeacherAiProfile {
  subjects: string[];
  form_levels: number[];
  preferred_language: string | null;
  teaching_style: string | null;
  facts: TeacherAiFact[];
  last_learned_at: string | null;
}

export interface TeacherMaterial {
  id: string;
  filename: string;
  subject: string | null;
  topic_hint: string | null;
  chunk_count: number;
  char_count: number;
  created_at: string;
}

export interface AiReadinessComponent {
  key: string;
  label: string;
  points: number;
  max: number;
  detail: string;
}

export interface AiReadiness {
  score: number;
  level: string;
  components: AiReadinessComponent[];
  next_steps: string[];
  subjects: string[];
  fact_count: number;
  material_count: number;
}

export interface TeacherAiState {
  profile: TeacherAiProfile;
  materials: TeacherMaterial[];
  readiness: AiReadiness;
}

async function errorDetail(res: Response): Promise<string> {
  try {
    const d = (await res.json()) as { detail?: string };
    return d.detail || `Request failed (${res.status})`;
  } catch {
    return `Request failed (${res.status})`;
  }
}

export async function fetchTeacherAiState(): Promise<TeacherAiState> {
  const res = await fetch(`${BASE_URL}/teacher/ai_profile`, { headers: await authHeader(), cache: "no-store" });
  if (!res.ok) throw new Error(await errorDetail(res));
  return (await res.json()) as TeacherAiState;
}

export async function updateTeacherAiProfile(patch: Partial<{
  subjects: string[];
  form_levels: number[];
  preferred_language: string;
  teaching_style: string;
  add_fact: string;
  remove_fact_index: number;
}>): Promise<TeacherAiProfile> {
  const res = await fetch(`${BASE_URL}/teacher/ai_profile`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...(await authHeader()) },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(await errorDetail(res));
  return ((await res.json()) as { profile: TeacherAiProfile }).profile;
}

export async function uploadTeacherMaterials(
  files: File[],
  subject?: string,
): Promise<{ saved: TeacherMaterial[]; failed: { filename: string; error: string }[] }> {
  const form = new FormData();
  files.forEach((f) => form.append("files", f));
  if (subject) form.append("subject", subject);
  const res = await fetch(`${BASE_URL}/teacher/materials`, {
    method: "POST",
    headers: await authHeader(),
    body: form,
  });
  if (!res.ok) throw new Error(await errorDetail(res));
  return await res.json();
}

export async function deleteTeacherMaterial(id: string): Promise<void> {
  const res = await fetch(`${BASE_URL}/teacher/materials/${id}`, {
    method: "DELETE",
    headers: await authHeader(),
  });
  if (!res.ok) throw new Error(await errorDetail(res));
}

// ===== SPM Exam proctoring + stuck-student scaffolds =====

export interface ProctorEventPayload {
  event: string;
  ts: string;
  detail?: Record<string, unknown>;
}

/** Best-effort: integrity events must never block the exam, so failures are swallowed
 *  (callers re-queue). `keepalive` lets the last batch survive a tab close. */
export async function postProctorEvents(
  attemptId: string,
  subject: string,
  events: ProctorEventPayload[],
): Promise<boolean> {
  if (!events.length) return true;
  try {
    const res = await fetch(`${BASE_URL}/proctor/events`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(await authHeader()) },
      body: JSON.stringify({ attempt_id: attemptId, subject, events }),
      keepalive: true,
    });
    return res.ok;
  } catch {
    return false;
  }
}

export interface ProctorAttempt {
  attempt_id: string;
  subject: string | null;
  last_at: string;
  strikes: number;
  odd_typing: number;
  flagged: boolean;
  duration_s: number | null;
  events: { event: string; at: string; detail: Record<string, unknown> | null }[];
}

export async function fetchProctorReport(studentId: string): Promise<ProctorAttempt[]> {
  const res = await fetch(`${BASE_URL}/teacher/proctor/${studentId}`, { headers: await authHeader() });
  if (!res.ok) throw new Error(`proctor report ${res.status}`);
  return ((await res.json()).attempts ?? []) as ProctorAttempt[];
}

export interface ScaffoldStep {
  title: string;
  body?: string;
  items?: string[];
}
export interface Scaffold {
  family: "math" | "language" | "science" | "humanities";
  lang: "en" | "ms" | "zh";
  title: string;
  steps: ScaffoldStep[];
  similar_example?: string | null;
  connectors?: string[];
}

export async function fetchScaffold(p: {
  subject: string;
  topic: string;
  language?: string;
  question: string;
  stimulus?: string;
  questionType?: string;
  marks?: number;
}): Promise<Scaffold | null> {
  try {
    const res = await fetch(`${BASE_URL}/scaffold`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(await authHeader()) },
      body: JSON.stringify({
        subject: p.subject, topic: p.topic, language: p.language, question: p.question,
        stimulus: p.stimulus, question_type: p.questionType ?? "mcq", marks: p.marks,
      }),
    });
    return res.ok ? ((await res.json()) as Scaffold) : null;
  } catch {
    return null;
  }
}

// ── Classroom scoreboard (teacher-only; reward score = lifetime coin ledger total) ──
export interface StudentScore { student_id: string; score: number; balance: number }

export async function fetchClassroomScoreboard(classroomId: string): Promise<StudentScore[]> {
  const res = await fetch(`${BASE_URL}/classroom/${encodeURIComponent(classroomId)}/scoreboard`, {
    headers: await authHeader(),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`Couldn't load scores (${res.status})`);
  const data = await res.json();
  return Array.isArray(data?.students) ? data.students : [];
}

export async function awardClassroomScore(
  classroomId: string,
  studentId: string,
  amount: number,
  note?: string,
): Promise<StudentScore> {
  const res = await fetch(
    `${BASE_URL}/classroom/${encodeURIComponent(classroomId)}/students/${encodeURIComponent(studentId)}/award`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(await authHeader()) },
      body: JSON.stringify({ amount, note: note?.trim() || null }),
    },
  );
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : `Couldn't save the score (${res.status})`);
  return data as StudentScore;
}

// ── Teacher review queue ────────────────────────────────────────────────────
export interface ReviewItem {
  anchor_id: string;
  q_hash: string;
  subject: string;
  topic: string;
  form_level: number | null;
  language: string | null;
  item: {
    question: string;
    stimulus?: string | null;
    options?: string[] | null;
    correct_answer?: string | null;
    why_correct?: string | null;
    question_type?: string | null;
    kbat_level?: string | null;
  };
}
export interface ReviewStats {
  mine: { approve: number; fix: number; reject: number; total: number; approved_pct: number | null };
  all: { total: number; approved_pct: number | null };
  mine_this_month: number;
  reviewers: number;
  badge: "reviewer" | "champion_candidate" | "champion" | null;
}

export async function fetchReviewQueue(subject?: string, limit = 10): Promise<{ remaining: number; items: ReviewItem[] }> {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (subject) qs.set("subject", subject);
  const res = await fetch(`${BASE_URL}/teacher/review_queue?${qs}`, { headers: await authHeader(), cache: "no-store" });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

export async function submitReview(body: {
  anchor_id: string;
  q_hash: string;
  action: "approve" | "fix" | "reject";
  reason?: string;
  edits?: Record<string, unknown>;
}): Promise<void> {
  const res = await fetch(`${BASE_URL}/teacher/review_question`, {
    method: "POST",
    headers: { ...(await authHeader()), "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = "";
    try { detail = (await res.json()).detail ?? ""; } catch { /* no body */ }
    throw new Error(detail || `Review failed (${res.status})`);
  }
}

export async function fetchReviewStats(): Promise<ReviewStats> {
  const res = await fetch(`${BASE_URL}/teacher/review_stats`, { headers: await authHeader(), cache: "no-store" });
  if (!res.ok) throw new ApiResponseError(res.status);
  return res.json();
}

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Clock, Maximize2, ShieldAlert, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { STRIKE_LIMIT, useProctor } from "@/hooks/useProctor";

/** Seconds allowed for one question. MCQ ~1.5 min (paper 1 pace); written answers scale
 *  with marks; a composition gets 30 min, a content essay 15. */
export function examSecondsFor(qType: string, marks: number | null, isLanguage: boolean): number {
  if (qType === "mcq" || qType === "listening") return 90;
  if (qType === "essay") return isLanguage ? 1800 : 900;
  return Math.min(900, Math.max(120, (marks ?? 2) * 90));
}

const fmt = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

interface Props {
  /** Changes for every new question (the session id). */
  sessionKey?: string;
  qType: string;
  marks: number | null;
  subject: string;
  isLanguage: boolean;
  lang: "ms" | "en";
  /** The current question has been answered, so the clock stops. */
  answered: boolean;
  /** The question is still loading, so the clock has not started. */
  loading: boolean;
  /** Submit whatever the student has (blank counts as no answer). */
  onTimeUp: () => void;
  /** Leave proctored mode (back to practice). */
  onExit: () => void;
  children: ReactNode;
}

/** Wraps the SPM Exam paper with a start gate, per-question timer, and integrity guards
 *  (paste/copy/drop blocked and logged, tab/window/fullscreen exits logged, 3 strikes
 *  locks the exam). Everything is reported to /proctor/events for the teacher. */
export function ProctoredExam({
  sessionKey, qType, marks, subject, isLanguage, lang, answered, loading, onTimeUp, onExit, children,
}: Props) {
  const ms = lang === "ms";
  const [phase, setPhase] = useState<"gate" | "running" | "locked">("gate");
  const [left, setLeft] = useState<number | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const timeUpRef = useRef(onTimeUp);
  timeUpRef.current = onTimeUp;
  const firedFor = useRef("");
  const metrics = useRef({ keys: 0, chars: 0, blocked: 0, t0: Date.now() });

  const proctor = useProctor({
    active: phase === "running",
    subject,
    onLock: () => {
      timeUpRef.current();
      setPhase("locked");
    },
  });
  const proctorRef = useRef(proctor);
  proctorRef.current = proctor;

  // ── per-question timer; the deadline survives a refresh so reloading can't buy time ──
  useEffect(() => {
    metrics.current = { keys: 0, chars: 0, blocked: 0, t0: Date.now() };
    if (phase !== "running" || !sessionKey || loading || answered) { setLeft(null); return; }
    const k = `kp_exam_deadline_${sessionKey}`;
    let deadline = Number(sessionStorage.getItem(k) || 0);
    if (!deadline) {
      deadline = Date.now() + examSecondsFor(qType, marks, isLanguage) * 1000;
      try { sessionStorage.setItem(k, String(deadline)); } catch { /* private mode */ }
    }
    const tick = () => {
      const s = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      setLeft(s);
      if (s === 0 && firedFor.current !== sessionKey) {
        firedFor.current = sessionKey;
        proctorRef.current.log("timeout");
        timeUpRef.current();
      }
    };
    tick();
    const id = setInterval(tick, 500);
    return () => clearInterval(id);
  }, [phase, sessionKey, loading, answered, qType, marks, isLanguage]);

  // ── how the answer was entered, sent once per question ──
  useEffect(() => {
    if (phase !== "running" || !answered) return;
    const m = metrics.current;
    proctorRef.current.log("typing_summary", {
      keys: m.keys, chars: m.chars, blocked: m.blocked, secs: Math.round((Date.now() - m.t0) / 1000),
    });
  }, [answered, phase]);

  // ── input guards on everything inside the paper ──
  useEffect(() => {
    const el = wrapRef.current;
    if (phase !== "running" || !el) return;
    const block = (e: Event, event: string, detail?: Record<string, unknown>) => {
      e.preventDefault();
      metrics.current.blocked += 1;
      proctorRef.current.log(event, detail);
      toast.warning(ms ? "Tindakan ini disekat dan direkodkan." : "That action is blocked and recorded.");
    };
    const onPaste = (e: Event) => block(e, "paste_blocked", {
      len: ((e as ClipboardEvent).clipboardData?.getData("text") ?? "").length,
    });
    const onCopy = (e: Event) => block(e, "copy");
    const onCut = (e: Event) => block(e, "cut");
    const onCtx = (e: Event) => block(e, "context_menu");
    const onDrop = (e: Event) => block(e, "paste_blocked", { via: "drop" });
    const onBeforeInput = (e: Event) => {
      const ie = e as InputEvent;
      if (["insertFromPaste", "insertFromDrop", "insertFromYank", "insertFromPasteAsQuotation"].includes(ie.inputType)) {
        block(e, "paste_blocked", { via: ie.inputType });
      } else if (ie.inputType === "insertText" && ie.data) {
        metrics.current.chars += ie.data.length;
        if (ie.data.length > 60) proctorRef.current.log("bulk_insert", { len: ie.data.length });
      }
    };
    const onKey = (e: Event) => {
      const t = (e.target as HTMLElement | null)?.tagName;
      if (t === "TEXTAREA" || t === "INPUT") metrics.current.keys += 1;
    };
    const ev: [string, (e: Event) => void][] = [
      ["paste", onPaste], ["copy", onCopy], ["cut", onCut], ["contextmenu", onCtx], ["drop", onDrop],
      ["beforeinput", onBeforeInput], ["keydown", onKey],
    ];
    ev.forEach(([n, f]) => el.addEventListener(n, f, true));
    return () => ev.forEach(([n, f]) => el.removeEventListener(n, f, true));
  }, [phase, ms]);

  // warn on each strike
  const lastStrikes = useRef(0);
  useEffect(() => {
    if (proctor.strikes > lastStrikes.current && proctor.strikes < STRIKE_LIMIT) {
      toast.error(
        ms
          ? `Amaran ${proctor.strikes}/${STRIKE_LIMIT}: meninggalkan peperiksaan direkodkan.`
          : `Warning ${proctor.strikes}/${STRIKE_LIMIT}: leaving the exam is recorded. At ${STRIKE_LIMIT} it locks.`,
      );
    }
    lastStrikes.current = proctor.strikes;
  }, [proctor.strikes, ms]);

  // leaving proctored mode (toggle / unmount) closes the attempt
  useEffect(() => () => { void proctorRef.current.end(); }, []);

  const exit = useCallback(async () => { await proctor.end(); onExit(); }, [proctor, onExit]);

  if (phase === "gate") {
    return (
      <div className="rounded-2xl border border-border bg-card p-6 shadow-md space-y-4">
        <div className="flex items-center gap-2 text-lg font-bold">
          <ShieldCheck className="h-5 w-5 text-primary" />
          {ms ? "Mod Peperiksaan SPM Berawas" : "Proctored SPM Exam"}
        </div>
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-muted-foreground">
          <li>{ms ? "Setiap soalan ada had masa. Jawapan dihantar automatik apabila masa tamat."
                  : "Every question is timed. Your answer is submitted automatically when time runs out."}</li>
          <li>{ms ? "Skrin penuh diperlukan. Menukar tab atau tetingkap direkodkan."
                  : "Full screen is required. Switching tabs or windows is recorded."}</li>
          <li>{ms ? "Tampal, salin dan seret teks disekat — taip jawapan anda sendiri."
                  : "Paste, copy and drag-and-drop are blocked. Type your own answer."}</li>
          <li>{ms ? `Selepas ${STRIKE_LIMIT} amaran, peperiksaan dikunci dan guru anda dimaklumkan.`
                  : `After ${STRIKE_LIMIT} warnings the exam locks and your teacher is notified.`}</li>
          <li>{ms ? "Tiada petunjuk, tutor AI atau bantuan langkah semasa peperiksaan."
                  : "No hints, AI tutor or step-by-step help during the exam."}</li>
        </ul>
        <div className="flex gap-2">
          <Button className="flex-1" onClick={async () => { await proctor.start(); setPhase("running"); }}>
            {ms ? "Mula peperiksaan" : "Start exam"}
          </Button>
          <Button variant="outline" onClick={onExit}>{ms ? "Kembali" : "Back"}</Button>
        </div>
      </div>
    );
  }

  if (phase === "locked") {
    return (
      <div className="rounded-2xl border border-destructive/50 bg-card p-6 text-center shadow-md space-y-3">
        <ShieldAlert className="mx-auto h-8 w-8 text-destructive" />
        <p className="font-bold">{ms ? "Peperiksaan dikunci" : "Exam locked"}</p>
        <p className="text-sm text-muted-foreground">
          {ms ? "Terlalu banyak amaran. Laporan telah dihantar kepada guru anda."
              : "Too many warnings. A report has gone to your teacher."}
        </p>
        <Button onClick={() => void exit()}>{ms ? "Kembali ke latihan" : "Back to practice"}</Button>
      </div>
    );
  }

  const low = left !== null && left <= 15;
  return (
    <div ref={wrapRef} className="select-none [&_textarea]:select-text [&_input]:select-text space-y-2">
      <div className="flex items-center justify-between rounded-xl border border-border bg-card/80 px-3 py-2 text-xs font-semibold">
        <span className="flex items-center gap-1.5 text-primary"><ShieldCheck className="h-3.5 w-3.5" />{ms ? "Berawas" : "Proctored"}</span>
        <span className={cn("flex items-center gap-1 tabular-nums", low && "text-destructive animate-pulse")}>
          <Clock className="h-3.5 w-3.5" />{left === null ? "--:--" : fmt(left)}
        </span>
        <span className={cn(proctor.strikes > 0 && "text-destructive")}>⚠ {proctor.strikes}/{STRIKE_LIMIT}</span>
      </div>
      {proctor.fullscreenLost && (
        <button
          onClick={() => void proctor.returnToFullscreen()}
          className="flex w-full items-center justify-center gap-2 rounded-xl bg-destructive px-3 py-2 text-sm font-bold text-destructive-foreground"
        >
          <Maximize2 className="h-4 w-4" />{ms ? "Kembali ke skrin penuh" : "Return to full screen"}
        </button>
      )}
      {children}
      <button onClick={() => void exit()} className="mx-auto block text-[11px] text-muted-foreground underline">
        {ms ? "Tamatkan peperiksaan" : "End exam"}
      </button>
    </div>
  );
}

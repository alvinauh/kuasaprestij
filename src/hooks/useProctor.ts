import { useCallback, useEffect, useRef, useState } from "react";
import { postProctorEvents, type ProctorEventPayload } from "@/services/api";

export const STRIKE_LIMIT = 3;
const STRIKE_EVENTS = new Set([
  "tab_hidden", "window_blur", "fullscreen_exit", "copy", "cut", "paste", "context_menu",
  "paste_blocked", "bulk_insert",
]);

/** Browser-side integrity signals for SPM Exam mode. This deters and records; it cannot see
 *  a second device or a person beside the student, so the teacher report is evidence to
 *  discuss, not proof. Events are batched to /proctor/events. */
export function useProctor(opts: { active: boolean; subject: string; onLock: () => void }) {
  const { active, subject, onLock } = opts;
  const attemptId = useRef("");
  const queue = useRef<ProctorEventPayload[]>([]);
  const strikeCount = useRef(0);
  const locked = useRef(false);
  const lockCb = useRef(onLock);
  lockCb.current = onLock;
  const [strikes, setStrikes] = useState(0);
  const [isLocked, setIsLocked] = useState(false);
  const [fullscreenLost, setFullscreenLost] = useState(false);

  const flush = useCallback(async () => {
    if (!attemptId.current || queue.current.length === 0) return;
    const batch = queue.current.splice(0, 25);
    if (!(await postProctorEvents(attemptId.current, subject, batch))) queue.current.unshift(...batch);
  }, [subject]);

  const log = useCallback((event: string, detail?: Record<string, unknown>) => {
    if (!attemptId.current) return;
    queue.current.push({ event, ts: new Date().toISOString(), detail });
    if (STRIKE_EVENTS.has(event) && !locked.current) {
      strikeCount.current += 1;
      setStrikes(strikeCount.current);
      if (strikeCount.current >= STRIKE_LIMIT) {
        locked.current = true;
        queue.current.push({ event: "strike_limit", ts: new Date().toISOString() });
        setIsLocked(true);
        lockCb.current();
      }
    }
  }, []);

  const start = useCallback(async () => {
    attemptId.current = crypto.randomUUID();
    strikeCount.current = 0;
    locked.current = false;
    setStrikes(0);
    setIsLocked(false);
    log("start", { ua: navigator.userAgent.slice(0, 120), w: window.innerWidth, h: window.innerHeight });
    const el = document.documentElement;
    if (el.requestFullscreen) {
      try { await el.requestFullscreen(); } catch { log("fullscreen_unsupported", { reason: "denied" }); }
    } else {
      log("fullscreen_unsupported", { reason: "api" }); // iPhone Safari
    }
  }, [log]);

  const end = useCallback(async () => {
    if (!attemptId.current) return;
    log("end");
    await flush();
    attemptId.current = "";
    setFullscreenLost(false);
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => {});
  }, [log, flush]);

  useEffect(() => {
    if (!active) return;
    let blurTimer: ReturnType<typeof setTimeout> | undefined;
    let hadFullscreen = false;
    const onVisibility = () => { if (document.hidden) log("tab_hidden"); };
    const onBlur = () => {
      // A tab switch fires blur then visibilitychange; only count blur that stays "visible"
      // (another window on top, split screen), otherwise it would be a double strike.
      blurTimer = setTimeout(() => { if (!document.hidden) log("window_blur"); }, 400);
    };
    const onFocus = () => clearTimeout(blurTimer);
    const onFs = () => {
      if (document.fullscreenElement) { hadFullscreen = true; setFullscreenLost(false); }
      else if (hadFullscreen && attemptId.current) { log("fullscreen_exit"); setFullscreenLost(true); }
    };
    const onUnload = () => { void flush(); };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("blur", onBlur);
    window.addEventListener("focus", onFocus);
    document.addEventListener("fullscreenchange", onFs);
    window.addEventListener("pagehide", onUnload);
    const timer = setInterval(() => void flush(), 4000);
    return () => {
      clearTimeout(blurTimer);
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("fullscreenchange", onFs);
      window.removeEventListener("pagehide", onUnload);
      void flush();
    };
  }, [active, log, flush]);

  const returnToFullscreen = useCallback(async () => {
    try { await document.documentElement.requestFullscreen(); } catch { /* unsupported */ }
  }, []);

  return { start, end, log, flush, strikes, isLocked, fullscreenLost, returnToFullscreen };
}

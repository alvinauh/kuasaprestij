import { useState } from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { fetchProctorReport, type ProctorAttempt } from "@/services/api";

const LABEL: Record<string, string> = {
  tab_hidden: "left the tab", window_blur: "clicked outside the window", fullscreen_exit: "left full screen",
  paste_blocked: "tried to paste/drop text", bulk_insert: "text appeared all at once", copy: "copied", cut: "cut",
  context_menu: "right-clicked", timeout: "ran out of time", strike_limit: "exam locked (3 warnings)",
};

/** Teacher view of a student's SPM Exam integrity log. Signals are evidence to talk about,
 *  not proof: a flagged attempt can still be an honest student with a flaky browser. */
export function ProctorReport({ studentId }: { studentId: string }) {
  const [rows, setRows] = useState<ProctorAttempt[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(false);

  const load = async () => {
    setBusy(true); setErr(false);
    try { setRows(await fetchProctorReport(studentId)); } catch { setErr(true); } finally { setBusy(false); }
  };

  if (rows === null) {
    return (
      <button onClick={() => void load()} disabled={busy} className="text-xs font-semibold text-primary hover:underline">
        {busy ? "Loading…" : err ? "Couldn't load, retry exam integrity" : "Exam integrity (proctored SPM attempts)"}
      </button>
    );
  }
  if (rows.length === 0) return <p className="text-xs text-muted-foreground">No proctored exam attempts yet.</p>;

  return (
    <div className="space-y-2">
      <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Exam integrity</p>
      {rows.slice(0, 5).map((a) => {
        const counts: Record<string, number> = {};
        a.events.forEach((e) => { if (LABEL[e.event]) counts[e.event] = (counts[e.event] ?? 0) + 1; });
        return (
          <div key={a.attempt_id} className={`rounded-lg border p-2 text-xs ${a.flagged ? "border-destructive/40 bg-destructive/5" : "border-border"}`}>
            <div className="flex items-center gap-1.5 font-semibold">
              {a.flagged ? <ShieldAlert className="h-3.5 w-3.5 text-destructive" /> : <ShieldCheck className="h-3.5 w-3.5 text-emerald-500" />}
              {a.subject ?? "Exam"} · {new Date(a.last_at).toLocaleString()}
              {a.duration_s != null && <span className="font-normal text-muted-foreground">· {Math.round(a.duration_s / 60)} min</span>}
            </div>
            {Object.keys(counts).length === 0 && a.odd_typing === 0 ? (
              <p className="text-muted-foreground">No integrity events.</p>
            ) : (
              <ul className="mt-1 list-disc pl-4 text-muted-foreground">
                {Object.entries(counts).map(([k, n]) => <li key={k}>{n}× {LABEL[k]}</li>)}
                {a.odd_typing > 0 && <li>{a.odd_typing}× answer had far more characters than keystrokes (not typed by hand)</li>}
              </ul>
            )}
          </div>
        );
      })}
    </div>
  );
}

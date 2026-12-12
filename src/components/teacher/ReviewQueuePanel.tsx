import { useCallback, useEffect, useState } from "react";
import { Check, Loader2, Pencil, X } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  fetchReviewQueue,
  fetchReviewStats,
  submitReview,
  type ReviewItem,
  type ReviewStats,
} from "@/services/api";

const LETTERS = ["A", "B", "C", "D", "E"];
export const BADGE_LABEL = { reviewer: "Reviewer", champion_candidate: "Champion candidate", champion: "Champion" } as const;

function ReviewCard({ r, onDone }: { r: ReviewItem; onDone: (hash: string) => void }) {
  const q = r.item;
  const [editing, setEditing] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [question, setQuestion] = useState(q.question);
  const [options, setOptions] = useState<string[]>(q.options ?? []);
  const [correct, setCorrect] = useState(q.correct_answer ?? "");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const send = async (action: "approve" | "fix" | "reject") => {
    setBusy(true);
    setError(null);
    try {
      await submitReview({
        anchor_id: r.anchor_id,
        q_hash: r.q_hash,
        action,
        reason: action === "reject" ? reason : undefined,
        edits: action === "fix" ? { question, options, correct_answer: correct } : undefined,
      });
      onDone(r.q_hash);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save the review");
      setBusy(false);
    }
  };

  return (
    <li className="space-y-3 rounded-xl border border-border bg-card p-4">
      <p className="text-[11px] text-muted-foreground">
        <span className="font-semibold text-foreground/80">{r.subject}</span> · {r.topic}
        {r.form_level ? ` · Form ${r.form_level}` : ""}
        {q.kbat_level ? ` · ${q.kbat_level}` : ""}
      </p>
      {q.stimulus && <p className="whitespace-pre-line rounded-lg bg-background/50 p-3 text-sm">{q.stimulus}</p>}
      {editing ? (
        <textarea
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          rows={3}
          className="w-full rounded-lg border border-border bg-background p-2 text-sm"
        />
      ) : (
        <p className="text-sm font-medium">{q.question}</p>
      )}
      <ul className="space-y-1.5">
        {options.map((o, i) => (
          <li key={i} className="flex items-start gap-2 text-sm">
            {editing ? (
              <>
                <input
                  type="radio"
                  name={`c-${r.q_hash}`}
                  checked={o === correct}
                  onChange={() => setCorrect(o)}
                  aria-label={`Mark ${LETTERS[i]} as correct`}
                  className="mt-2"
                />
                <input
                  value={o}
                  onChange={(e) => {
                    const next = [...options];
                    next[i] = e.target.value;
                    if (o === correct) setCorrect(e.target.value);
                    setOptions(next);
                  }}
                  className="w-full rounded-md border border-border bg-background px-2 py-1"
                />
              </>
            ) : (
              <span
                className={cn(
                  "w-full rounded-md border px-2 py-1",
                  o === q.correct_answer ? "border-emerald-500/60 bg-emerald-500/10" : "border-border/60",
                )}
              >
                <b className="mr-1.5">{LETTERS[i]}</b>
                {o}
              </span>
            )}
          </li>
        ))}
      </ul>
      {!editing && q.why_correct && (
        <p className="whitespace-pre-line text-xs text-muted-foreground">
          <b>Why: </b>
          {q.why_correct}
        </p>
      )}
      {rejecting && (
        <input
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="Why reject? (wrong key, two answers, off-syllabus, unclear…)"
          className="w-full rounded-md border border-border bg-background px-2 py-1.5 text-sm"
        />
      )}
      {error && <p className="text-xs text-red-400">{error}</p>}
      <div className="flex flex-wrap gap-2">
        {editing ? (
          <>
            <button disabled={busy} onClick={() => send("fix")} className="rounded-full bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">
              Save fix
            </button>
            <button disabled={busy} onClick={() => setEditing(false)} className="rounded-full border border-border px-3 py-1.5 text-xs">
              Cancel
            </button>
          </>
        ) : rejecting ? (
          <>
            <button disabled={busy || !reason.trim()} onClick={() => send("reject")} className="rounded-full bg-red-600 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">
              Confirm reject
            </button>
            <button disabled={busy} onClick={() => setRejecting(false)} className="rounded-full border border-border px-3 py-1.5 text-xs">
              Cancel
            </button>
          </>
        ) : (
          <>
            <button disabled={busy} onClick={() => send("approve")} className="inline-flex items-center gap-1 rounded-full bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">
              <Check className="h-3.5 w-3.5" /> Approve
            </button>
            {options.length > 0 && (
              <button disabled={busy} onClick={() => setEditing(true)} className="inline-flex items-center gap-1 rounded-full border border-border px-3 py-1.5 text-xs">
                <Pencil className="h-3.5 w-3.5" /> Fix
              </button>
            )}
            <button disabled={busy} onClick={() => setRejecting(true)} className="inline-flex items-center gap-1 rounded-full border border-red-500/50 px-3 py-1.5 text-xs text-red-400">
              <X className="h-3.5 w-3.5" /> Reject
            </button>
          </>
        )}
      </div>
    </li>
  );
}

export function ReviewQueuePanel() {
  const [items, setItems] = useState<ReviewItem[] | null>(null);
  const [remaining, setRemaining] = useState(0);
  const [stats, setStats] = useState<ReviewStats | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setItems(null);
    setError(null);
    try {
      const [q, s] = await Promise.all([fetchReviewQueue(undefined, 10), fetchReviewStats()]);
      setItems(q.items);
      setRemaining(q.remaining);
      setStats(s);
    } catch {
      setError("Could not load the review queue.");
      setItems([]);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const done = (hash: string) => {
    setItems((cur) => (cur ?? []).filter((i) => i.q_hash !== hash));
    setRemaining((n) => Math.max(0, n - 1));
    fetchReviewStats().then(setStats).catch(() => undefined);
  };

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-lg font-semibold">Review AI questions</h2>
          <p className="text-xs text-muted-foreground">
            Check the key is right, only one answer works, it matches the syllabus and the distractors are plausible.
            {remaining > 0 && ` ${remaining} not yet reviewed.`}
          </p>
        </div>
        {stats && (
          <p className="rounded-full border border-border bg-card/60 px-3 py-1 text-xs">
            {stats.badge && (
              <b className="mr-1.5 rounded-full bg-amber-500/20 px-2 py-0.5 text-amber-300">
                {BADGE_LABEL[stats.badge]}
              </b>
            )}
            You: <b>{stats.mine.total}</b> reviewed ({stats.mine_this_month} this month)
            {stats.mine.approved_pct !== null && ` · ${stats.mine.approved_pct}% approved as-is`}
          </p>
        )}
      </div>
      {error && <p className="text-sm text-red-400">{error}</p>}
      {items === null ? (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading…
        </p>
      ) : items.length === 0 && !error ? (
        <div className="rounded-xl border border-border bg-card p-4 text-sm">
          Batch done.{" "}
          <button onClick={() => void load()} className="font-semibold text-primary underline">
            Load more
          </button>
        </div>
      ) : (
        <ul className="space-y-3">
          {items.map((r) => (
            <ReviewCard key={r.q_hash} r={r} onDone={done} />
          ))}
        </ul>
      )}
    </section>
  );
}

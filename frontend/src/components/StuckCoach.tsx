import { useEffect, useRef, useState } from "react";
import { Lightbulb, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { fetchScaffold, type Scaffold } from "@/services/api";

interface Props {
  /** New question → reset. */
  resetKey?: string;
  subject: string;
  topic: string;
  language?: string;
  question: string;
  stimulus?: string;
  questionType?: string;
  marks?: number;
  lang: "ms" | "en";
  /** Changes whenever the student does something (types, picks an option). Resets the idle clock. */
  activity: string;
  /** Answered, loading, in the exam or diagnostic: no help. */
  disabled: boolean;
}

const isMathSubject = (s: string) => /matemati|mathemati|add\s*math/i.test(s);

/** Practice-mode help for a student who is not making progress. Maths and Add Maths get a
 *  nudge after 25 s of no activity, every other subject after 45 s; the button is always
 *  there. Steps are revealed one at a time and come from cached syllabus notes, so they show
 *  how to start without giving the answer. */
export function StuckCoach(p: Props) {
  const ms = p.lang === "ms";
  const [nudge, setNudge] = useState(false);
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(1);
  const [loading, setLoading] = useState(false);
  const [data, setData] = useState<Scaffold | null>(null);
  const [failed, setFailed] = useState(false);
  const [showExample, setShowExample] = useState(false);
  const fetchedFor = useRef("");

  useEffect(() => {
    setNudge(false); setOpen(false); setShown(1); setData(null); setFailed(false); setShowExample(false);
    fetchedFor.current = "";
  }, [p.resetKey]);

  useEffect(() => {
    setNudge(false);
    if (p.disabled || !p.question) return;
    const id = setTimeout(() => setNudge(true), (isMathSubject(p.subject) ? 25 : 45) * 1000);
    return () => clearTimeout(id);
  }, [p.activity, p.resetKey, p.disabled, p.question, p.subject]);

  const reveal = async () => {
    setOpen(true);
    setNudge(false);
    if (fetchedFor.current === (p.resetKey ?? "")) return;
    fetchedFor.current = p.resetKey ?? "";
    setLoading(true);
    const s = await fetchScaffold({
      subject: p.subject, topic: p.topic, language: p.language, question: p.question,
      stimulus: p.stimulus, questionType: p.questionType, marks: p.marks,
    });
    setData(s);
    setFailed(!s);
    setLoading(false);
  };

  if (p.disabled) return null;

  const steps = data?.steps ?? [];
  return (
    <div className="space-y-2">
      {!open && (
        <button
          onClick={() => void reveal()}
          className={cn(
            "flex w-full items-center justify-center gap-2 rounded-2xl border px-4 py-2.5 text-sm font-semibold transition",
            nudge
              ? "animate-pulse border-amber-400 bg-amber-400/15 text-amber-200"
              : "border-border bg-card/50 text-muted-foreground hover:text-foreground",
          )}
        >
          <Lightbulb className="h-4 w-4" />
          {nudge
            ? (ms ? "Tersekat? Saya tunjukkan cara mula 💡" : "Stuck? Let me show you how to start 💡")
            : (ms ? "Perlukan idea untuk mula?" : "Need an idea to get started?")}
        </button>
      )}
      {open && (
        <div className="rounded-2xl border border-amber-400/40 bg-amber-400/10 p-4 text-sm">
          <p className="mb-2 flex items-center gap-2 font-bold text-amber-200">
            <Lightbulb className="h-4 w-4" />{data?.title ?? (ms ? "Mari mula" : "Let's start")}
          </p>
          {loading && <Loader2 className="h-4 w-4 animate-spin" />}
          {failed && <p className="text-muted-foreground">{ms ? "Tiada bantuan buat masa ini. Cuba tulis apa yang anda tahu dahulu."
                                                           : "No help available right now. Try writing down what you do know first."}</p>}
          <ol className="space-y-3">
            {steps.slice(0, shown).map((st, i) => (
              <li key={i} className="animate-in fade-in slide-in-from-bottom-1">
                <p className="font-semibold">{i + 1}. {st.title}</p>
                {st.body && <p className="text-muted-foreground">{st.body}</p>}
                {st.items && st.items.length > 0 && (
                  <ul className="ml-4 mt-1 list-disc space-y-0.5 text-foreground/90">
                    {st.items.map((it, j) => <li key={j}>{it}</li>)}
                  </ul>
                )}
              </li>
            ))}
          </ol>
          {shown < steps.length && (
            <button onClick={() => setShown((n) => n + 1)} className="mt-3 rounded-full bg-amber-400 px-4 py-1.5 text-xs font-bold text-amber-950">
              {ms ? "Langkah seterusnya" : "Next step"}
            </button>
          )}
          {steps.length > 0 && shown >= steps.length && data?.similar_example && (
            <div className="mt-3">
              <button onClick={() => setShowExample((v) => !v)} className="text-xs font-semibold text-amber-200 underline">
                {ms ? "Lihat contoh serupa yang telah diselesaikan" : "See a similar solved example"}
              </button>
              {showExample && <pre className="mt-2 whitespace-pre-wrap rounded-lg bg-black/30 p-3 text-xs">{data.similar_example}</pre>}
            </div>
          )}
          {data?.connectors && data.connectors.length > 0 && shown >= steps.length && (
            <p className="mt-3 text-xs text-muted-foreground">
              {ms ? "Kata penghubung: " : "Linking words: "}{data.connectors.join(" · ")}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

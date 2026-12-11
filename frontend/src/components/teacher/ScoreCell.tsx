import { useState } from "react";
import { ChevronDown, Loader2, Minus, Plus, Trophy } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { awardClassroomScore, type StudentScore } from "@/services/api";

const QUICK = [1, 5, 10, -1];
const MEDALS = ["bg-amber-400/20 text-amber-300 ring-amber-400/40", "bg-slate-300/15 text-slate-200 ring-slate-300/30", "bg-orange-500/15 text-orange-300 ring-orange-400/30"];

/** Rank badge for the scoreboard: gold/silver/bronze for the top three, plain number after. */
export function RankBadge({ rank, hasScore }: { rank: number; hasScore: boolean }) {
  const medal = hasScore && rank <= 3 ? MEDALS[rank - 1] : "bg-muted/40 text-muted-foreground ring-border";
  return (
    <span className={cn("inline-flex h-6 w-6 items-center justify-center rounded-full text-[11px] font-bold ring-1", medal)}>
      {rank}
    </span>
  );
}

interface Props {
  classroomId: string;
  studentId: string;
  studentName: string;
  value: StudentScore | undefined;
  loading: boolean;
  onChange: (next: StudentScore) => void;
}

/** A student's reward score with a dropdown for quick awards (+1/+5/+10/-1) or a custom amount and note. */
export function ScoreCell({ classroomId, studentId, studentName, value, loading, onChange }: Props) {
  const [open, setOpen] = useState(false);
  const [custom, setCustom] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const apply = async (amount: number) => {
    if (!Number.isInteger(amount) || amount === 0 || Math.abs(amount) > 100) {
      setErr("Enter a whole number from 1 to 100 (or -1 to -100).");
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      onChange(await awardClassroomScore(classroomId, studentId, amount, note));
      setCustom("");
      setNote("");
      setOpen(false);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Couldn't save the score");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Popover open={open} onOpenChange={(o) => { setOpen(o); if (!o) setErr(null); }}>
      <PopoverTrigger asChild>
        <button
          type="button"
          onClick={(e) => e.stopPropagation()}
          aria-label={`Reward score for ${studentName}: edit`}
          className="group inline-flex items-center gap-2 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-1.5 text-sm font-bold tabular-nums text-amber-200 transition hover:border-amber-400/60 hover:bg-amber-500/20"
        >
          <Trophy className="h-3.5 w-3.5 text-amber-300" />
          {loading && !value ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : value ? value.score : "–"}
          <ChevronDown className="h-3.5 w-3.5 opacity-60 transition group-data-[state=open]:rotate-180" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72 space-y-3 p-4" onClick={(e) => e.stopPropagation()}>
        <div>
          <div className="text-sm font-semibold">{studentName}</div>
          <div className="text-xs text-muted-foreground">
            Reward score {value?.score ?? "–"} · {value?.balance ?? "–"} coins to spend
          </div>
        </div>
        <div className="grid grid-cols-4 gap-2">
          {QUICK.map((n) => (
            <Button
              key={n}
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void apply(n)}
              className={cn("font-bold", n < 0 ? "border-destructive/40 text-destructive hover:bg-destructive/10" : "border-emerald-400/40 text-emerald-400 hover:bg-emerald-500/10")}
            >
              {n > 0 ? `+${n}` : n}
            </Button>
          ))}
        </div>
        <div className="space-y-2 border-t border-border pt-3">
          <div className="flex gap-2">
            <Input
              type="number"
              inputMode="numeric"
              min={-100}
              max={100}
              value={custom}
              onChange={(e) => setCustom(e.target.value)}
              placeholder="Custom, e.g. 25 or -3"
              aria-label="Custom amount"
              className="h-9"
            />
            <Button type="button" size="sm" disabled={busy || custom === ""} onClick={() => void apply(Number(custom))}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : custom.startsWith("-") ? <Minus className="h-4 w-4" /> : <Plus className="h-4 w-4" />}
              Apply
            </Button>
          </div>
          <Input value={note} onChange={(e) => setNote(e.target.value)} maxLength={120} placeholder="Reason (optional), e.g. helped a classmate" aria-label="Reason" className="h-9" />
        </div>
        {err && <p role="alert" className="text-xs text-destructive">{err}</p>}
      </PopoverContent>
    </Popover>
  );
}

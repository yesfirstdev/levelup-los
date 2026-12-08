import { useState, type FormEvent } from "react";
import { addMonths } from "date-fns";
import { ArchiveRestore, CalendarClock, ShieldBan } from "lucide-react";
import { toast } from "sonner";
import { Sensitive } from "@/components/brand";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { MAX_REVISIT_NOTE, moveCustomerCard, movePipelineCard, type BoardKind } from "@/data";
import { localDate } from "@/lib/dates";
import { sensitive } from "@/lib/sensitive";
import { cn } from "@/lib/utils";

export type OutcomeColumn = "not_now" | "referral_source" | "not_interested" | "do_not_contact";

const OUTCOMES: Array<{
  id: OutcomeColumn;
  label: string;
  hint: string;
}> = [
  { id: "not_now", label: "Not now", hint: "Timing isn't right; check back later." },
  {
    id: "referral_source",
    label: "Referral source",
    hint: "Not moving forward themselves, happy to introduce others.",
  },
  { id: "not_interested", label: "Not interested", hint: "Declined for now." },
  {
    id: "do_not_contact",
    label: "Do not contact",
    hint: "Remove from outreach and clear any revisit reminder.",
  },
];

const OUTCOME_LABEL: Record<OutcomeColumn, string> = Object.fromEntries(
  OUTCOMES.map((item) => [item.id, item.label]),
) as Record<OutcomeColumn, string>;

const REVISIT_PRESETS: Array<{ label: string; months: number }> = [
  { label: "1 month", months: 1 },
  { label: "3 months", months: 3 },
  { label: "6 months", months: 6 },
  { label: "1 year", months: 12 },
];

export interface TakeOffBoardTarget {
  board: BoardKind;
  personId: string;
  name: string;
  currentColumn: string;
  revisitAt?: string | null;
  revisitNote?: string | null;
}

export interface TakeOffBoardDialogProps {
  target: TakeOffBoardTarget | null;
  initialOutcome?: OutcomeColumn;
  onOpenChange: (open: boolean) => void;
  onMoved?: (outcome: OutcomeColumn) => void;
}

function isOutcomeCol(col: string | undefined): col is OutcomeColumn {
  return (
    col === "not_now" ||
    col === "referral_source" ||
    col === "not_interested" ||
    col === "do_not_contact"
  );
}

export function TakeOffBoardDialog({
  target,
  initialOutcome,
  onOpenChange,
  onMoved,
}: TakeOffBoardDialogProps) {
  if (!target) return null;

  const formKey = `${target.board}:${target.personId}:${initialOutcome ?? ""}`;

  return (
    <Dialog open={!!target} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <TakeOffBoardForm
          key={formKey}
          target={target}
          initialOutcome={initialOutcome}
          onClose={() => onOpenChange(false)}
          onMoved={onMoved}
        />
      </DialogContent>
    </Dialog>
  );
}

function TakeOffBoardForm({
  target,
  initialOutcome,
  onClose,
  onMoved,
}: {
  target: TakeOffBoardTarget;
  initialOutcome?: OutcomeColumn;
  onClose: () => void;
  onMoved?: (outcome: OutcomeColumn) => void;
}) {
  const startOutcome: OutcomeColumn = initialOutcome
    ? initialOutcome
    : isOutcomeCol(target.currentColumn)
      ? target.currentColumn
      : "not_now";

  const [outcome, setOutcome] = useState<OutcomeColumn>(startOutcome);
  const [revisitDate, setRevisitDate] = useState<string>(
    startOutcome === "do_not_contact" ? "" : target.revisitAt ? target.revisitAt.slice(0, 10) : "",
  );
  const [note, setNote] = useState<string>(
    startOutcome === "do_not_contact" ? "" : (target.revisitNote ?? ""),
  );
  const [error, setError] = useState<string | null>(null);

  const isDnc = outcome === "do_not_contact";
  const noteTooLong = !isDnc && note.length > MAX_REVISIT_NOTE;

  const outcomeLabel = (id: OutcomeColumn): string => OUTCOME_LABEL[id];

  const handleSelectOutcome = (next: OutcomeColumn) => {
    setOutcome(next);
    setError(null);
    if (next === "do_not_contact") {
      setRevisitDate("");
      setNote("");
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (noteTooLong) {
      setError(`Note must be ${MAX_REVISIT_NOTE} characters or fewer.`);
      return;
    }

    const revisitAtPayload = isDnc ? null : revisitDate.trim() ? revisitDate.trim() : null;
    const revisitNotePayload = isDnc ? null : note.trim() ? note.trim() : null;

    const prevCol = target.currentColumn;
    const prevAt = target.revisitAt ?? null;
    const prevNote = target.revisitNote ?? null;

    if (target.board === "customer") {
      const res = moveCustomerCard(target.personId, outcome, {
        revisitAt: revisitAtPayload,
        revisitNote: revisitNotePayload,
      });
      if (!res.ok) {
        setError(res.reason ?? "Could not update card.");
        return;
      }
    } else {
      const res = movePipelineCard(target.personId, outcome, {
        revisitAt: revisitAtPayload,
        revisitNote: revisitNotePayload,
      });
      if (!res.ok) {
        setError(res.reason ?? "Could not update card.");
        return;
      }
    }

    const label = outcomeLabel(outcome);
    toast.success(`Moved ${target.name} to ${label}`, {
      action:
        prevCol !== outcome
          ? {
              label: "Undo",
              onClick: () => {
                if (target.board === "customer") {
                  moveCustomerCard(target.personId, prevCol, {
                    revisitAt: prevAt,
                    revisitNote: prevNote,
                  });
                } else {
                  movePipelineCard(target.personId, prevCol, {
                    revisitAt: prevAt,
                    revisitNote: prevNote,
                  });
                }
              },
            }
          : undefined,
    });

    onMoved?.(outcome);
    onClose();
  };

  return (
    <>
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <ArchiveRestore className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
          <span>
            Take <Sensitive kind="name">{target.name}</Sensitive> off the board
          </span>
        </DialogTitle>
        <DialogDescription>
          Choose where to place this contact and when they should resurface in Ready to revisit.
        </DialogDescription>
      </DialogHeader>

      <form onSubmit={handleSubmit} className="flex flex-col gap-4">
        <fieldset className="flex flex-col gap-2">
          <legend className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Outcome
          </legend>
          <div role="radiogroup" aria-label="Outcome column" className="grid gap-2 sm:grid-cols-2">
            {OUTCOMES.map((item) => {
              const selected = outcome === item.id;
              const label = outcomeLabel(item.id);
              return (
                <button
                  key={item.id}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  onClick={() => handleSelectOutcome(item.id)}
                  className={cn(
                    "flex flex-col items-start gap-0.5 rounded-xl border p-3 text-left transition-colors",
                    selected
                      ? item.id === "do_not_contact"
                        ? "border-bad bg-bad-soft/40 text-foreground"
                        : "border-primary bg-primary-soft/40 text-foreground"
                      : "border-line bg-surface hover:bg-surface-2",
                  )}
                >
                  <span className="text-sm font-medium text-foreground">{label}</span>
                  <span className="text-[11px] leading-snug text-muted-foreground">
                    {item.hint}
                  </span>
                </button>
              );
            })}
          </div>
        </fieldset>

        {isDnc ? (
          <div className="flex items-center gap-2 rounded-xl border border-bad/40 bg-bad-soft/25 p-3 text-xs text-foreground">
            <ShieldBan className="h-3.5 w-3.5 shrink-0 text-bad" aria-hidden="true" />
            <span>Revisit timing is locked and cleared for Do not contact.</span>
          </div>
        ) : (
          <fieldset className="flex flex-col gap-2.5 rounded-xl border border-line bg-surface-2/40 p-3">
            <div className="flex items-center justify-between gap-2">
              <legend className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                <CalendarClock className="h-3.5 w-3.5" aria-hidden="true" />
                When to revisit
              </legend>
            </div>

            <div className="flex flex-wrap gap-1.5">
              {REVISIT_PRESETS.map((preset) => {
                const presetDate = localDate(addMonths(new Date(), preset.months));
                const active = revisitDate === presetDate;
                return (
                  <Button
                    key={preset.months}
                    type="button"
                    size="sm"
                    variant={active ? "default" : "outline"}
                    onClick={() => {
                      setRevisitDate(presetDate);
                      setError(null);
                    }}
                    className="h-8 text-xs"
                  >
                    {preset.label}
                  </Button>
                );
              })}
              <Button
                type="button"
                size="sm"
                variant={revisitDate === "" ? "secondary" : "outline"}
                onClick={() => {
                  setRevisitDate("");
                  setError(null);
                }}
                className="h-8 text-xs"
              >
                Never contact again
              </Button>
            </div>

            <div className="flex flex-col gap-1">
              <Label htmlFor="take-off-revisit-date" className="text-xs">
                Custom revisit date
              </Label>
              <Input
                id="take-off-revisit-date"
                type="date"
                value={revisitDate}
                onChange={(e) => {
                  setRevisitDate(e.target.value);
                  setError(null);
                }}
                className="h-9 w-full sm:w-52"
              />
            </div>

            <div className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-2">
                <Label htmlFor="take-off-revisit-note" className="text-xs">
                  Revisit note (optional)
                </Label>
                <span
                  className={cn(
                    "text-[11px] tabular-nums",
                    noteTooLong ? "font-medium text-bad" : "text-muted-foreground",
                  )}
                >
                  {note.length}/{MAX_REVISIT_NOTE}
                </span>
              </div>
              <Textarea
                id="take-off-revisit-note"
                value={note}
                maxLength={MAX_REVISIT_NOTE}
                rows={3}
                placeholder="Context for why now isn't the moment…"
                onChange={(e) => {
                  setNote(e.target.value);
                  if (error) setError(null);
                }}
                {...sensitive("note")}
              />
            </div>
          </fieldset>
        )}

        {error ? (
          <p role="alert" className="text-xs text-bad">
            {error}
          </p>
        ) : null}

        <DialogFooter className="gap-2 sm:gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant={isDnc ? "destructive" : "default"} disabled={noteTooLong}>
            {isDnc ? "Confirm Do not contact" : "Confirm"}
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}

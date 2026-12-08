import { useState, type FormEvent } from "react";
import { Target, X } from "lucide-react";
import { toast } from "sonner";
import { Sensitive } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  setPipelineGoal,
  useCustomerActivity,
  usePipelineActivity,
  usePipelineGoals,
  useStageNames,
  validGoal,
  type BoardKind,
  type PipelineScope,
} from "@/data";
import { cn } from "@/lib/utils";
import { plural } from "./format";

export interface GoalHeaderProps {
  board: BoardKind;
  scope: PipelineScope;
  month: string;
  inspectedName?: string | null;
}

/**
 * Adaptive monthly goal bar above the pipeline board (F10).
 * Shows the Team goal in team scope, Personal goal in personal ("mine") scope,
 * and read-only team/personal goals when inspecting a downline via `?person=<id>`.
 * Clicking the goal bar opens the inline editor directly.
 */
export function GoalHeader({ board, scope, month, inspectedName }: GoalHeaderProps) {
  const isPersonalScope = scope === "mine" || scope.endsWith(":mine");
  const isDownline = scope.startsWith("person:");
  const downlineId = isDownline ? scope.replace(/^person:/, "").replace(/:mine$/, "") : null;

  const goals = usePipelineGoals(board, scope);
  const recruitingActivity = usePipelineActivity(scope, month);
  const customerActivity = useCustomerActivity(scope, month);
  const stageNames = useStageNames(board);

  // When viewing a downline's team scope, also read their personal goal & progress so
  // an upline sees both their Team goal and Personal goal at a glance.
  const downlinePersonalScope: PipelineScope = downlineId ? `person:${downlineId}:mine` : scope;
  const downlinePersonalGoals = usePipelineGoals(board, downlinePersonalScope);
  const downlinePersonalRecruiting = usePipelineActivity(downlinePersonalScope, month);
  const downlinePersonalCustomer = useCustomerActivity(downlinePersonalScope, month);

  const scopeKey = `${board}:${scope}`;
  const [editScopeKey, setEditScopeKey] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);

  const editing = editScopeKey === scopeKey;

  if (!goals) return null;

  const currentCount =
    board === "recruiting"
      ? (recruitingActivity?.counts.first_meeting ?? 0)
      : (customerActivity?.counts.first_meeting ?? 0);

  const activeKind: "team" | "personal" = isPersonalScope ? "personal" : "team";
  const activeGoal = isPersonalScope ? goals.personalGoal : goals.teamGoal;
  const canClear = isPersonalScope ? goals.personalGoal != null : goals.ownTeamGoal;
  const inheritedFrom = !isPersonalScope && !goals.ownTeamGoal ? goals.teamGoalFrom : null;

  const metricLabel = stageNames.name("first_meeting");
  const goalTitle = isPersonalScope ? "Personal goal" : "Team goal";

  const downlineSecondary = (() => {
    if (!isDownline || !downlineId) return null;
    if (!isPersonalScope) {
      const pGoal = downlinePersonalGoals?.personalGoal ?? null;
      const pCount =
        board === "recruiting"
          ? (downlinePersonalRecruiting?.counts.first_meeting ?? 0)
          : (downlinePersonalCustomer?.counts.first_meeting ?? 0);
      return {
        label: "Personal goal",
        count: pCount,
        goal: pGoal,
      };
    }
    return {
      label: "Team goal",
      count: null,
      goal: downlinePersonalGoals?.teamGoal ?? goals.teamGoal,
    };
  })();

  const openEditor = () => {
    setDraft(activeGoal != null ? String(activeGoal) : "");
    setError(null);
    setEditScopeKey(scopeKey);
  };

  const closeEditor = () => {
    setEditScopeKey(null);
    setError(null);
  };

  const handleSave = (e: FormEvent) => {
    e.preventDefault();
    const trimmed = draft.trim();
    const parsed = Number(trimmed);
    if (!trimmed || !Number.isInteger(parsed) || !validGoal(parsed)) {
      setError("Enter a whole number of 1 or more.");
      return;
    }
    const ok = setPipelineGoal(board, activeKind, parsed);
    if (!ok) {
      setError("Could not update this goal.");
      return;
    }
    closeEditor();
    toast.success(`${goalTitle} updated to ${parsed}`);
  };

  const handleClear = () => {
    const ok = setPipelineGoal(board, activeKind, null);
    if (!ok) {
      setError("Could not clear this goal.");
      return;
    }
    closeEditor();
    toast.success(
      activeKind === "team" && goals.inherited.from
        ? "Reverted to upline's team goal"
        : `${goalTitle} cleared`,
    );
  };

  const pct =
    activeGoal != null && activeGoal > 0
      ? Math.min(100, Math.round((currentCount / activeGoal) * 100))
      : 0;
  const clampedNow = activeGoal != null ? Math.min(currentCount, activeGoal) : 0;

  const goalSummary = (
    <div className="flex min-w-0 flex-1 flex-col gap-1.5">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs sm:text-[13px]">
        <span className="inline-flex items-center gap-1.5 font-semibold text-foreground">
          <Target className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
          {inspectedName ? (
            <span>
              <Sensitive kind="name">{inspectedName}</Sensitive>
              {" · "}
              {goalTitle}
            </span>
          ) : (
            <span>{goalTitle}</span>
          )}
        </span>

        {activeGoal != null ? (
          <span className="tabular-nums text-muted-foreground">
            <strong className="font-semibold text-foreground">{currentCount}</strong>
            {" / "}
            <span
              className={cn(
                goals.canEdit &&
                  !editing &&
                  "rounded px-1 -mx-1 transition-colors group-hover:bg-surface-2 group-hover:text-foreground",
              )}
            >
              {activeGoal}
            </span>{" "}
            <span className="text-muted-foreground">({metricLabel})</span>
          </span>
        ) : (
          <span className="text-muted-foreground">
            {plural(currentCount, metricLabel.toLowerCase())}
            {" · "}
            <span
              className={cn(
                goals.canEdit &&
                  !editing &&
                  "underline decoration-dashed underline-offset-4 group-hover:text-foreground",
              )}
            >
              {goals.canEdit
                ? isPersonalScope
                  ? "Set a personal goal"
                  : "Set team goal"
                : `No ${goalTitle.toLowerCase()} set`}
            </span>
          </span>
        )}
      </div>

      {(inheritedFrom || downlineSecondary) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {inheritedFrom ? (
            <span className="rounded-full bg-surface-2 px-2 py-0.5 text-[11px] text-muted-foreground">
              Inherited from <Sensitive kind="name">{inheritedFrom}</Sensitive>
            </span>
          ) : null}

          {downlineSecondary ? (
            <span className="rounded-full bg-surface-2 px-2.5 py-0.5 text-xs text-muted-foreground">
              {downlineSecondary.label}:{" "}
              {downlineSecondary.goal != null ? (
                <span className="font-medium tabular-nums text-foreground">
                  {downlineSecondary.count != null
                    ? `${downlineSecondary.count} / ${downlineSecondary.goal}`
                    : downlineSecondary.goal}
                </span>
              ) : (
                <span className="text-muted-foreground">Not set</span>
              )}
            </span>
          ) : null}
        </div>
      )}

      {activeGoal != null ? (
        <div className="flex items-center gap-2.5">
          <div
            role="progressbar"
            aria-label={`${goalTitle} progress`}
            aria-valuemin={0}
            aria-valuemax={activeGoal}
            aria-valuenow={clampedNow}
            className="h-2 min-w-0 flex-1 overflow-hidden rounded-full bg-surface-2"
          >
            <div
              className={cn(
                "h-full rounded-full transition-all",
                currentCount >= activeGoal ? "bg-good" : "bg-primary",
              )}
              style={{ width: `${pct}%` }}
            />
          </div>
          <span className="shrink-0 text-xs font-medium tabular-nums text-muted-foreground">
            {pct}%
          </span>
        </div>
      ) : null}
    </div>
  );

  return (
    <div className="relative mx-auto w-full max-w-md">
      <section
        aria-label="Monthly goal"
        className={cn(
          "glass w-full rounded-xl border border-line bg-surface px-3 py-1.5 shadow-xs transition-colors",
          goals.canEdit && !editing && "hover:border-primary/40",
        )}
      >
        {goals.canEdit && !editing ? (
          <button
            type="button"
            onClick={openEditor}
            title={`Click to edit ${goalTitle.toLowerCase()}`}
            aria-label={
              activeGoal != null
                ? `Edit ${goalTitle.toLowerCase()}`
                : isPersonalScope
                  ? "Set a personal goal"
                  : "Set team goal"
            }
            className="group flex w-full cursor-pointer items-center justify-between gap-3 rounded-lg text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            {goalSummary}
          </button>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-3">{goalSummary}</div>
        )}
      </section>

      {goals.canEdit && editing ? (
        <form
          onSubmit={handleSave}
          noValidate
          className="glass glass-reading mt-1.5 flex flex-col gap-2 rounded-xl border border-line bg-popover p-3 text-popover-foreground shadow-lg xl:absolute xl:inset-x-0 xl:top-full xl:z-30"
        >
          <div className="flex flex-wrap items-center gap-2">
            <label
              htmlFor={`goal-input-${board}-${activeKind}`}
              className="text-xs font-medium text-muted-foreground"
            >
              Monthly {goalTitle.toLowerCase()}
            </label>
            <Input
              id={`goal-input-${board}-${activeKind}`}
              type="number"
              min={1}
              max={9999}
              step={1}
              inputMode="numeric"
              value={draft}
              onChange={(e) => {
                setDraft(e.target.value);
                if (error) setError(null);
              }}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.preventDefault();
                  closeEditor();
                }
              }}
              aria-label={goalTitle}
              aria-invalid={error ? true : undefined}
              placeholder="e.g. 12"
              className="h-8 w-20 tabular-nums [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none"
              autoFocus
            />
            <Button type="submit" size="sm" className="h-8">
              Save
            </Button>
            {canClear ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={handleClear}
                className="h-8 text-muted-foreground hover:text-foreground"
              >
                {!isPersonalScope && goals.inherited.from
                  ? "Use upline's"
                  : !isPersonalScope
                    ? "Use default"
                    : "Clear"}
              </Button>
            ) : null}
            <Button
              type="button"
              variant="ghost"
              size="icon"
              onClick={closeEditor}
              aria-label="Cancel goal edit"
              className="ml-auto h-7 w-7"
            >
              <X className="h-4 w-4" />
            </Button>
          </div>
          {error ? (
            <p role="alert" className="text-xs text-bad">
              {error}
            </p>
          ) : null}
        </form>
      ) : null}
    </div>
  );
}

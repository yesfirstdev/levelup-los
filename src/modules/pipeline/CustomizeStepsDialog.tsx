import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  ArrowDown,
  ArrowUp,
  Check,
  Flag,
  Lock,
  Pencil,
  Plus,
  RotateCcw,
  Trash2,
  X,
} from "lucide-react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import {
  DEFAULT_CUSTOMER_TARGETS,
  DEFAULT_TARGETS,
  MAX_STEP_LABEL,
  RECRUITING_STEP_BANDS,
  addPipelineStep,
  deletePipelineStep,
  hidePipelineStep,
  movePipelineStep,
  renamePipelineStep,
  resetStepConversionTargets,
  saveStageNames,
  setConversionTargets,
  setCustomerConversionTargets,
  setStepConversionTarget,
  showPipelineStep,
  stageSourceHint,
  useCurrentUser,
  useCustomerColumns,
  useCustomerStepsEditor,
  usePipelineColumns,
  useStageNameEditor,
  useStageNames,
  useStepsEditor,
  useTeamSettings,
  validTarget,
  type BoardKind,
  type CustomerStepBand,
  type StageNameEditor,
  type StageNameRow,
  type StepBand,
} from "@/data";
import { plural } from "./format";
import { nextOwnName, stageEditError } from "./stageNameEdit";
import { defaultColumnTargetsForBoard } from "./stepConversions";

import { Sensitive } from "@/components/brand";
/** A band of the steps editor (the same shape on both boards). */
interface EditorBand {
  band: string;
  steps: EditorStep[];
}
interface EditorStep {
  step: { id: string; label: string; band: string };
  own: boolean;
  hiddenBy: string | null;
  ownerName: string;
  hiddenByName: string | null;
  cards: number;
}

/** The viewer's milestone names for a board (their own, else inherited, else the defaults). */
function useMilestoneNames(kind: BoardKind) {
  const names = useStageNames(kind);
  return {
    label: (band: string) => names.name(band),
  };
}

interface TargetContext {
  milestoneValue: (stageKey: string) => number | null;
  milestoneInherited: (stageKey: string) => number | null;
  saveMilestone: (stageKey: string, value: number) => void;
  stepCustomValue: (stepId: string) => number | null;
  stepPlaceholder: (stepId: string) => number | null;
  saveStep: (stepId: string, value: number | null) => void;
}

/**
 * Customize steps: the four stages keep their order and meaning, but their
 * names are yours to change (click one to edit it in place); inherited steps
 * can be hidden for your team; your own steps can be added, renamed,
 * reordered and deleted. Conversion targets for each milestone and step can
 * also be adjusted inline.
 */
export function CustomizeStepsDialog({
  open,
  onOpenChange,
  kind = "recruiting",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  kind?: BoardKind;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="max-h-[90dvh] grid-cols-[minmax(0,1fr)] overflow-y-auto sm:max-w-lg"
        // Escape in an inline name or target field cancels that edit; it doesn't close the dialog.
        onEscapeKeyDown={(e) => {
          if ((e.target as HTMLElement | null)?.closest?.("[data-stage-name-input]"))
            e.preventDefault();
        }}
      >
        <DialogHeader>
          <DialogTitle>
            {kind === "customer" ? "Customize customer steps" : "Customize steps"}
          </DialogTitle>
          <DialogDescription>
            People below you see your stage names and conversion targets unless they set their own.
          </DialogDescription>
        </DialogHeader>
        {kind === "customer" ? <CustomerBands /> : <RecruitingBands />}
      </DialogContent>
    </Dialog>
  );
}

function RecruitingBands() {
  // The band after Registered is edited like the three before it.
  return <Bands bands={useStepsEditor(RECRUITING_STEP_BANDS)} kind="recruiting" />;
}

function CustomerBands() {
  return <Bands bands={useCustomerStepsEditor()} kind="customer" />;
}

function Bands({ bands, kind }: { bands: EditorBand[]; kind: BoardKind }) {
  const editor = useStageNameEditor(kind);
  const me = useCurrentUser().personId;
  const settings = useTeamSettings("mine");
  const recruitingCols = usePipelineColumns(kind === "recruiting" ? me : undefined);
  const customerCols = useCustomerColumns(kind === "customer" ? me : undefined);
  const activeCols = kind === "recruiting" ? recruitingCols : customerCols;

  const recTargets = settings?.targets ?? DEFAULT_TARGETS;
  const custTargets = settings?.customerTargets ?? DEFAULT_CUSTOMER_TARGETS;

  const milestoneTargetMap = useMemo((): Record<string, number> => {
    if (kind === "recruiting") {
      return {
        first_meeting: recTargets.contactToMeeting,
        first_plan: recTargets.meetingToPlan,
        registered: recTargets.planToRegistered,
      };
    }
    return {
      first_meeting: custTargets.contactToMeeting,
      first_sale: custTargets.meetingToSale,
      on_ditto: custTargets.saleToDitto,
    };
  }, [kind, recTargets, custTargets]);

  const defaultColTargets = useMemo(
    () => defaultColumnTargetsForBoard(activeCols, milestoneTargetMap),
    [activeCols, milestoneTargetMap],
  );

  const stepTargets = settings?.stepTargets ?? {};
  const ownStepTargets = settings?.ownStepTargets ?? {};
  const boardStepIds = useMemo(() => bands.flatMap((b) => b.steps.map((s) => s.step.id)), [bands]);
  const ownMilestoneTargets =
    kind === "recruiting"
      ? settings?.targetsFromId === settings?.personId
      : settings?.customerTargetsFromId === settings?.personId;
  const hasOwnStepTargets = boardStepIds.some((id) => ownStepTargets[id] != null);

  const targets: TargetContext = {
    milestoneValue: (stageKey) => milestoneTargetMap[stageKey] ?? null,
    milestoneInherited: (stageKey) => {
      if (kind === "recruiting") {
        const inh = settings?.inherited.targets ?? DEFAULT_TARGETS;
        if (stageKey === "first_meeting") return inh.contactToMeeting;
        if (stageKey === "first_plan") return inh.meetingToPlan;
        if (stageKey === "registered") return inh.planToRegistered;
        return null;
      }
      const inh = settings?.inherited.customerTargets ?? DEFAULT_CUSTOMER_TARGETS;
      if (stageKey === "first_meeting") return inh.contactToMeeting;
      if (stageKey === "first_sale") return inh.meetingToSale;
      if (stageKey === "on_ditto") return inh.saleToDitto;
      return null;
    },
    saveMilestone: (stageKey, value) => {
      if (!validTarget(value)) return;
      if (kind === "recruiting") {
        const next = { ...recTargets };
        if (stageKey === "first_meeting") next.contactToMeeting = value;
        else if (stageKey === "first_plan") next.meetingToPlan = value;
        else if (stageKey === "registered") next.planToRegistered = value;
        else return;
        setConversionTargets(next);
      } else {
        const next = { ...custTargets };
        if (stageKey === "first_meeting") next.contactToMeeting = value;
        else if (stageKey === "first_sale") next.meetingToSale = value;
        else if (stageKey === "on_ditto") next.saleToDitto = value;
        else return;
        setCustomerConversionTargets(next);
      }
    },
    stepCustomValue: (stepId) => stepTargets[stepId] ?? null,
    stepPlaceholder: (stepId) => defaultColTargets.get(stepId) ?? null,
    saveStep: (stepId, value) => {
      setStepConversionTarget(stepId, value);
    },
  };

  const resetTargets = () => {
    if (kind === "recruiting") setConversionTargets(null);
    else setCustomerConversionTargets(null);
    resetStepConversionTargets(boardStepIds);
    const upName =
      kind === "recruiting"
        ? settings?.inherited.targetsFrom
        : settings?.inherited.customerTargetsFrom;
    toast.success(`Using ${upName ? `${upName}'s` : "the default"} conversion targets`);
  };

  // The customer board has one stage after its last band; the recruiting board's last stage is Registered, which has its own band.
  const last = editor.rows[bands.length];
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
      <ol className="grid grid-cols-[minmax(0,1fr)] gap-4">
        {bands.map((b, i) => (
          <BandEditor
            key={b.band}
            band={b}
            index={i}
            kind={kind}
            editor={editor}
            targets={targets}
          />
        ))}
        {last && (
          <li className="grid gap-1.5">
            <StageRow
              kind={kind}
              index={bands.length + 1}
              row={last}
              editor={editor}
              targets={targets}
            />
          </li>
        )}
      </ol>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3 text-[11.5px] text-muted-foreground">
        <p className="min-w-0 flex-1">
          Target % sets when a milestone or column starts glowing (yellow → red). Leave a step blank
          for the auto target.
        </p>
        {(ownMilestoneTargets || hasOwnStepTargets) && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 shrink-0 gap-1 px-2 text-[11.5px]"
            onClick={resetTargets}
          >
            <RotateCcw className="size-3" aria-hidden="true" />
            Reset targets
          </Button>
        )}
      </div>
    </div>
  );
}

/** Compact inline percentage input (1..100%) that commits on Enter or blur. */
function TargetInput({
  label,
  value,
  placeholder,
  allowBlank,
  showPrefix = false,
  onSave,
}: {
  label: string;
  value: number | null;
  placeholder: string;
  allowBlank: boolean;
  showPrefix?: boolean;
  onSave: (value: number | null) => void;
}) {
  const formatted = value === null ? "" : String(value);
  const [draft, setDraft] = useState(formatted);
  useEffect(() => {
    setDraft(formatted);
  }, [formatted]);

  const trimmed = draft.trim();
  const parsed = trimmed === "" ? null : Number(trimmed);
  const invalid = trimmed === "" ? !allowBlank : parsed === null || !validTarget(parsed);

  const commit = () => {
    if (trimmed === formatted) return;
    if (invalid) {
      setDraft(formatted);
      return;
    }
    onSave(parsed);
  };

  return (
    <label
      className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-muted-foreground"
      title={
        allowBlank
          ? "Conversion target % (blank uses auto target)"
          : "Milestone conversion target %"
      }
    >
      {showPrefix && <span className="hidden sm:inline">Target</span>}
      <Input
        data-stage-name-input=""
        type="number"
        inputMode="numeric"
        min={1}
        max={100}
        step={1}
        value={draft}
        placeholder={placeholder}
        aria-label={label}
        aria-invalid={invalid || undefined}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing) return;
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
            (e.currentTarget as HTMLInputElement).blur();
          } else if (e.key === "Escape") {
            e.preventDefault();
            setDraft(formatted);
            (e.currentTarget as HTMLInputElement).blur();
          }
        }}
        className={cn(
          "h-6 w-12 bg-surface px-1.5 text-right text-[12px] font-semibold tabular-nums [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none",
          invalid && "border-bad focus-visible:ring-bad/40",
        )}
      />
      <span>%</span>
    </label>
  );
}

/**
 * One stage: its name edits in place (tap or click it, or Tab to it and press
 * Enter; the name is selected so typing replaces it; Enter or leaving the field
 * saves, Escape cancels, an emptied field goes back to the inherited or
 * built-in name). Below it, where the name comes from, or Reset for your own.
 */
function StageRow({
  kind,
  index,
  row,
  editor,
  targets,
}: {
  kind: BoardKind;
  index: number;
  row: StageNameRow;
  editor: StageNameEditor;
  targets: TargetContext;
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [saveError, setSaveError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  /** Set once an edit has ended, so the blur that follows doesn't save again. */
  const finished = useRef(false);
  /** Hand focus back to the name after Enter or Escape, not after tabbing away. */
  const refocus = useRef(false);
  const name = row.effective.name;
  const own = row.own !== "";
  const liveError = editing
    ? stageEditError(kind, editor.rows, editor.reserved, row.key, value)
    : null;
  const error = liveError ?? saveError;
  const milestoneTarget = targets.milestoneValue(row.key);
  const inheritedTarget = targets.milestoneInherited(row.key);

  useLayoutEffect(() => {
    if (editing) {
      input.current?.focus();
      input.current?.select();
    } else if (refocus.current) {
      refocus.current = false;
      trigger.current?.focus();
    }
  }, [editing]);

  const start = () => {
    finished.current = false;
    setValue(name);
    setSaveError(null);
    setEditing(true);
  };
  const stop = (focusName: boolean) => {
    finished.current = true;
    refocus.current = focusName;
    setSaveError(null);
    setEditing(false);
  };
  /** Save what was typed; false when it was refused (the message stays under the field). */
  const commit = (): boolean => {
    const next = nextOwnName(row, value);
    if (next === null) return true;
    const message = stageEditError(kind, editor.rows, editor.reserved, row.key, next);
    if (message) {
      setSaveError(message);
      return false;
    }
    const draft = Object.fromEntries(editor.rows.map((r) => [r.key, r.own]));
    draft[row.key] = next;
    const r = saveStageNames(kind, draft);
    if (!r.ok) {
      setSaveError(r.errors[row.key] ?? Object.values(r.errors)[0] ?? "Couldn’t save that name.");
      return false;
    }
    return true;
  };
  const reset = () => {
    const draft = Object.fromEntries(editor.rows.map((r) => [r.key, r.own]));
    draft[row.key] = "";
    const r = saveStageNames(kind, draft);
    setSaveError(
      r.ok
        ? null
        : (r.errors[row.key] ?? Object.values(r.errors)[0] ?? "Couldn’t reset that name."),
    );
  };

  const hint = stageSourceHint(row.inherited);
  const inheritedHint =
    row.inherited.source === "default" ? hint : `${hint} · default is ${row.inherited.defaultName}`;
  const hintId = `stage-${kind}-${row.key}-note`;

  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-1 rounded-lg bg-surface-2 px-3 py-2 text-[13px]">
      <div className="flex items-center gap-2">
        <span className="grid size-5 shrink-0 place-items-center rounded-md bg-foreground text-[11px] font-extrabold text-background">
          {index}
        </span>
        <Flag className="size-3.5 shrink-0 text-amber-strong" aria-hidden="true" />
        {editing ? (
          <Input
            ref={input}
            data-stage-name-input=""
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              setSaveError(null);
            }}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === "Enter") {
                e.preventDefault();
                if (commit()) stop(true);
              } else if (e.key === "Escape") {
                e.preventDefault();
                stop(true);
              }
            }}
            onBlur={() => {
              if (finished.current) return;
              if (commit()) stop(false);
            }}
            placeholder={row.inherited.name}
            aria-label={`Name of stage ${index}`}
            aria-invalid={!!error}
            aria-describedby={hintId}
            enterKeyHint="done"
            autoComplete="off"
            className="h-7 min-w-0 flex-1 text-[13px] font-bold"
          />
        ) : (
          <button
            ref={trigger}
            type="button"
            onClick={start}
            aria-label={`Rename stage ${name}`}
            title="Rename this stage"
            className="-mx-1.5 flex min-w-0 items-center gap-1.5 rounded-md px-1.5 py-1 text-left font-bold outline-none transition-colors hover:bg-surface focus-visible:bg-surface focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            <span className="min-w-0 truncate">{name}</span>
            <Pencil className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
          </button>
        )}
        <div className="ml-auto flex shrink-0 items-center gap-2.5">
          {milestoneTarget !== null && !editing && (
            <TargetInput
              label={`Conversion target for ${name}`}
              value={milestoneTarget}
              placeholder={String(inheritedTarget ?? milestoneTarget)}
              allowBlank={false}
              showPrefix
              onSave={(n) => {
                if (n !== null) targets.saveMilestone(row.key, n);
              }}
            />
          )}
          <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-semibold text-muted-foreground">
            <Lock className="size-3" aria-hidden="true" /> Milestone
          </span>
        </div>
      </div>
      <p
        id={hintId}
        role={error ? "alert" : undefined}
        className={cn("pl-[34px] text-[11.5px]", error ? "text-bad" : "text-muted-foreground")}
      >
        {error ??
          (own ? (
            <>
              Your name ·{" "}
              <button
                type="button"
                onClick={reset}
                aria-label={`Reset ${name} to ${row.inherited.name}`}
                className="rounded font-semibold text-foreground underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
              >
                Reset
              </button>
            </>
          ) : (
            inheritedHint
          ))}
      </p>
    </div>
  );
}

function BandEditor({
  band,
  index,
  kind,
  editor,
  targets,
}: {
  band: EditorBand;
  index: number;
  kind: BoardKind;
  editor: StageNameEditor;
  targets: TargetContext;
}) {
  const [label, setLabel] = useState("");
  const [error, setError] = useState<string | null>(null);
  const own = band.steps.filter((s) => s.own);
  const names = useMilestoneNames(kind);
  const name = names.label(band.band);
  const add = () => {
    const r = addPipelineStep(band.band as StepBand | CustomerStepBand, label, kind);
    if (!r.ok) {
      setError(r.error);
      return;
    }
    setLabel("");
    setError(null);
  };
  return (
    <li className="grid grid-cols-[minmax(0,1fr)] gap-1.5" aria-label={`${name} band`}>
      <StageRow
        kind={kind}
        index={index + 1}
        row={editor.rows[index]}
        editor={editor}
        targets={targets}
      />
      {kind === "recruiting" && band.band === "registered" && (
        <p className="pl-[34px] text-[11.5px] text-muted-foreground">
          Steps for after someone registers, for example Activated.
        </p>
      )}
      <ul className="grid gap-1 pl-3">
        {band.steps.map((s) => (
          <StepRow
            key={s.step.id}
            s={s}
            kind={kind}
            first={own[0]?.step.id === s.step.id}
            last={own[own.length - 1]?.step.id === s.step.id}
            targets={targets}
          />
        ))}
        {band.steps.length === 0 && (
          <li className="px-2 py-1 text-[12px] text-faint">No steps in this band yet.</li>
        )}
      </ul>
      <form
        className="grid gap-1 pl-3"
        onSubmit={(e) => {
          e.preventDefault();
          add();
        }}
      >
        <div className="flex gap-2">
          <Input
            value={label}
            maxLength={MAX_STEP_LABEL + 5}
            onChange={(e) => {
              setLabel(e.target.value);
              setError(null);
            }}
            placeholder={`Add a step after ${name}`}
            aria-label={`New step after ${name}`}
            aria-invalid={!!error}
            className="h-8 text-[13px]"
          />
          <Button type="submit" size="sm" variant="soft" disabled={!label.trim()}>
            <Plus /> Add
          </Button>
        </div>
        {error && <p className="text-[11.5px] text-bad">{error}</p>}
      </form>
    </li>
  );
}

function StepRow({
  s,
  first,
  last,
  kind,
  targets,
}: {
  s: EditorStep;
  first: boolean;
  last: boolean;
  kind: BoardKind;
  targets: TargetContext;
}) {
  const [editing, setEditing] = useState(false);
  const names = useMilestoneNames(kind);
  const [name, setName] = useState(s.step.label);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const hiddenByUpline = !!s.hiddenBy && s.hiddenByName !== "You";
  const hidden = !!s.hiddenBy;
  const customStepTarget = targets.stepCustomValue(s.step.id);
  const autoStepTarget = targets.stepPlaceholder(s.step.id);

  const save = () => {
    const r = renamePipelineStep(s.step.id, name, kind);
    if (!r.ok) {
      setError(r.error);
      return;
    }
    setEditing(false);
    setError(null);
  };
  const remove = () => {
    const r = deletePipelineStep(s.step.id, kind);
    if (r.ok)
      toast.success(
        `${s.step.label} deleted${r.moved ? ` · ${plural(r.moved, "card")} moved back to the milestone` : ""}`,
      );
    else toast.error(r.error);
  };

  return (
    <li
      className={cn(
        "grid gap-1 rounded-lg border border-line px-2.5 py-1.5",
        hidden && "border-dashed bg-surface-2/50",
      )}
    >
      <div className="flex min-h-8 items-center gap-2 text-[13px]">
        {editing ? (
          <form
            className="flex min-w-0 flex-1 gap-1.5"
            onSubmit={(e) => {
              e.preventDefault();
              save();
            }}
          >
            <Input
              autoFocus
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setError(null);
              }}
              aria-label="Step name"
              className="h-7 text-[13px]"
            />
            <Button
              type="submit"
              size="icon"
              variant="soft"
              className="size-7"
              aria-label="Save name"
            >
              <Check />
            </Button>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              className="size-7"
              aria-label="Cancel"
              onClick={() => {
                setEditing(false);
                setName(s.step.label);
                setError(null);
              }}
            >
              <X />
            </Button>
          </form>
        ) : (
          <>
            <span
              className={cn(
                "min-w-0 truncate font-semibold",
                hidden && "text-muted-foreground line-through",
              )}
            >
              {s.step.label}
            </span>
            <span className="shrink-0 text-[11px] text-faint">
              {s.own ? (
                "Your step"
              ) : (
                <>
                  <Sensitive kind="name">{s.ownerName}</Sensitive>’s step
                </>
              )}
            </span>
            <span className="ml-auto flex shrink-0 items-center gap-1.5">
              {!hidden && (
                <TargetInput
                  label={`Conversion target for ${s.step.label}`}
                  value={customStepTarget}
                  placeholder={autoStepTarget != null ? String(autoStepTarget) : "–"}
                  allowBlank
                  onSave={(n) => targets.saveStep(s.step.id, n)}
                />
              )}
              <span className="flex shrink-0 items-center gap-0.5">
                {s.own ? (
                  <>
                    <IconBtn label={`Rename ${s.step.label}`} onClick={() => setEditing(true)}>
                      <Pencil />
                    </IconBtn>
                    <IconBtn
                      label={`Move ${s.step.label} up`}
                      disabled={first}
                      onClick={() => movePipelineStep(s.step.id, -1, kind)}
                    >
                      <ArrowUp />
                    </IconBtn>
                    <IconBtn
                      label={`Move ${s.step.label} down`}
                      disabled={last}
                      onClick={() => movePipelineStep(s.step.id, 1, kind)}
                    >
                      <ArrowDown />
                    </IconBtn>
                    <IconBtn
                      label={`Delete ${s.step.label}`}
                      onClick={() => (s.cards ? setConfirm(true) : remove())}
                    >
                      <Trash2 />
                    </IconBtn>
                  </>
                ) : (
                  <Switch
                    checked={!hidden}
                    disabled={hiddenByUpline}
                    onCheckedChange={(on) => {
                      if (on) showPipelineStep(s.step.id, kind);
                      else hidePipelineStep(s.step.id, kind);
                    }}
                    aria-label={`Show ${s.step.label} on your team's board`}
                  />
                )}
              </span>
            </span>
          </>
        )}
      </div>
      {error && <p className="text-[11.5px] text-bad">{error}</p>}
      {hiddenByUpline && (
        <p className="text-[11px] text-muted-foreground">
          Hidden by <Sensitive kind="name">{s.hiddenByName}</Sensitive> for their team.
        </p>
      )}
      <AlertDialog open={confirm} onOpenChange={setConfirm}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete {s.step.label}?</AlertDialogTitle>
            <AlertDialogDescription>
              {plural(s.cards, "card")} in it move back to {names.label(s.step.band)}. Past moves
              still count toward the milestone. Your team loses this step too.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={remove}>Delete</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </li>
  );
}

function IconBtn({
  label,
  onClick,
  disabled,
  children,
}: {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <Button
      type="button"
      size="icon"
      variant="ghost"
      className="size-7 text-muted-foreground [&_svg]:size-3.5"
      aria-label={label}
      disabled={disabled}
      onClick={onClick}
    >
      {children}
    </Button>
  );
}

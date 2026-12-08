import { useMemo, useState } from "react";
import { ArrowLeft, ArrowRight, ChevronRight, Flame } from "lucide-react";
import { Sensitive } from "@/components/brand";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  PIPELINE_PERIODS,
  useCurrentUser,
  type BoardKind,
  type CustomerMilestone,
  type MilestoneCode,
  type PeriodDays,
  type PipelineColumn,
  type PipelineScope,
} from "@/data";
import { cn } from "@/lib/utils";
import {
  conversionGlowStyle,
  conversionSeverity,
  rankHotspots,
  useBoardStepConversions,
  type ConversionFocus,
  type RankedHotspotItem,
} from "./stepConversions";

export interface HotspotsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  board: BoardKind;
  scope: PipelineScope;
  periodDays: PeriodDays;
  onPeriodChange: (days: PeriodDays) => void;
  columns: readonly PipelineColumn<string>[];
  initialFocus?: ConversionFocus | null;
}

const PERIOD_LABEL: Record<PeriodDays, string> = {
  30: "30 days",
  90: "90 days",
  180: "6 months",
  365: "12 months",
};

interface PersonContribution {
  id: string;
  name: string;
  isMine: boolean;
  shared: boolean;
  fromCount: number;
  toCount: number;
  rate: number | null;
  display: string;
  severity: number;
}

function focusKeyOf(focus: ConversionFocus | null | undefined): string {
  if (!focus) return "";
  return focus.kind === "milestone" ? `milestone:${focus.key}` : `column:${focus.columnId}`;
}

export function HotspotsDialog({
  open,
  onOpenChange,
  board,
  scope,
  periodDays,
  onPeriodChange,
  columns,
  initialFocus = null,
}: HotspotsDialogProps) {
  const me = useCurrentUser();
  const initialKey = focusKeyOf(initialFocus);
  const [navState, setNavState] = useState<{
    sourceKey: string;
    focus: ConversionFocus | null;
  }>({
    sourceKey: initialKey,
    focus: initialFocus,
  });

  const activeFocus = navState.sourceKey === initialKey ? navState.focus : initialFocus;

  const setActiveFocus = (next: ConversionFocus | null) => {
    setNavState({ sourceKey: initialKey, focus: next });
  };

  const { steps, columnConversions, recruiting, customer } = useBoardStepConversions(
    board,
    scope,
    periodDays,
    columns,
  );

  const ranked = useMemo(() => rankHotspots(steps, columnConversions), [steps, columnConversions]);

  const focusedItem = useMemo<RankedHotspotItem | null>(() => {
    if (!activeFocus) return null;
    if (activeFocus.kind === "milestone") {
      const hit = ranked.find(
        (item) =>
          item.kind === "milestone" &&
          item.focus.kind === "milestone" &&
          item.focus.key === activeFocus.key,
      );
      if (hit) return hit;
      const step = steps.find((s) => s.key === activeFocus.key);
      if (!step) return null;
      return {
        id: `milestone:${step.key}`,
        focus: { kind: "milestone", key: step.key },
        kind: "milestone",
        fromId: step.fromKey,
        toId: step.toKey,
        fromLabel: step.fromLabel,
        toLabel: step.toLabel,
        fromCount: step.fromCount,
        toCount: step.toCount,
        rate: step.rate,
        display: step.display,
        ideal: step.ideal,
        gapBelowTarget: step.rate !== null && step.ideal !== null ? step.ideal - step.rate : null,
        tone: step.tone,
        severity: step.severity,
      };
    }
    const hit = ranked.find(
      (item) =>
        item.kind === "column" &&
        item.focus.kind === "column" &&
        item.focus.columnId === activeFocus.columnId,
    );
    if (hit) return hit;
    const col = columnConversions.get(activeFocus.columnId);
    if (!col) return null;
    return {
      id: `column:${col.columnId}`,
      focus: { kind: "column", columnId: col.columnId },
      kind: "column",
      fromId: col.fromColumnId,
      toId: col.columnId,
      fromLabel: col.fromLabel,
      toLabel: col.toLabel,
      fromCount: col.fromCount,
      toCount: col.toCount,
      rate: col.rate,
      display: col.display,
      ideal: col.ideal,
      gapBelowTarget: col.rate !== null && col.ideal !== null ? col.ideal - col.rate : null,
      tone: col.tone,
      severity: col.severity,
    };
  }, [activeFocus, ranked, steps, columnConversions]);

  // Intermediate column steps inside a milestone segment (e.g. Contact -> Shared Story -> Opened -> First meeting).
  const segmentSteps = useMemo(() => {
    if (!focusedItem || focusedItem.kind !== "milestone") return [];
    const progress = columns.filter((c) => c.kind !== "fixed");
    const startIdx = progress.findIndex((c) => c.id === focusedItem.fromId);
    const endIdx = progress.findIndex((c) => c.id === focusedItem.toId);
    if (startIdx < 0 || endIdx <= startIdx + 1) return [];
    const out = [];
    for (let i = startIdx + 1; i <= endIdx; i += 1) {
      const conv = columnConversions.get(progress[i].id);
      if (conv) out.push(conv);
    }
    return out;
  }, [focusedItem, columns, columnConversions]);

  const contributions = useMemo<PersonContribution[]>(() => {
    if (!focusedItem) return [];
    const ideal = focusedItem.ideal;

    const build = (
      id: string,
      name: string,
      shared: boolean,
      fromCount: number,
      toCount: number,
    ): PersonContribution => {
      const rate = fromCount > 0 ? Math.min(100, Math.round((toCount / fromCount) * 100)) : null;
      return {
        id,
        name,
        isMine: id === me.personId,
        shared,
        fromCount,
        toCount,
        rate,
        display: rate === null ? "\u2013" : `${rate}%`,
        severity: conversionSeverity(rate, ideal),
      };
    };

    const list: PersonContribution[] = [];
    if (board === "recruiting") {
      const allRows =
        focusedItem.kind === "milestone"
          ? [...(recruiting?.rows ?? []), ...(recruiting?.sharedRows ?? [])]
          : (recruiting?.rows ?? []);
      for (const r of allRows) {
        const fromCount =
          focusedItem.kind === "milestone"
            ? (r.counts[focusedItem.fromId as MilestoneCode] ?? 0)
            : (r.columnCounts?.[focusedItem.fromId] ?? 0);
        const toCount =
          focusedItem.kind === "milestone"
            ? (r.counts[focusedItem.toId as MilestoneCode] ?? 0)
            : (r.columnCounts?.[focusedItem.toId] ?? 0);
        if (fromCount === 0 && toCount === 0 && r.personId !== me.personId) continue;
        list.push(build(r.personId, r.name, r.shared, fromCount, toCount));
      }
    } else {
      const allRows =
        focusedItem.kind === "milestone"
          ? [...(customer?.rows ?? []), ...(customer?.sharedRows ?? [])]
          : (customer?.rows ?? []);
      for (const r of allRows) {
        const fromCount =
          focusedItem.kind === "milestone"
            ? (r.counts[focusedItem.fromId as CustomerMilestone] ?? 0)
            : (r.columnCounts?.[focusedItem.fromId] ?? 0);
        const toCount =
          focusedItem.kind === "milestone"
            ? (r.counts[focusedItem.toId as CustomerMilestone] ?? 0)
            : (r.columnCounts?.[focusedItem.toId] ?? 0);
        if (fromCount === 0 && toCount === 0 && r.personId !== me.personId) continue;
        list.push(build(r.personId, r.name, Boolean(r.shared), fromCount, toCount));
      }
    }

    // Sort people with activity by lowest conversion first (highest coaching priority), then highest volume.
    return list.sort((a, b) => {
      const aHas = a.fromCount > 0 ? 0 : 1;
      const bHas = b.fromCount > 0 ? 0 : 1;
      if (aHas !== bHas) return aHas - bHas;
      if (a.rate !== null && b.rate !== null && a.rate !== b.rate) return a.rate - b.rate;
      if (b.fromCount !== a.fromCount) return b.fromCount - a.fromCount;
      return Number(b.isMine) - Number(a.isMine);
    });
  }, [focusedItem, board, recruiting, customer, me.personId]);

  const boardName = board === "customer" ? "Customer" : "Recruiting";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          {focusedItem ? (
            <>
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setActiveFocus(null)}
                  className="-ml-2 h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
                >
                  <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
                  All hotspots
                </Button>
              </div>
              <DialogTitle className="flex flex-wrap items-center gap-2">
                <span>
                  {focusedItem.fromLabel} → {focusedItem.toLabel}
                </span>
                <span className="rounded-full bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                  {focusedItem.kind === "milestone" ? "Milestone" : "Step"}
                </span>
              </DialogTitle>
              <DialogDescription className="sr-only">
                Conversion breakdown and per-person contribution
              </DialogDescription>
            </>
          ) : (
            <>
              <DialogTitle className="flex items-center gap-2">
                <Flame className="h-4 w-4 text-primary" aria-hidden="true" />
                <span>{boardName} hotspots</span>
              </DialogTitle>
              <DialogDescription className="sr-only">
                Conversion hotspots ranked from worst to best
              </DialogDescription>
            </>
          )}
        </DialogHeader>

        {/* Period switcher */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line-2 pb-3">
          <span className="text-xs font-medium text-muted-foreground">Timeframe</span>
          <div className="flex flex-wrap gap-1">
            {PIPELINE_PERIODS.map((p) => (
              <Button
                key={p}
                type="button"
                size="sm"
                variant={periodDays === p ? "secondary" : "ghost"}
                onClick={() => onPeriodChange(p)}
                className="h-7 px-2.5 text-xs"
              >
                {PERIOD_LABEL[p]}
              </Button>
            ))}
          </div>
        </div>

        {focusedItem ? (
          <BreakdownView
            item={focusedItem}
            segmentSteps={segmentSteps}
            contributions={contributions}
            periodLabel={PERIOD_LABEL[periodDays]}
            onSelectColumn={(columnId) => setActiveFocus({ kind: "column", columnId })}
          />
        ) : (
          <HotspotsRankedList items={ranked} onSelect={(focus) => setActiveFocus(focus)} />
        )}
      </DialogContent>
    </Dialog>
  );
}

function targetDeltaText(item: Pick<RankedHotspotItem, "rate" | "ideal" | "gapBelowTarget">) {
  if (item.ideal == null) return "No target set";
  if (item.rate == null) return `Target ${item.ideal}%`;
  const gap = item.gapBelowTarget ?? item.ideal - item.rate;
  if (gap <= 0) return `Target ${item.ideal}% · On target`;
  return `Target ${item.ideal}% · ${gap} pts below`;
}

function HotspotsRankedList({
  items,
  onSelect,
}: {
  items: readonly RankedHotspotItem[];
  onSelect: (focus: ConversionFocus) => void;
}) {
  if (items.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-line p-6 text-center text-xs text-muted-foreground">
        No conversion steps available yet for this board.
      </p>
    );
  }

  return (
    <ol className="grid gap-2" aria-label="Hotspots ranked worst to best">
      {items.map((item, idx) => {
        const hasGlow = item.severity > 0;
        const glowStyle = hasGlow ? conversionGlowStyle(item.severity) : undefined;
        return (
          <li key={item.id}>
            <button
              type="button"
              onClick={() => onSelect(item.focus)}
              data-hotspot-id={item.id}
              data-conversion-severity={item.severity}
              style={glowStyle}
              className={cn(
                "group flex w-full items-center gap-3 rounded-xl border bg-surface px-3.5 py-2.5 text-left transition-[border-color,box-shadow,background-color] hover:bg-surface-2/60 focus-visible:outline-2 focus-visible:outline-ring",
                hasGlow ? "border-[1.5px] conversion-glow-col" : "border-line",
              )}
            >
              <span className="w-5 shrink-0 text-center text-xs font-semibold tabular-nums text-muted-foreground">
                {idx + 1}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5 text-[13px] font-semibold text-foreground">
                  <span className="truncate">{item.fromLabel}</span>
                  <ArrowRight
                    className="h-3 w-3 shrink-0 text-muted-foreground"
                    aria-hidden="true"
                  />
                  <span className="truncate">{item.toLabel}</span>
                  <span className="rounded-full bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
                    {item.kind === "milestone" ? "Milestone" : "Step"}
                  </span>
                </div>
                <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-muted-foreground tabular-nums">
                  <span>
                    {item.fromCount} → {item.toCount}
                  </span>
                  <span>·</span>
                  <span>{targetDeltaText(item)}</span>
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <span
                  style={glowStyle}
                  className={cn(
                    "text-base font-bold tabular-nums",
                    hasGlow ? "conversion-pct-tinted" : "text-foreground",
                  )}
                >
                  {item.display}
                </span>
                <ChevronRight
                  className="h-4 w-4 text-muted-foreground transition-transform group-hover:translate-x-0.5"
                  aria-hidden="true"
                />
              </div>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

function BreakdownView({
  item,
  segmentSteps,
  contributions,
  periodLabel,
  onSelectColumn,
}: {
  item: RankedHotspotItem;
  segmentSteps: readonly {
    columnId: string;
    fromLabel: string;
    toLabel: string;
    fromCount: number;
    toCount: number;
    display: string;
    severity: number;
  }[];
  contributions: readonly PersonContribution[];
  periodLabel: string;
  onSelectColumn: (columnId: string) => void;
}) {
  const hasGlow = item.severity > 0;
  const glowStyle = hasGlow ? conversionGlowStyle(item.severity) : undefined;
  const rawPct =
    item.fromCount > 0 ? Math.min(100, Math.round((item.toCount / item.fromCount) * 100)) : 0;

  return (
    <div className="flex flex-col gap-4">
      {/* Conversion summary */}
      <section
        aria-label="Conversion summary"
        style={glowStyle}
        className={cn(
          "flex flex-col gap-2.5 rounded-xl border bg-surface p-3.5",
          hasGlow ? "border-[1.5px] conversion-glow-col" : "border-line",
        )}
      >
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <div className="flex items-baseline gap-2.5">
            <span
              style={glowStyle}
              className={cn(
                "text-2xl font-bold tabular-nums tracking-tight",
                hasGlow ? "conversion-pct-tinted" : "text-foreground",
              )}
            >
              {item.display}
            </span>
            <span className="text-xs text-muted-foreground">{targetDeltaText(item)}</span>
          </div>
          <span className="text-xs tabular-nums text-muted-foreground">Last {periodLabel}</span>
        </div>

        {/* Visual bar with target marker + previous -> next counts */}
        <div className="flex flex-col gap-1.5">
          <div className="relative h-2 w-full overflow-hidden rounded-full bg-surface-2">
            <div
              className="h-full rounded-full bg-primary transition-all"
              style={{ width: `${rawPct}%` }}
            />
            {item.ideal != null ? (
              <div
                title={`Target ${item.ideal}%`}
                className="absolute inset-y-0 w-0.5 bg-foreground/70"
                style={{ left: `${Math.min(100, item.ideal)}%` }}
              />
            ) : null}
          </div>
          <div className="flex items-baseline justify-between gap-3 text-xs">
            <span className="flex min-w-0 items-baseline gap-1.5">
              <strong className="font-semibold tabular-nums text-foreground">
                {item.fromCount}
              </strong>
              <span className="truncate text-muted-foreground">{item.fromLabel}</span>
            </span>
            <span className="flex min-w-0 items-baseline justify-end gap-1.5 text-right">
              <span className="truncate text-muted-foreground">{item.toLabel}</span>
              <strong className="font-semibold tabular-nums text-foreground">{item.toCount}</strong>
            </span>
          </div>
        </div>

        {/* Intermediate steps inside a milestone segment */}
        {segmentSteps.length > 0 ? (
          <div className="flex flex-col gap-1.5 border-t border-line-2 pt-2.5">
            <span className="text-[11px] font-medium text-muted-foreground">
              Steps inside this milestone
            </span>
            <div className="flex flex-wrap gap-1.5">
              {segmentSteps.map((s) => {
                const sGlow = s.severity > 0 ? conversionGlowStyle(s.severity) : undefined;
                return (
                  <button
                    key={s.columnId}
                    type="button"
                    onClick={() => onSelectColumn(s.columnId)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface-2/60 px-2 py-1 text-[11.5px] transition-colors hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-ring"
                  >
                    <span className="text-muted-foreground">{s.toLabel}</span>
                    <span
                      style={sGlow}
                      className={cn(
                        "font-bold tabular-nums",
                        sGlow ? "conversion-pct-tinted" : "text-foreground",
                      )}
                    >
                      {s.display}
                    </span>
                    <span className="text-[10.5px] tabular-nums text-muted-foreground">
                      ({s.toCount}/{s.fromCount})
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        ) : null}
      </section>

      {/* Per-person contribution */}
      <section aria-label="Each person's contribution" className="flex flex-col gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
          Each person’s contribution
        </h3>

        {contributions.length === 0 ? (
          <p className="rounded-lg border border-dashed border-line p-4 text-center text-xs text-muted-foreground">
            No individual activity recorded here in the last {periodLabel}.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-line">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-line bg-surface-2/60 text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 font-medium">Person</th>
                  <th className="px-2.5 py-2 text-right font-medium tabular-nums">
                    {item.fromLabel}
                  </th>
                  <th className="px-2.5 py-2 text-right font-medium tabular-nums">
                    {item.toLabel}
                  </th>
                  <th className="px-3 py-2 text-right font-medium">Rate</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line-2">
                {contributions.map((row) => {
                  const rowGlow = row.severity > 0 ? conversionGlowStyle(row.severity) : undefined;
                  return (
                    <tr key={row.id} className="bg-surface">
                      <td className="px-3 py-2 font-medium text-foreground">
                        <Sensitive kind="name">{row.name}</Sensitive>
                        {row.isMine ? (
                          <span className="ml-1.5 text-[10px] text-muted-foreground">(you)</span>
                        ) : null}
                        {row.shared ? (
                          <span className="ml-1.5 rounded bg-surface-2 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                            Shared
                          </span>
                        ) : null}
                      </td>
                      <td className="px-2.5 py-2 text-right tabular-nums text-muted-foreground">
                        {row.fromCount}
                      </td>
                      <td className="px-2.5 py-2 text-right tabular-nums text-muted-foreground">
                        {row.toCount}
                      </td>
                      <td
                        style={rowGlow}
                        className={cn(
                          "px-3 py-2 text-right font-semibold tabular-nums",
                          rowGlow ? "conversion-pct-tinted" : "text-foreground",
                        )}
                      >
                        {row.display}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

import { useMemo, type CSSProperties } from "react";
import {
  CUSTOMER_MILESTONES,
  DEFAULT_CUSTOMER_TARGETS,
  DEFAULT_TARGETS,
  MILESTONES,
  MIN_SAMPLE,
  useCustomerFunnel,
  usePipelineConversions,
  useStageNames,
  useTeamSettings,
  type BoardKind,
  type CustomerMilestone,
  type MilestoneCode,
  type PeriodDays,
  type PipelineColumn,
  type PipelineScope,
  type StepTargets,
} from "@/data";

export { DEFAULT_CUSTOMER_TARGETS };

export type ConversionOutlineTone = "ideal" | "warn" | "bad" | "none";

/**
 * Grades a conversion rate against its ideal target:
 *  - rate >= ideal             -> "ideal" (no glow)
 *  - rate <= ideal / 2         -> "bad"   (full red glow)
 *  - ideal / 2 < rate < ideal  -> "warn"  (smooth yellow -> warm red glow)
 *  - null rate or no target    -> "none"
 */
export function conversionOutlineTone(
  rate: number | null,
  ideal: number | null,
): ConversionOutlineTone {
  if (rate === null || ideal === null || !Number.isFinite(ideal) || ideal <= 0) return "none";
  if (rate >= ideal) return "ideal";
  if (rate <= ideal / 2) return "bad";
  return "warn";
}

/**
 * Continuous deficit severity in [0, 1] driving the smooth
 * nothing -> yellow -> warm red -> red gradient glow:
 *  - 0   at or above ideal target (or missing rate/target)
 *  - 0..1 ramps smoothly as rate drops from ideal toward ideal / 2
 *  - 1   at or below half the ideal target
 */
export function conversionSeverity(rate: number | null, ideal: number | null): number {
  if (rate === null || ideal === null || !Number.isFinite(ideal) || ideal <= 0) return 0;
  if (rate >= ideal) return 0;
  const raw = (ideal - rate) / (ideal * 0.5);
  return Math.round(Math.min(1, Math.max(0, raw)) * 100) / 100;
}

/**
 * Computes CSS custom properties (no raw colors) for `.conversion-glow-*` and
 * `.conversion-pct-tinted`. Returns undefined when severity <= 0 (no glow).
 */
export function conversionGlowStyle(severity: number): CSSProperties | undefined {
  if (!Number.isFinite(severity) || severity <= 0) return undefined;
  const s = Math.min(1, Math.max(0, severity));
  // Slight ease keeps low-deficit states clearly yellow before shifting through warm red to red.
  const redPct = Math.round(Math.pow(s, 1.15) * 100);
  const borderPct = Math.round(42 + s * 56);
  const ringPct = Math.round(10 + s * 22);
  const glowPct = Math.round(16 + s * 40);
  const textPct = Math.round(52 + s * 48);
  return {
    "--conv-red": `${redPct}%`,
    "--conv-border-pct": `${borderPct}%`,
    "--conv-ring-pct": `${ringPct}%`,
    "--conv-glow-pct": `${glowPct}%`,
    "--conv-text-pct": `${textPct}%`,
  } as CSSProperties;
}

export interface StepConversion {
  key: string;
  fromKey: string;
  toKey: string;
  fromLabel: string;
  toLabel: string;
  fromCount: number;
  toCount: number;
  rate: number | null;
  display: string;
  ideal: number | null;
  tone: ConversionOutlineTone;
  severity: number;
}

export interface ColumnConversion {
  columnId: string;
  fromColumnId: string;
  fromLabel: string;
  toLabel: string;
  fromCount: number;
  toCount: number;
  rate: number | null;
  display: string;
  ideal: number | null;
  tone: ConversionOutlineTone;
  severity: number;
}

/** Identifies which milestone or column conversion breakdown is open. */
export type ConversionFocus =
  { kind: "milestone"; key: string } | { kind: "column"; columnId: string };

/** One entry in the Hotspots list, ranked from worst area for improvement to best. */
export interface RankedHotspotItem {
  id: string;
  focus: ConversionFocus;
  kind: "milestone" | "column";
  fromId: string;
  toId: string;
  fromLabel: string;
  toLabel: string;
  fromCount: number;
  toCount: number;
  rate: number | null;
  display: string;
  ideal: number | null;
  /** Positive when below target (`ideal - rate`), negative when beating target, null when unmeasurable. */
  gapBelowTarget: number | null;
  tone: ConversionOutlineTone;
  severity: number;
}

/**
 * Combines milestone and column conversions (deduplicating direct milestone-to-milestone
 * column hops that already appear as a milestone entry) and ranks them from worst
 * area for improvement to best:
 *  1. Measurable rates before unmeasurable ("–")
 *  2. Highest deficit severity (red -> warm red -> yellow -> healthy)
 *  3. Largest point gap below target (`ideal - rate`)
 *  4. Lowest raw conversion rate
 *  5. Largest denominator (`fromCount`)
 */
export function rankHotspots(
  steps: readonly StepConversion[],
  columnConversions: ReadonlyMap<string, ColumnConversion>,
): RankedHotspotItem[] {
  const milestonePairs = new Set(steps.map((s) => `${s.fromKey}->${s.toKey}`));
  const items: RankedHotspotItem[] = [];

  for (const s of steps) {
    const gapBelowTarget = s.rate !== null && s.ideal !== null ? s.ideal - s.rate : null;
    items.push({
      id: `milestone:${s.key}`,
      focus: { kind: "milestone", key: s.key },
      kind: "milestone",
      fromId: s.fromKey,
      toId: s.toKey,
      fromLabel: s.fromLabel,
      toLabel: s.toLabel,
      fromCount: s.fromCount,
      toCount: s.toCount,
      rate: s.rate,
      display: s.display,
      ideal: s.ideal,
      gapBelowTarget,
      tone: s.tone,
      severity: s.severity,
    });
  }

  for (const c of columnConversions.values()) {
    if (milestonePairs.has(`${c.fromColumnId}->${c.columnId}`)) continue;
    const gapBelowTarget = c.rate !== null && c.ideal !== null ? c.ideal - c.rate : null;
    items.push({
      id: `column:${c.columnId}`,
      focus: { kind: "column", columnId: c.columnId },
      kind: "column",
      fromId: c.fromColumnId,
      toId: c.columnId,
      fromLabel: c.fromLabel,
      toLabel: c.toLabel,
      fromCount: c.fromCount,
      toCount: c.toCount,
      rate: c.rate,
      display: c.display,
      ideal: c.ideal,
      gapBelowTarget,
      tone: c.tone,
      severity: c.severity,
    });
  }

  return items.sort((a, b) => {
    const aMeas = a.rate !== null ? 0 : 1;
    const bMeas = b.rate !== null ? 0 : 1;
    if (aMeas !== bMeas) return aMeas - bMeas;
    if (b.severity !== a.severity) return b.severity - a.severity;
    const aGap = a.gapBelowTarget ?? -999;
    const bGap = b.gapBelowTarget ?? -999;
    if (bGap !== aGap) return bGap - aGap;
    const aRate = a.rate ?? 101;
    const bRate = b.rate ?? 101;
    if (aRate !== bRate) return aRate - bRate;
    return b.fromCount - a.fromCount;
  });
}

/**
 * Formats milestone-to-milestone conversion percentage, returning en-dash ("–")
 * strictly whenever the denominator sample is below MIN_SAMPLE (10).
 */
export function formatConversionRate(
  fromCount: number,
  toCount: number,
): { rate: number | null; display: string } {
  if (!Number.isFinite(fromCount) || fromCount < MIN_SAMPLE) {
    return { rate: null, display: "\u2013" };
  }
  const rate = Math.min(100, Math.round((toCount / fromCount) * 100));
  return { rate, display: `${rate}%` };
}

/**
 * Auto-derived per-column ideal targets from milestone targets:
 * distributes each milestone target evenly across hops in its segment.
 */
export function defaultColumnTargetsForBoard(
  columns: readonly PipelineColumn<string>[],
  milestoneTargets: Readonly<Record<string, number>>,
): Map<string, number> {
  const out = new Map<string, number>();
  const progress = columns.filter((c) => c.kind !== "fixed");
  if (progress.length < 2) return out;

  const milestoneIndices: { idx: number; id: string }[] = [];
  for (let i = 0; i < progress.length; i += 1) {
    if (progress[i].kind === "milestone") {
      milestoneIndices.push({ idx: i, id: progress[i].id });
    }
  }

  for (let m = 0; m < milestoneIndices.length - 1; m += 1) {
    const start = milestoneIndices[m].idx;
    const end = milestoneIndices[m + 1].idx;
    const target = milestoneTargets[milestoneIndices[m + 1].id];
    if (!Number.isFinite(target) || target <= 0) continue;
    const hops = end - start;
    const perHop = hops <= 1 ? target : Math.round(Math.pow(target / 100, 1 / hops) * 100);
    for (let i = start + 1; i <= end; i += 1) {
      out.set(progress[i].id, perHop);
    }
  }
  return out;
}

/**
 * Computes column-to-column conversions for every progress column after the first.
 * Shows the exact rounded percentage whenever the previous column has at least 1
 * person (e.g., 2 of 5 -> 40%), and grades it against the step's custom target
 * override (when set) or the auto-derived segment target.
 */
export function computeColumnConversions(
  columns: readonly PipelineColumn<string>[],
  columnCounts: Readonly<Record<string, number>> | null | undefined,
  milestoneTargets: Readonly<Record<string, number>>,
  stepTargetOverrides?: Readonly<StepTargets>,
): Map<string, ColumnConversion> {
  const out = new Map<string, ColumnConversion>();
  if (!columnCounts) return out;
  const progress = columns.filter((c) => c.kind !== "fixed");
  if (progress.length < 2) return out;

  const defaultIdeals = defaultColumnTargetsForBoard(columns, milestoneTargets);

  for (let i = 1; i < progress.length; i += 1) {
    const prev = progress[i - 1];
    const curr = progress[i];
    const fromCount = columnCounts[prev.id] ?? 0;
    const toCount = columnCounts[curr.id] ?? 0;
    const rate = fromCount > 0 ? Math.min(100, Math.round((toCount / fromCount) * 100)) : null;
    const display = rate === null ? "\u2013" : `${rate}%`;
    const override = stepTargetOverrides?.[curr.id];
    const ideal =
      override != null && Number.isFinite(override) && override > 0
        ? override
        : (defaultIdeals.get(curr.id) ?? null);
    out.set(curr.id, {
      columnId: curr.id,
      fromColumnId: prev.id,
      fromLabel: prev.label,
      toLabel: curr.label,
      fromCount,
      toCount,
      rate,
      display,
      ideal,
      tone: conversionOutlineTone(rate, ideal),
      severity: conversionSeverity(rate, ideal),
    });
  }
  return out;
}

export function useBoardStepConversions(
  board: BoardKind,
  scope: PipelineScope,
  periodDays: PeriodDays = 90,
  columns: readonly PipelineColumn<string>[] = [],
) {
  const recruiting = usePipelineConversions(scope, periodDays);
  const customer = useCustomerFunnel(scope, periodDays);
  const teamSettings = useTeamSettings(scope);
  const recruitingNames = useStageNames("recruiting");
  const customerNames = useStageNames("customer");

  return useMemo(() => {
    const names = board === "recruiting" ? recruitingNames : customerNames;
    const keys: readonly string[] = board === "recruiting" ? MILESTONES : CUSTOMER_MILESTONES;

    const getCount = (key: string): number => {
      if (board === "recruiting") {
        return recruiting?.counts[key as MilestoneCode] ?? 0;
      }
      return customer?.counts[key as CustomerMilestone] ?? 0;
    };

    const recruitingTargets = teamSettings?.targets ?? recruiting?.targets ?? DEFAULT_TARGETS;
    const customerTargets = teamSettings?.customerTargets ?? DEFAULT_CUSTOMER_TARGETS;
    const milestoneTargets: Record<string, number> =
      board === "recruiting"
        ? {
            first_meeting: recruitingTargets.contactToMeeting,
            first_plan: recruitingTargets.meetingToPlan,
            registered: recruitingTargets.planToRegistered,
          }
        : {
            first_meeting: customerTargets.contactToMeeting,
            first_sale: customerTargets.meetingToSale,
            on_ditto: customerTargets.saleToDitto,
          };

    const steps: StepConversion[] = [];
    for (let i = 0; i < keys.length - 1; i += 1) {
      const fromKey = keys[i];
      const toKey = keys[i + 1];
      const fromLabel = names.name(fromKey);
      const toLabel = names.name(toKey);
      const fromCount = getCount(fromKey);
      const toCount = getCount(toKey);
      const { rate, display } = formatConversionRate(fromCount, toCount);
      const ideal = milestoneTargets[toKey] ?? null;
      steps.push({
        key: `${fromKey}->${toKey}`,
        fromKey,
        toKey,
        fromLabel,
        toLabel,
        fromCount,
        toCount,
        rate,
        display,
        ideal,
        tone: conversionOutlineTone(rate, ideal),
        severity: conversionSeverity(rate, ideal),
      });
    }

    const columnCounts = board === "recruiting" ? recruiting?.columnCounts : customer?.columnCounts;
    const columnConversions = computeColumnConversions(
      columns,
      columnCounts,
      milestoneTargets,
      teamSettings?.stepTargets,
    );

    return {
      steps,
      columnConversions,
      recruiting,
      customer,
      names,
      keys,
    };
  }, [board, columns, recruiting, customer, teamSettings, recruitingNames, customerNames]);
}

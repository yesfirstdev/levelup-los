import type { ListTier } from "@/stores/peopleStore";
import { cn } from "@/lib/utils";

export const LIST_TIERS: readonly ListTier[] = ["A", "B", "C"];

export const LIST_TIER_LABEL: Record<ListTier, string> = {
  A: "A · Know well",
  B: "B · Know of",
  C: "C · Marketplace",
};

export const LIST_TIER_HINT: Record<ListTier, string> = {
  A: "Friends, family, close circle",
  B: "Acquaintances, coworkers, casual contacts",
  C: "Yet to know, marketplace, cold outreach",
};

const BADGE_CLASS: Record<ListTier, string> = {
  A: "border border-primary/25 bg-primary-soft text-primary-ink",
  B: "border border-line bg-surface-2 text-foreground",
  C: "border border-dashed border-line bg-transparent text-muted-foreground",
};

const PICKER_ON: Record<ListTier, string> = {
  A: "border-primary bg-primary-soft text-primary-ink",
  B: "border-foreground/40 bg-surface-2 text-foreground",
  C: "border-dashed border-muted-foreground bg-surface-2 text-muted-foreground",
};

/**
 * A / B / C connection closeness badge (distinct from Hot / Warm / Cold heat
 * ratings). Nothing rendered when `tier` is unset.
 */
export function TierBadge({
  tier,
  verbose = false,
  size = "sm",
  className,
}: {
  tier: ListTier | null | undefined;
  /** Show full "A · Know well" text instead of compact "A". */
  verbose?: boolean;
  size?: "xs" | "sm";
  className?: string;
}) {
  if (!tier) return null;
  return (
    <span
      title={LIST_TIER_LABEL[tier]}
      aria-label={LIST_TIER_LABEL[tier]}
      className={cn(
        "inline-flex shrink-0 items-center justify-center rounded-md font-extrabold leading-none",
        size === "xs" ? "min-w-4 px-1 py-0.5 text-[10px]" : "min-w-5 px-1.5 py-0.5 text-[11px]",
        BADGE_CLASS[tier],
        className,
      )}
    >
      {verbose ? LIST_TIER_LABEL[tier] : tier}
    </span>
  );
}

/**
 * A / B / C connection closeness picker. Pass `allowClear` to let tapping the
 * active option clear it back to null.
 */
export function TierPicker({
  value,
  onChange,
  label = "How well do you know them?",
  allowClear = false,
  className,
}: {
  value: ListTier | null | undefined;
  onChange: (tier: ListTier | null) => void;
  label?: string;
  allowClear?: boolean;
  className?: string;
}) {
  return (
    <div role="group" aria-label={label} className={cn("flex gap-1.5", className)}>
      {LIST_TIERS.map((tier) => {
        const on = value === tier;
        return (
          <button
            key={tier}
            type="button"
            aria-pressed={on}
            title={LIST_TIER_HINT[tier]}
            onClick={() => onChange(on && allowClear ? null : tier)}
            className={cn(
              "inline-flex min-w-0 flex-1 items-center justify-center gap-1 rounded-lg border px-2 py-1.5 text-[12px] font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-ring",
              on ? PICKER_ON[tier] : "border-line text-muted-foreground hover:bg-surface-2",
            )}
          >
            {LIST_TIER_LABEL[tier]}
          </button>
        );
      })}
    </div>
  );
}

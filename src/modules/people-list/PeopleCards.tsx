import { useRef, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { Check, ChevronRight, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import { PersonAvatar, RatingChip, Sensitive, TierBadge, ToneChip } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { toastWithUndo } from "@/components/log/quickLog";
import { restoreContact } from "@/data";
import { cn } from "@/lib/utils";
import { ContactText, FlagChips, RowStageChip } from "./cells";
import { fmtUsd, type PersonRow } from "./model";

function metaLine(r: PersonRow, viewerId: string): ReactNode {
  const p = r.person;
  if (r.segment === "contacts") {
    return (
      <>
        {r.customerStatus.label} · {r.recruitingStatus.label} · LTV {fmtUsd(r.spend.ltv)} (
        {r.spend.monthlyAvgSpend > 0 ? `${fmtUsd(r.spend.monthlyAvgSpend)}/mo` : "$0/mo"})
      </>
    );
  }
  const place = p.location ? <Sensitive kind="address">{p.location}</Sensitive> : null;
  if (r.isSelf) return place ? <>{place} · This is you</> : "This is you";
  const up =
    r.upline && r.upline.id !== viewerId ? (
      <Sensitive kind="name">{r.upline.name}</Sensitive>
    ) : null;
  if (!up && !place) return r.upline ? null : "No sponsor";
  return (
    <>
      {up && <>Under {up}</>}
      {up && place && " · "}
      {place}
    </>
  );
}

const LONG_PRESS_MS = 500;

function useLongPress(onLongPress: ((id: string) => void) | undefined) {
  const timer = useRef<number | null>(null);
  const start = useRef<{ x: number; y: number } | null>(null);
  const fired = useRef(0);
  const cancel = () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
    start.current = null;
  };
  const swallowClick = (e: React.MouseEvent) => {
    if (!fired.current) return;
    const recent = Date.now() - fired.current < 1500;
    fired.current = 0;
    if (!recent) return;
    e.preventDefault();
    e.stopPropagation();
  };
  const bind = (id: string) =>
    onLongPress
      ? {
          onPointerDown: (e: React.PointerEvent) => {
            if (e.button !== 0) return;
            fired.current = 0;
            start.current = { x: e.clientX, y: e.clientY };
            timer.current = window.setTimeout(() => {
              fired.current = Date.now();
              timer.current = null;
              navigator.vibrate?.(15);
              onLongPress(id);
            }, LONG_PRESS_MS);
          },
          onPointerMove: (e: React.PointerEvent) => {
            const s = start.current;
            if (s && Math.hypot(e.clientX - s.x, e.clientY - s.y) > 8) cancel();
          },
          onPointerUp: cancel,
          onPointerCancel: cancel,
          onPointerLeave: cancel,
          onContextMenu: (e: React.MouseEvent) => {
            if (fired.current || timer.current !== null) e.preventDefault();
          },
        }
      : {};
  return { bind, swallowClick };
}

export function PeopleCards({
  rows,
  viewerId,
  selecting,
  selected,
  onToggle,
  onLongPress,
}: {
  rows: PersonRow[];
  viewerId: string;
  selecting: boolean;
  selected: Set<string>;
  onToggle: (id: string) => void;
  onLongPress?: (id: string) => void;
}) {
  const { bind, swallowClick } = useLongPress(selecting ? undefined : onLongPress);
  return (
    <ul
      className="glass divide-y divide-line overflow-hidden rounded-card border border-line bg-surface"
      onClickCapture={swallowClick}
    >
      {rows.map((r) => {
        const p = r.person;
        const on = selected.has(p.id);
        const canSelect = selecting && !r.isSelf;
        const inner = (
          <>
            {canSelect ? (
              <span
                className={cn(
                  "grid size-8 shrink-0 place-items-center rounded-full border-2 transition-colors",
                  on ? "border-primary bg-primary text-primary-foreground" : "border-track",
                )}
              >
                {on && <Check className="size-4" strokeWidth={3} />}
              </span>
            ) : (
              <PersonAvatar name={p.name} stage={r.stage} />
            )}
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="truncate text-sm font-semibold">
                  <Sensitive kind="name">{p.name}</Sensitive>
                </span>
                {r.segment === "team" && <RowStageChip row={r} />}
                {r.segment === "contacts" && <TierBadge tier={r.listTier} size="xs" />}
                {r.segment === "contacts" && <RatingChip rating={r.rating} size="xs" />}
                {r.archived && <ToneChip tone="neutral">Archived</ToneChip>}
              </div>
              <p className="mt-0.5 truncate text-xs text-muted-foreground">
                {metaLine(r, viewerId)}
              </p>
              {r.segment === "team" && <FlagChips row={r} className="mt-1.5" />}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {!selecting && r.archived && r.canArchive ? (
                <Button
                  type="button"
                  size="sm"
                  variant="soft"
                  aria-label={`Restore ${p.name}`}
                  onClick={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    const res = restoreContact(p.id);
                    if (res.ok) {
                      toastWithUndo(`${p.name} restored`, res.undo, {
                        undoneMessage: `${p.name} archived again`,
                      });
                    } else {
                      toast.error(res.error);
                    }
                  }}
                >
                  <RotateCcw className="size-3.5" aria-hidden="true" />
                  Restore
                </Button>
              ) : (
                <>
                  <ContactText row={r} compact />
                  {!selecting && <ChevronRight className="size-4 text-faint" aria-hidden="true" />}
                </>
              )}
            </div>
          </>
        );
        const cls = cn(
          "flex w-full items-center gap-3 px-4 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-ring",
          canSelect ? "active:bg-surface-2" : "hover:bg-surface-2/60",
          canSelect && on && "bg-primary-soft/50",
        );
        return (
          <li key={p.id}>
            {selecting ? (
              <button
                type="button"
                disabled={r.isSelf}
                onClick={() => !r.isSelf && onToggle(p.id)}
                aria-pressed={r.isSelf ? undefined : on}
                aria-label={
                  r.isSelf ? `${p.name} (you)` : `${on ? "Deselect" : "Select"} ${p.name}`
                }
                className={cn(cls, r.isSelf && "opacity-50")}
              >
                {inner}
              </button>
            ) : (
              <Link
                to="/people/$id"
                params={{ id: p.id }}
                className={cn(cls, "touch-manipulation select-none")}
                {...(r.isSelf ? undefined : bind(p.id))}
              >
                {inner}
              </Link>
            )}
          </li>
        );
      })}
    </ul>
  );
}

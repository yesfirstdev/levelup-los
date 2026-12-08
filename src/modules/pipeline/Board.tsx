import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { format } from "date-fns";
import { useNavigate } from "@tanstack/react-router";
import { CalendarClock, ClockAlert, Flag, Plus, X } from "lucide-react";
import {
  PersonAvatar,
  RatingChip,
  TierBadge,
  ToneChip,
  useIsDesktop,
  Sensitive,
} from "@/components/brand";
import { cn } from "@/lib/utils";
import {
  canDropOn,
  monthName,
  monthOf,
  localDate,
  useBoardDef,
  useCardSummaries,
  useCurrentUser,
  type BoardBand,
  type CardSummary,
  type BoardCard,
  type BoardColumn,
  type BoardDef,
  type PipelineBoard,
  type PipelineColumn,
  type RegisteredCard,
} from "@/data";
import { CardSheet } from "./CardSheet";
import { conversionGlowStyle, type ColumnConversion, type StepConversion } from "./stepConversions";
import { useMoveCard } from "./useMoveCard";
import { useBoardDrag, type DragInfo } from "./useBoardDrag";
import { CardReferralLines } from "./Referrals";
import { CardMeta } from "./CardMeta";
import { useOpenCardRequest } from "./openCard";
import { ageLong, ageShort, ownCards, shortDate, stepBy } from "./format";

import { sensitive } from "@/lib/sensitive";
const SHOW = 5;

const HEAT_RANK: Record<string, number> = { hot: 0, warm: 1, cold: 2 };
const HEAT_CARD_CLASS: Record<string, string> = {
  hot: "border-bad/60 bg-bad-soft/20 ring-1 ring-bad/30 shadow-xs",
  warm: "border-warn/60 bg-warn-soft/20 ring-1 ring-warn/30",
  cold: "border-info/50 bg-info-soft/20 ring-1 ring-info/25",
};

function sortByHeat(cards: BoardCard[]): BoardCard[] {
  return [...cards].sort((a, b) => {
    const ra = a.rating ? (HEAT_RANK[a.rating] ?? 3) : 3;
    const rb = b.rating ? (HEAT_RANK[b.rating] ?? 3) : 3;
    return ra - rb;
  });
}

/** The recruiting board (prospects, with the Register confirmation and the card sheet). */
export function Board({ board, month }: { board: PipelineBoard; month: string }) {
  const { move, dialog } = useMoveCard(board.columns);
  const def = useBoardDef("recruiting");
  return (
    <BoardView
      board={board as unknown as PipelineBoard<string>}
      month={month}
      def={def as BoardDef<string>}
      move={move}
      sheet={({ card, open, onOpenChange }) => (
        <CardSheet
          board="recruiting"
          card={open ? card : null}
          columnLabel={board.columns.find((c) => c.id === card?.column)?.label ?? ""}
          columns={board.columns}
          bands={def.bands}
          onClose={() => onOpenChange(false)}
          onMove={(c, to) => move(c.personId, c.name, to)}
          onTakeOffBoard={() => {}}
        />
      )}
    >
      {dialog}
    </BoardView>
  );
}

/**
 * A board (the recruiting pipeline, or the customer pipeline with the
 * customer layout; `def` is the layout with the viewer's stage names).
 */
export function BoardView({
  board,
  month,
  def,
  move,
  sheet,
  readOnly = false,
  onAddCard,
  stepConversions,
  columnConversions,
  onClickConversion,
  onClickColumnConversion,
  onOpenCard,
  children,
}: {
  board: PipelineBoard<string>;
  month: string;
  def: BoardDef<string>;
  move: (id: string, name: string, to: string) => void;
  /** Optional card details sheet (legacy callers). */
  sheet?: (p: {
    card: BoardCard | null;
    open: boolean;
    onOpenChange: (open: boolean) => void;
  }) => ReactNode;
  /** Disable dragging and adding cards (e.g. downline upline_privacy="view"). */
  readOnly?: boolean;
  /** Opens the per-column '+' contact picker dialog. */
  onAddCard?: (column: { id: string; label: string }) => void;
  /** Milestone-to-milestone conversions shown on milestone category headers (F11). */
  stepConversions?: StepConversion[];
  /** Previous-column conversions shown directly above each progress column. */
  columnConversions?: ReadonlyMap<string, ColumnConversion>;
  /** Called when clicking a milestone conversion percentage. */
  onClickConversion?: (stepKey: string) => void;
  /** Called when clicking a column conversion percentage. */
  onClickColumnConversion?: (columnId: string) => void;
  /** Optional controlled handler for opening unified CardSheet from parent. */
  onOpenCard?: (card: BoardCard, columnLabel: string) => void;
  /** Dialogs the mover needs (rendered once). */
  children?: ReactNode;
}) {
  const desktop = useIsDesktop();
  const me = useCurrentUser().personId;
  const scroller = useRef<HTMLDivElement>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);
  const cards = useMemo(() => {
    const m = new Map<string, BoardCard>();
    for (const b of board.bands)
      for (const c of b.columns) for (const card of c.cards) m.set(card.personId, card);
    return m;
  }, [board]);
  const { drag, start, suppressClick } = useBoardDrag({
    scroller,
    pageStep: !desktop,
    // A registered person's card goes only to Registered and the steps after it; a prospect's not to a step after Registered.
    accepts: (personId, columnId) => {
      if (readOnly) return false;
      const card = cards.get(personId);
      if (card && card.canEdit === false) return false;
      const col = board.columns.find((c) => c.id === columnId);
      return !card || !col || canDropOn(card.registered ? "registered" : "prospect", col);
    },
    onDrop: (personId, to) => {
      const card = cards.get(personId);
      if (card) move(personId, card.name, to);
    },
  });

  const columnById = useMemo(() => new Map(board.columns.map((c) => [c.id, c])), [board]);
  const open = (personId: string) => {
    if (suppressClick.current) return;
    if (onOpenCard) {
      const card = cards.get(personId);
      if (card) {
        onOpenCard(card, columnById.get(card.column)?.label ?? card.column);
        return;
      }
    }
    setOpenId(personId);
    setSheetOpen(true);
  };
  // Home's "open the card" lands here.
  useOpenCardRequest(
    def.kind === "customer" ? "customer" : "recruiting",
    (id) => cards.has(id),
    (id) => {
      if (onOpenCard) {
        const card = cards.get(id);
        if (card) {
          onOpenCard(card, columnById.get(card.column)?.label ?? card.column);
          return;
        }
      }
      setOpenId(id);
      setSheetOpen(true);
    },
  );
  const markMine = useMemo(() => ownCards(board, me).mixed, [board, me]);
  const isMine = (ownerId: string) => markMine && ownerId === me;
  const heatSorted = useMemo(
    () => ({
      ...board,
      bands: board.bands.map((band) => ({
        ...band,
        columns: band.columns.map((col) => ({
          ...col,
          cards: sortByHeat(col.cards),
        })),
      })),
    }),
    [board],
  );
  // On a mixed board your own cards come first in every column (otherwise hot -> warm -> cold).
  const shown = useMemo(
    () => (markMine ? mineFirst(heatSorted, me) : heatSorted),
    [heatSorted, me, markMine],
  );
  const summaries = useCardSummaries(def.kind === "customer" ? "customer" : "recruiting");
  const ctx: CardCtx = {
    me,
    def,
    drag,
    start,
    open,
    markMine,
    isMine,
    summaries,
    after: !!board.afterRegistered,
    readOnly,
    onAddCard,
    // While a card is held: a column that will not take it is not a target.
    refuses: (columnId) => {
      const held = drag && cards.get(drag.personId);
      const col = columnById.get(columnId);
      return !!held && !!col && !canDropOn(held.registered ? "registered" : "prospect", col);
    },
    // Locked when readOnly, card not editable per privacy, or viewer's own registered card.
    locked: (card) =>
      readOnly || card.canEdit === false || (!!card.registered && card.personId === me),
  };
  const isThisMonth = monthOf(localDate()) === month;
  const label = def.kind === "customer" ? "Customer pipeline board" : "Pipeline board";
  const milestoneStepByTarget = useMemo(() => {
    const map = new Map<string, StepConversion>();
    for (const step of stepConversions ?? []) {
      map.set(step.toKey, step);
    }
    return map;
  }, [stepConversions]);
  const edges = useEdgeScrollProgress(scroller, desktop, shown.bands.length);

  return (
    <>
      {desktop ? (
        <div className="relative min-w-0 w-full">
          <div
            ref={scroller}
            className="glass-scrollbar min-w-0 w-full overflow-x-auto px-1 pb-3 pt-1"
            aria-label={label}
          >
            <div className="flex w-max items-start gap-4">
              {shown.bands.map((band) => (
                <DesktopBand
                  key={band.milestone}
                  band={band}
                  month={month}
                  isThisMonth={isThisMonth}
                  registered={shown.registered}
                  milestoneConversion={milestoneStepByTarget.get(band.milestone)}
                  columnConversions={columnConversions}
                  onClickConversion={onClickConversion}
                  onClickColumnConversion={onClickColumnConversion}
                  ctx={ctx}
                />
              ))}
            </div>
          </div>
          <BoardEdgeBlur side="left" strength={edges.left} />
          <BoardEdgeBlur side="right" strength={edges.right} />
        </div>
      ) : (
        <div className="flex min-w-0 flex-col gap-2">
          {stepConversions && stepConversions.length > 0 ? (
            <div
              className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1"
              aria-label="Step conversions"
            >
              {stepConversions.map((step) => (
                <MilestoneConversionBadge
                  key={step.key}
                  step={step}
                  compact
                  onClick={() => onClickConversion?.(step.key)}
                />
              ))}
            </div>
          ) : null}
          <p className="text-center text-[11.5px] text-muted-foreground">
            Swipe sideways for more stages · hold a card to move it
          </p>
          <div
            ref={scroller}
            aria-label={label}
            className="-mx-4 flex min-w-0 snap-x snap-mandatory scroll-px-4 items-start gap-2.5 overflow-x-auto px-4 py-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          >
            {shown.bands.flatMap((band) =>
              band.columns.map((col) => (
                <PhoneColumn
                  key={col.column.id}
                  band={band.milestone}
                  col={col}
                  month={month}
                  isThisMonth={isThisMonth}
                  registered={shown.registered}
                  columnConversion={columnConversions?.get(col.column.id)}
                  onClickColumnConversion={onClickColumnConversion}
                  ctx={ctx}
                />
              )),
            )}
          </div>
        </div>
      )}
      {drag && <DragGhost drag={drag} />}
      {sheet
        ? sheet({
            card: openId ? (cards.get(openId) ?? null) : null,
            open: sheetOpen && !!openId && cards.has(openId),
            onOpenChange: setSheetOpen,
          })
        : null}
      {children}
    </>
  );
}

/**
 * Clickable milestone conversion percentage centered right above each milestone band (F11).
 * Borderless text — the glowing outline wraps the whole milestone section itself.
 */
function MilestoneConversionBadge({
  step,
  compact = false,
  onClick,
}: {
  step: StepConversion;
  compact?: boolean;
  onClick: () => void;
}) {
  const idealSuffix = step.ideal != null ? ` · Ideal ${step.ideal}%` : "";
  const tinted = step.severity > 0;
  return (
    <button
      type="button"
      onClick={onClick}
      data-conversion-tone={step.tone}
      data-conversion-severity={step.severity}
      aria-label={`${step.fromLabel} to ${step.toLabel} conversion: ${step.display}`}
      title={`${step.fromLabel} → ${step.toLabel}: ${step.display} (${step.toCount}/${step.fromCount})${idealSuffix}`}
      className={cn(
        "inline-flex shrink-0 cursor-pointer items-center gap-1 rounded px-1 py-0.5 text-[12px] font-bold tabular-nums tracking-tight transition-opacity hover:underline focus-visible:outline-2 focus-visible:outline-ring",
        tinted ? "conversion-pct-tinted" : "text-muted-foreground hover:text-foreground",
      )}
      style={tinted ? conversionGlowStyle(step.severity) : undefined}
    >
      {compact ? (
        <span className="max-w-[116px] truncate text-[11px] font-normal text-muted-foreground">
          {step.toLabel}
        </span>
      ) : null}
      <span>{step.display}</span>
    </button>
  );
}

/**
 * Clickable previous-column conversion percentage centered directly above each progress column.
 * Borderless text — the glowing outline wraps the column box itself.
 */
function ColumnConversionBadge({
  conv,
  onClick,
}: {
  conv: ColumnConversion;
  onClick?: () => void;
}) {
  const idealSuffix = conv.ideal != null ? ` · Ideal ${conv.ideal}%` : "";
  const tinted = conv.severity > 0;
  return (
    <button
      type="button"
      onClick={onClick}
      data-column-conversion={conv.columnId}
      data-conversion-tone={conv.tone}
      data-conversion-severity={conv.severity}
      aria-label={`${conv.fromLabel} to ${conv.toLabel} conversion: ${conv.display}`}
      title={`${conv.fromLabel} → ${conv.toLabel}: ${conv.display} (${conv.toCount}/${conv.fromCount})${idealSuffix}`}
      style={tinted ? conversionGlowStyle(conv.severity) : undefined}
      className={cn(
        "inline-flex h-5 shrink-0 cursor-pointer items-center rounded px-1 text-[11.5px] font-bold tabular-nums tracking-tight transition-opacity hover:underline focus-visible:outline-2 focus-visible:outline-ring",
        tinted ? "conversion-pct-tinted" : "text-muted-foreground hover:text-foreground",
      )}
    >
      {conv.display}
    </button>
  );
}

/** The board with `me`'s cards first in each column and in Registered (stable sort). */
function mineFirst<B extends string>(board: PipelineBoard<B>, me: string): PipelineBoard<B> {
  const first = <T extends { ownerId: string }>(list: T[]) =>
    [...list].sort((a, b) => Number(b.ownerId === me) - Number(a.ownerId === me));
  return {
    ...board,
    bands: board.bands.map((band) => ({
      ...band,
      columns: band.columns.map((col) => ({ ...col, cards: first(col.cards) })),
    })),
    registered: { ...board.registered, cards: first(board.registered.cards) },
  };
}

interface CardCtx {
  me: string;
  def: BoardDef<string>;
  drag: DragInfo | null;
  start: ReturnType<typeof useBoardDrag>["start"];
  open: (personId: string) => void;
  /** The board mixes your cards with other people's, so yours are marked. */
  markMine: boolean;
  /** A card of yours on a mixed board (always false otherwise). */
  isMine: (ownerId: string) => boolean;
  /** Tasks and notes: a summary for every card that has any (the card's own id as the key). */
  summaries: ReadonlyMap<string, CardSummary>;
  /** The board has steps after Registered: Registered is a column of cards, not the month's list. */
  after: boolean;
  readOnly: boolean;
  onAddCard?: (column: { id: string; label: string }) => void;
  /** A card is held and this column will not take it. */
  refuses: (columnId: string) => boolean;
  /** A card that cannot be moved by the viewer (their own or read-only). */
  locked: (card: BoardCard) => boolean;
}

const bandDef = (def: BoardDef<string>, id: string) => def.bands.find((b) => b.id === id);
const bandLabel = (def: BoardDef<string>, id: string) => bandDef(def, id)?.label ?? id;
/** The recruiting board's Registered column lists the month's registrations, not cards (unless steps follow it). */
const isRegisteredList = (def: BoardDef<string>, c: PipelineColumn<string>, after: boolean) =>
  !after && def.kind === "recruiting" && c.id === "registered";
/** The last milestone (Registered, On Ditto) gets a green count. */
const isWon = (def: BoardDef<string>, c: PipelineColumn<string>) =>
  c.kind === "milestone" && c.id === def.milestones[def.milestones.length - 1];

function reachedText(m: string, n: number, month: string, isThisMonth: boolean) {
  const when = isThisMonth ? "this month" : `in ${monthName(month, "short")}`;
  if (m === "first_meeting") return `${n} held ${when}`;
  if (m === "registered") return when;
  return `${n} ${when}`;
}

// ---------------------------------------------------------------------------
// Desktop
// ---------------------------------------------------------------------------

function BandBadge({ def, band }: { def: BoardDef<string>; band: string }) {
  const b = bandDef(def, band);
  const milestones = def.bands.filter((x) => x.kind === "milestone");
  return (
    <span
      className={cn(
        "grid size-5 place-items-center rounded-md text-[11px] font-extrabold",
        b?.kind === "milestone" ? "bg-foreground text-background" : "bg-surface-2 text-faint",
      )}
      aria-hidden="true"
    >
      {b?.kind === "milestone" ? (
        milestones.findIndex((x) => x.id === band) + 1
      ) : b?.kind === "outcome" ? (
        <X className="size-3" />
      ) : (
        "·"
      )}
    </span>
  );
}

function DesktopBand({
  band,
  month,
  isThisMonth,
  registered,
  milestoneConversion,
  columnConversions,
  onClickConversion,
  onClickColumnConversion,
  ctx,
}: {
  band: BoardBand<string>;
  month: string;
  isThisMonth: boolean;
  registered: PipelineBoard<string>["registered"];
  milestoneConversion?: StepConversion;
  columnConversions?: ReadonlyMap<string, ColumnConversion>;
  onClickConversion?: (stepKey: string) => void;
  onClickColumnConversion?: (columnId: string) => void;
  ctx: CardCtx;
}) {
  const m = band.milestone;
  const kind = bandDef(ctx.def, m)?.kind;
  const showColRates = band.columns.some((c) => columnConversions?.has(c.column.id));
  const bandGlow = !!milestoneConversion && milestoneConversion.severity > 0;
  return (
    <section className="grid gap-2" aria-label={`${bandLabel(ctx.def, m)} band`}>
      <header className="grid min-h-6 grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-2 px-0.5 text-[12.5px]">
        <div className="flex min-w-0 items-center gap-2">
          <BandBadge def={ctx.def} band={m} />
          <b className="truncate">{bandLabel(ctx.def, m)}</b>
        </div>
        {milestoneConversion ? (
          <MilestoneConversionBadge
            step={milestoneConversion}
            onClick={() => onClickConversion?.(milestoneConversion.key)}
          />
        ) : (
          <span aria-hidden="true" />
        )}
        <span aria-hidden="true" />
      </header>
      <div
        data-band-conversion-tone={milestoneConversion?.tone}
        data-band-conversion-severity={milestoneConversion?.severity}
        style={bandGlow ? conversionGlowStyle(milestoneConversion.severity) : undefined}
        className={cn(
          "flex items-start gap-2.5 rounded-2xl p-2.5 transition-[border-color,box-shadow]",
          kind === "outcome"
            ? "border border-dashed border-line"
            : "border-[1.5px] border-transparent bg-surface-2",
          bandGlow && "conversion-glow-band",
        )}
      >
        {band.columns.map((col) => {
          const colConv = columnConversions?.get(col.column.id);
          return (
            <div key={col.column.id} className="flex flex-col gap-1.5">
              {showColRates ? (
                <div className="flex h-5 items-center justify-center">
                  {colConv ? (
                    <ColumnConversionBadge
                      conv={colConv}
                      onClick={() => onClickColumnConversion?.(colConv.columnId)}
                    />
                  ) : null}
                </div>
              ) : null}
              <DesktopColumn
                col={col}
                month={month}
                isThisMonth={isThisMonth}
                registered={registered}
                conversion={colConv}
                ctx={ctx}
              />
            </div>
          );
        })}
      </div>
    </section>
  );
}

function ColumnHead({
  col,
  count,
  month,
  isThisMonth,
  def,
  after,
  readOnly,
  onAddCard,
}: {
  col: BoardColumn<string>;
  count: number;
  month: string;
  isThisMonth: boolean;
  def: BoardDef<string>;
  after: boolean;
  readOnly: boolean;
  onAddCard?: (column: { id: string; label: string }) => void;
}) {
  const c = col.column;
  const won = isWon(def, c);
  const regList = isRegisteredList(def, c, after);
  // The finishing column (the last step after Registered) lists this month's cards.
  const finishing = col.earlier !== undefined;
  const canAddHere =
    !readOnly && !!onAddCard && c.id !== "revisit" && (c.id !== "registered" || c.kind === "step");
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-0.5 px-0.5 pb-1 pt-0.5">
      <b className="truncate text-[13px]" title={c.label}>
        {c.label}
      </b>
      <div className="flex items-center gap-1">
        {canAddHere ? (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onAddCard({ id: c.id, label: c.label });
            }}
            aria-label={`Add contact: ${c.label}`}
            title={`Add contact: ${c.label}`}
            className="grid size-5 place-items-center rounded-md border border-line bg-surface text-foreground transition-colors hover:border-primary hover:bg-primary-soft hover:text-primary focus-visible:outline-2 focus-visible:outline-ring"
          >
            <Plus className="size-3" aria-hidden="true" />
          </button>
        ) : null}
        <span
          className={cn(
            "rounded-full px-2 text-xs font-extrabold leading-5 tabular-nums",
            won ? "bg-good-soft text-good" : "bg-surface",
          )}
        >
          {count}
        </span>
      </div>
      {col.reached !== null && !regList && (
        <span className="col-span-2 text-[11px] text-muted-foreground">
          {reachedText(c.band, col.reached, month, isThisMonth)}
        </span>
      )}
      {(regList || finishing) && (
        <span className="col-span-2 text-[11px] text-muted-foreground">
          {isThisMonth ? "this month" : `in ${monthName(month)}`}
        </span>
      )}
      {c.kind === "milestone" ? (
        <span className="col-span-2 inline-flex items-center gap-1 text-[10.5px] font-bold">
          <Flag className="size-3 text-amber-strong" aria-hidden="true" /> Milestone
        </span>
      ) : c.kind === "fixed" ? (
        <span className="col-span-2 text-[10.5px] font-semibold text-faint">{c.hint}</span>
      ) : (
        <span className="col-span-2 text-[10.5px] font-semibold text-faint">{stepBy(c)}</span>
      )}
    </div>
  );
}

function DesktopColumn({
  col,
  month,
  isThisMonth,
  registered,
  conversion,
  ctx,
}: {
  col: BoardColumn<string>;
  month: string;
  isThisMonth: boolean;
  registered: PipelineBoard<string>["registered"];
  conversion?: ColumnConversion;
  ctx: CardCtx;
}) {
  const [all, setAll] = useState(false);
  const c = col.column;
  const isReg = isRegisteredList(ctx.def, c, ctx.after);
  const over = ctx.drag?.over === c.id && ctx.drag.from !== c.id;
  const refused = ctx.refuses(c.id);
  const list = isReg ? [] : col.cards;
  const shown = all ? list : list.slice(0, SHOW);
  const earlier = col.earlier ?? 0;
  const count = isReg ? registered.total : list.length;
  const colGlow = !!conversion && conversion.severity > 0;
  return (
    <div
      data-drop-column={c.id}
      data-refused={refused || undefined}
      data-col-conversion-tone={conversion?.tone}
      data-col-conversion-severity={conversion?.severity}
      aria-label={`${c.label}, ${count}${earlier ? `, ${earlier} earlier` : ""}`}
      style={colGlow ? conversionGlowStyle(conversion.severity) : undefined}
      className={cn(
        "glass glass-flat grid w-[186px] grid-cols-[minmax(0,1fr)] content-start gap-2 rounded-card border-[1.5px] border-transparent bg-app p-2.5 transition-[border-color,box-shadow,opacity]",
        c.kind === "milestone" && !colGlow && "shadow-[inset_0_3px_0_var(--color-stage-ibo)]",
        colGlow &&
          (c.kind === "milestone" ? "conversion-glow-col-milestone" : "conversion-glow-col"),
        over && "ring-2 ring-ring",
        refused && "opacity-50",
      )}
    >
      <ColumnHead
        col={col}
        count={count}
        month={month}
        isThisMonth={isThisMonth}
        def={ctx.def}
        after={ctx.after}
        readOnly={ctx.readOnly}
        onAddCard={ctx.onAddCard}
      />
      {isReg ? (
        <RegisteredList registered={registered} isMine={ctx.isMine} />
      ) : (
        <>
          {shown.map((card) => (
            <DesktopCard key={card.personId} card={card} ctx={ctx} />
          ))}
          {list.length === 0 && (
            <p className="rounded-[10px] border border-dashed border-line px-2 py-3 text-center text-[11px] text-faint">
              {ctx.drag && !refused ? "Drop here" : "Nobody here"}
            </p>
          )}
          {list.length > SHOW && (
            <button
              type="button"
              onClick={() => setAll((v) => !v)}
              className="rounded-sm py-0.5 text-center text-[11.5px] font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring"
            >
              {all ? "Show less" : `+${list.length - SHOW} more`}
            </button>
          )}
          {earlier > 0 && (
            <p className="text-center text-[11px] text-muted-foreground">
              +{earlier} from earlier months
            </p>
          )}
        </>
      )}
    </div>
  );
}

/** Your own cards on a mixed board: a green bar down the left edge. */
const MINE_ACCENT = "shadow-[inset_3px_0_0_var(--color-primary)]";

/** "· 12 yours" after a count, on a mixed board. */
function YoursCount({ n }: { n: number }) {
  return <span className="font-bold text-primary-ink"> · {n} yours</span>;
}

function OwnerTag({
  card,
  mine = false,
}: {
  card: { ownerName: string; ownerStage?: BoardCard["ownerStage"] };
  mine?: boolean;
}) {
  if (mine)
    return (
      <span className="rounded-full bg-primary-soft px-1.5 text-[10px] font-extrabold text-primary-ink">
        You
      </span>
    );
  if (!card.ownerName) return null;
  return (
    <span className="inline-flex min-w-0 items-center gap-1 font-semibold text-foreground">
      <PersonAvatar
        name={card.ownerName}
        stage={card.ownerStage}
        size="sm"
        className="size-[18px] text-[8px]"
      />
      <span className="truncate">
        <Sensitive kind="name">{card.ownerName}</Sensitive>
      </span>
    </span>
  );
}

/** "Hot" / "Warm" / "Cold" chip. */
function Heat({ card }: { card: BoardCard }) {
  return <RatingChip rating={card.rating} size="xs" />;
}

function DesktopCard({ card, ctx }: { card: BoardCard; ctx: CardCtx }) {
  const dragging = ctx.drag?.personId === card.personId;
  const mine = ctx.isMine(card.ownerId);
  const locked = ctx.locked(card);
  const heatClass = !card.registered && card.rating ? HEAT_CARD_CLASS[card.rating] : undefined;
  return (
    <div
      data-heat={!card.registered ? (card.rating ?? undefined) : undefined}
      onPointerDown={(e) => !locked && ctx.start(e, card)}
      onClick={() => ctx.open(card.personId)}
      className={cn(
        "group relative grid min-w-0 touch-manipulation select-none gap-1.5 rounded-[10px] border bg-surface px-2.5 py-2 text-xs transition-colors hover:border-primary/40 [-webkit-touch-callout:none]",
        locked ? "cursor-pointer" : "cursor-grab",
        card.stale ? "border-amber" : "border-line",
        heatClass,
        mine && MINE_ACCENT,
        card.dim && "opacity-70",
        dragging && "opacity-40",
      )}
    >
      <div className="flex min-w-0 items-baseline justify-between gap-1.5">
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            ctx.open(card.personId);
          }}
          className="min-w-0 truncate rounded-sm text-left text-[12.5px] font-bold focus-visible:outline-2 focus-visible:outline-ring"
        >
          <Sensitive kind="name">{card.name}</Sensitive>
        </button>
        <span className="whitespace-nowrap text-[10.5px] text-faint">
          {card.listed
            ? "list"
            : card.dim
              ? format(new Date(card.enteredAt), "MMM d")
              : ageShort(card.days)}
        </span>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-[11px] text-muted-foreground">
        {ctx.markMine || card.ownerId !== ctx.me ? <OwnerTag card={card} mine={mine} /> : null}
        {!card.registered && card.listTier ? <TierBadge tier={card.listTier} /> : null}
        {/* Rating and where they met mean nothing for someone who has registered. */}
        {!card.registered && <Heat card={card} />}
        {!card.registered && card.source && (
          <span className="truncate" {...sensitive("note")}>
            {card.source}
          </span>
        )}
      </div>
      {(card.revisitAt || card.dueRevisit) && card.column !== "do_not_contact" ? (
        <div className="flex min-w-0 flex-wrap items-center gap-1 text-[10.5px] text-muted-foreground">
          <CalendarClock className="size-3 shrink-0 text-primary" aria-hidden="true" />
          <ToneChip tone={card.dueRevisit ? "warn" : "neutral"}>
            {card.dueRevisit ? "Ready to revisit" : `Revisit ${card.revisitAt?.slice(0, 10)}`}
          </ToneChip>
          {card.revisitNote ? (
            <span
              className="min-w-0 max-w-full truncate text-muted-foreground"
              {...sensitive("note")}
            >
              {card.revisitNote}
            </span>
          ) : null}
        </div>
      ) : null}
      {card.elsewhere && (
        <div className="min-w-0 break-words text-[10.5px] text-muted-foreground">
          At <Sensitive kind="name">{card.elsewhere.ownerName}</Sensitive>&rsquo;s step:{" "}
          {card.elsewhere.label}
        </div>
      )}
      <CardReferralLines card={card} />
      {card.stale && (
        <div className="flex items-center gap-1.5 text-[11px] font-semibold text-warn-ink">
          <ClockAlert className="size-3.5 shrink-0" aria-hidden="true" />
          No movement in {ageLong(card.days)}
        </div>
      )}
      <CardMeta summary={ctx.summaries.get(card.personId)} ownerId={card.ownerId} />
    </div>
  );
}

function RegisteredList({
  registered,
  isMine,
}: {
  registered: PipelineBoard<string>["registered"];
  isMine: CardCtx["isMine"];
}) {
  const navigate = useNavigate();
  const [all, setAll] = useState(false);
  const shown = all ? registered.cards : registered.cards.slice(0, SHOW);
  const others = registered.total - registered.cards.length;
  return (
    <>
      {shown.map((r) => (
        <RegisteredCardView
          key={r.personId}
          r={r}
          mine={isMine(r.ownerId)}
          onOpen={() => navigate({ to: "/people/$id", params: { id: r.personId } })}
        />
      ))}
      {registered.cards.length > SHOW && (
        <button
          type="button"
          onClick={() => setAll((v) => !v)}
          className="rounded-sm py-0.5 text-center text-[11.5px] font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring"
        >
          {all ? "Show less" : `+${registered.cards.length - SHOW} more`}
        </button>
      )}
      {others > 0 && (
        <p className="text-center text-[11px] text-muted-foreground">
          +{others} no longer on your list
        </p>
      )}
      {registered.total === 0 && (
        <p className="rounded-[10px] border border-dashed border-line px-2 py-3 text-center text-[11px] text-faint">
          No registrations yet
        </p>
      )}
    </>
  );
}

function RegisteredCardView({
  r,
  mine,
  onOpen,
}: {
  r: RegisteredCard;
  mine: boolean;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      className={cn(
        "grid gap-1.5 rounded-[10px] border border-line bg-surface px-2.5 py-2 text-left text-xs hover:border-primary/40 focus-visible:outline-2 focus-visible:outline-ring",
        mine && MINE_ACCENT,
      )}
    >
      <span className="flex items-baseline justify-between gap-1.5">
        <b className="truncate text-[12.5px]">
          <Sensitive kind="name">{r.name}</Sensitive>
        </b>
        <span className="whitespace-nowrap text-[10.5px] text-faint">{shortDate(r.day)}</span>
      </span>
      <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground">
        <OwnerTag card={r} mine={mine} />
        <span className="rounded-full bg-stage-apprentice-soft px-1.5 text-[10px] font-bold text-stage-apprentice-ink">
          Apprentice
        </span>
      </span>
    </button>
  );
}

// ---------------------------------------------------------------------------
// Phone
// ---------------------------------------------------------------------------

function PhoneColumn({
  band,
  col,
  month,
  isThisMonth,
  registered,
  columnConversion,
  onClickColumnConversion,
  ctx,
}: {
  band: string;
  col: BoardColumn<string>;
  month: string;
  isThisMonth: boolean;
  registered: PipelineBoard<string>["registered"];
  columnConversion?: ColumnConversion;
  onClickColumnConversion?: (columnId: string) => void;
  ctx: CardCtx;
}) {
  const navigate = useNavigate();
  const c = col.column;
  const isReg = isRegisteredList(ctx.def, c, ctx.after);
  const over = ctx.drag?.over === c.id && ctx.drag.from !== c.id;
  const refused = ctx.refuses(c.id);
  const earlier = col.earlier ?? 0;
  const count = isReg ? registered.total : col.cards.length;
  const yours = (isReg ? registered.cards : col.cards).filter((x) => ctx.isMine(x.ownerId)).length;
  const colGlow = !!columnConversion && columnConversion.severity > 0;
  return (
    <div className="flex w-[84%] flex-none snap-start flex-col gap-1">
      {columnConversion ? (
        <div className="flex h-5 items-center justify-center">
          <ColumnConversionBadge
            conv={columnConversion}
            onClick={() => onClickColumnConversion?.(columnConversion.columnId)}
          />
        </div>
      ) : (
        <div className="h-5" aria-hidden="true" />
      )}
      <section
        data-drop-column={c.id}
        data-refused={refused || undefined}
        data-col-conversion-tone={columnConversion?.tone}
        data-col-conversion-severity={columnConversion?.severity}
        aria-label={`${c.label}, ${count}${earlier ? `, ${earlier} earlier` : ""}`}
        style={colGlow ? conversionGlowStyle(columnConversion.severity) : undefined}
        className={cn(
          "glass glass-flat grid w-full grid-cols-[minmax(0,1fr)] content-start rounded-xl border border-line bg-surface px-3 py-2.5 transition-[border-color,box-shadow]",
          colGlow && "border-[1.5px] conversion-glow-col",
          over && "ring-2 ring-ring",
          refused && "opacity-50",
        )}
      >
        <span className="text-[10px] font-extrabold uppercase tracking-[.08em] text-faint">
          {bandLabel(ctx.def, band)}
        </span>
        <div className="flex items-center gap-1.5 pb-1 pt-0.5 text-sm">
          {c.kind === "milestone" && (
            <Flag className="size-3.5 shrink-0 text-amber-strong" aria-label="Milestone" />
          )}
          <b className="truncate">{c.label}</b>
          <div className="ml-auto flex items-center gap-1">
            {!ctx.readOnly &&
            ctx.onAddCard &&
            c.id !== "revisit" &&
            (c.id !== "registered" || c.kind === "step") ? (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  ctx.onAddCard?.({ id: c.id, label: c.label });
                }}
                aria-label={`Add contact: ${c.label}`}
                title={`Add contact: ${c.label}`}
                className="grid size-6 place-items-center rounded-md border border-line bg-surface text-foreground transition-colors hover:border-primary hover:bg-primary-soft hover:text-primary focus-visible:outline-2 focus-visible:outline-ring"
              >
                <Plus className="size-3.5" aria-hidden="true" />
              </button>
            ) : null}
            <span
              className={cn(
                "rounded-full px-2 text-xs font-extrabold leading-5 tabular-nums",
                isWon(ctx.def, c) ? "bg-good-soft text-good" : "bg-surface-2",
              )}
            >
              {count}
            </span>
          </div>
        </div>
        <div className="pb-1.5 text-[11px] text-muted-foreground">
          {c.kind === "step"
            ? stepBy(c)
            : c.kind === "fixed"
              ? c.hint
              : col.reached !== null
                ? reachedText(c.band, col.reached, month, isThisMonth)
                : ""}
          {col.earlier !== undefined && " · this month"}
          {ctx.markMine && <YoursCount n={yours} />}
        </div>
        {isReg ? (
          registered.cards.map((r) => (
            <button
              key={r.personId}
              type="button"
              onClick={() => navigate({ to: "/people/$id", params: { id: r.personId } })}
              className="grid grid-cols-[32px_minmax(0,1fr)] items-center gap-2.5 border-t border-line py-2.5 text-left text-[12.5px] first-of-type:border-t-0"
            >
              <PersonAvatar name={r.name} stage="apprentice" />
              <span className="min-w-0">
                <b className="block truncate">
                  <Sensitive kind="name">{r.name}</Sensitive>
                </b>
                <span className="text-[11px] text-muted-foreground">
                  <Whose
                    ownerName={ctx.markMine || r.ownerId !== ctx.me ? r.ownerName : ""}
                    mine={ctx.isMine(r.ownerId)}
                  >
                    {bandLabel(ctx.def, "registered")} {shortDate(r.day)}
                  </Whose>
                </span>
              </span>
            </button>
          ))
        ) : (
          <>
            {col.cards.map((card) => (
              <PhoneRow key={card.personId} card={card} ctx={ctx} />
            ))}
            {col.cards.length === 0 && (
              <p className="py-4 text-center text-[12px] text-faint">
                {ctx.drag && !refused ? "Drop here" : "Nobody here"}
              </p>
            )}
          </>
        )}
        {earlier > 0 && (
          <p className="pt-1 text-[11px] text-muted-foreground">+{earlier} from earlier months</p>
        )}
        {isReg && registered.total > registered.cards.length && (
          <p className="pt-1 text-[11px] text-muted-foreground">
            +{registered.total - registered.cards.length} no longer on your list
          </p>
        )}
      </section>
    </div>
  );
}

function PhoneRow({ card, ctx }: { card: BoardCard; ctx: CardCtx }) {
  const dragging = ctx.drag?.personId === card.personId;
  const mine = ctx.isMine(card.ownerId);
  const locked = ctx.locked(card);
  const heatClass = !card.registered && card.rating ? HEAT_CARD_CLASS[card.rating] : undefined;
  const sub = [card.listed ? (card.source ?? "") : ageLong(card.days)];
  if (!card.listed && card.source && ctx.def.kind === "customer") sub.push(card.source);
  return (
    <div
      data-heat={!card.registered ? (card.rating ?? undefined) : undefined}
      onPointerDown={(e) => !locked && ctx.start(e, card)}
      onClick={() => ctx.open(card.personId)}
      onContextMenu={(e) => e.preventDefault()}
      className={cn(
        "grid select-none grid-cols-[32px_minmax(0,1fr)] items-center gap-2.5 border-t border-line py-2 text-[12.5px] [-webkit-touch-callout:none] first-of-type:border-t-0",
        heatClass && cn("my-0.5 rounded-lg border px-2", heatClass),
        card.dim && "opacity-70",
        dragging && "opacity-40",
      )}
    >
      <PersonAvatar name={card.name} stage={card.personStage ?? "prospect"} />
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              ctx.open(card.personId);
            }}
            className="min-w-0 truncate rounded-sm text-left font-bold focus-visible:outline-2 focus-visible:outline-ring"
          >
            <Sensitive kind="name">{card.name}</Sensitive>
          </button>
          {!card.registered && card.listTier ? <TierBadge tier={card.listTier} /> : null}
          {!card.registered && <Heat card={card} />}
        </div>
        {(card.revisitAt || card.dueRevisit) && card.column !== "do_not_contact" ? (
          <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10.5px]">
            <ToneChip tone={card.dueRevisit ? "warn" : "neutral"}>
              {card.dueRevisit ? "Ready to revisit" : `Revisit ${card.revisitAt?.slice(0, 10)}`}
            </ToneChip>
          </div>
        ) : null}
        <div
          className={cn(
            "truncate text-[11px]",
            card.stale ? "font-semibold text-warn-ink" : "text-muted-foreground",
          )}
        >
          <Whose
            ownerName={ctx.markMine || card.ownerId !== ctx.me ? card.ownerName : ""}
            mine={mine}
          >
            {card.stale ? `no movement in ${ageLong(card.days)}` : sub.filter(Boolean).join(" · ")}
          </Whose>
        </div>
        <CardReferralLines card={card} />
        <CardMeta
          summary={ctx.summaries.get(card.personId)}
          ownerId={card.ownerId}
          className="mt-0.5"
        />
      </div>
    </div>
  );
}

/** Phone sub-lines: "Yours · …" on a mixed board, otherwise "Maria's · …". */
function Whose({
  ownerName,
  mine,
  children,
}: {
  ownerName: string;
  mine: boolean;
  children: ReactNode;
}) {
  const who = mine ? (
    <b className="font-bold text-primary-ink">Yours</b>
  ) : ownerName ? (
    <>
      <Sensitive kind="name">{ownerName}</Sensitive>&rsquo;s
    </>
  ) : null;
  if (!who) return <>{children}</>;
  return (
    <>
      {who}
      {children ? " · " : null}
      {children}
    </>
  );
}

function DragGhost({ drag }: { drag: DragInfo }) {
  return createPortal(
    <div
      aria-hidden="true"
      className="pointer-events-none fixed z-[60] max-w-[200px] -translate-x-1/2 -translate-y-[120%] truncate rounded-[10px] border border-ring bg-surface px-3 py-2 text-[12.5px] font-bold shadow-lg"
      style={{ left: drag.x, top: drag.y }}
    >
      <Sensitive kind="name">{drag.name}</Sensitive>
    </div>,
    document.body,
  );
}

const EDGE_RAMP_PX = 48;

function useEdgeScrollProgress(
  scroller: RefObject<HTMLDivElement | null>,
  enabled: boolean,
  layoutKey: number,
) {
  const [edges, setEdges] = useState({ left: 0, right: 0 });

  const measure = useCallback(() => {
    const el = scroller.current;
    if (!el || !enabled) {
      setEdges((prev) => (prev.left === 0 && prev.right === 0 ? prev : { left: 0, right: 0 }));
      return;
    }
    const maxScroll = Math.max(0, el.scrollWidth - el.clientWidth);
    const leftRaw = maxScroll > 2 ? Math.min(1, el.scrollLeft / EDGE_RAMP_PX) : 0;
    const rightRaw =
      maxScroll > 2 ? Math.min(1, Math.max(0, maxScroll - el.scrollLeft) / EDGE_RAMP_PX) : 0;
    const left = Math.round(leftRaw * 50) / 50;
    const right = Math.round(rightRaw * 50) / 50;
    setEdges((prev) => (prev.left === left && prev.right === right ? prev : { left, right }));
  }, [scroller, enabled]);

  useEffect(() => {
    const el = scroller.current;
    if (!el || !enabled) {
      setEdges((prev) => (prev.left === 0 && prev.right === 0 ? prev : { left: 0, right: 0 }));
      return;
    }
    measure();
    const raf = requestAnimationFrame(measure);
    el.addEventListener("scroll", measure, { passive: true });
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(measure);
      ro.observe(el);
      const inner = el.firstElementChild;
      if (inner) ro.observe(inner);
    }
    return () => {
      cancelAnimationFrame(raf);
      el.removeEventListener("scroll", measure);
      ro?.disconnect();
    };
  }, [scroller, enabled, layoutKey, measure]);

  return edges;
}

function BoardEdgeBlur({ side, strength }: { side: "left" | "right"; strength: number }) {
  if (strength <= 0.01) return null;
  return (
    <div
      aria-hidden="true"
      data-board-edge={side}
      className={cn(
        "board-edge-blur",
        side === "left" ? "board-edge-blur-left" : "board-edge-blur-right",
      )}
      style={{ "--edge-strength": strength } as CSSProperties}
    >
      <span className="board-edge-blur-layer board-edge-blur-1" />
      <span className="board-edge-blur-layer board-edge-blur-2" />
      <span className="board-edge-blur-layer board-edge-blur-3" />
      <span className="board-edge-blur-layer board-edge-blur-scrim" />
    </div>
  );
}

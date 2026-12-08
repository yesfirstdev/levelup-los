import { useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Flame,
  LayoutGrid,
  List as ListIcon,
  Lock,
  ShieldAlert,
  SlidersHorizontal,
} from "lucide-react";
import { EmptyState, Sensitive, ToneChip } from "@/components/brand";
import { Button } from "@/components/ui/button";
import {
  isRevisitOutcomeColumn,
  monthName,
  monthOf,
  shiftMonth,
  useBoardDef,
  useCurrentUser,
  useCustomerPipelineAccess,
  usePerson,
  usePipelineAccess,
  usePipelineBoard,
  useStageNames,
  useUnlocks,
  useUplinePrivacyMap,
  type BoardCard,
  type BoardColumn,
  type BoardKind,
  type CustomerBand,
  type PeriodDays,
  type PipelineColumn,
  type PipelineScope,
  type RecruitingBand,
} from "@/data";
import { localDate } from "@/lib/dates";
import { cn } from "@/lib/utils";
import { useCustomerMove } from "../customers/useCustomerMove";
import { BoardView } from "./Board";
import { CardSheet } from "./CardSheet";
import { ContactPickerDialog, type ExistingCardInfo } from "./ContactPickerDialog";
import { CustomizeStepsDialog } from "./CustomizeStepsDialog";
import { GoalHeader } from "./GoalHeader";
import { HotspotsDialog } from "./HotspotsDialog";
import { useBoardStepConversions, type ConversionFocus } from "./stepConversions";
import { ListView } from "./ListView";
import { StatRequestsPanel } from "./StatsSharing";
import {
  TakeOffBoardDialog,
  type OutcomeColumn,
  type TakeOffBoardTarget,
} from "./TakeOffBoardDialog";
import { useMoveCard } from "./useMoveCard";

export type PipelineTab = "board" | "conversions";

export interface PipelineSearchPatch {
  board?: BoardKind;
  scope?: "team" | "mine";
  view?: "board" | "list";
  person?: string;
}

export interface PipelinePageProps {
  board?: BoardKind;
  scope?: "team" | "mine";
  view?: "board" | "list";
  personId?: string;
  initialHotspotsOpen?: boolean;
  onUpdateSearch: (patch: PipelineSearchPatch) => void;
}

export function PipelinePage({
  board: boardProp,
  scope: scopeProp,
  view: viewProp,
  personId,
  initialHotspotsOpen = false,
  onUpdateSearch,
}: PipelinePageProps) {
  const me = useCurrentUser();
  const unlocks = useUnlocks();
  const recruitingAccess = usePipelineAccess();
  const customerAccess = useCustomerPipelineAccess();
  const privacy = useUplinePrivacyMap();

  const [month, setMonth] = useState(() => monthOf(localDate()));
  const [periodDays, setPeriodDays] = useState<PeriodDays>(90);
  const [hotspotsOpen, setHotspotsOpen] = useState(initialHotspotsOpen);
  const [conversionFocus, setConversionFocus] = useState<ConversionFocus | null>(null);
  const [stepsDialogOpen, setStepsDialogOpen] = useState(false);
  const [pickerTarget, setPickerTarget] = useState<{
    id: string;
    label: string;
  } | null>(null);
  const [openPersonId, setOpenPersonId] = useState<string | null>(null);
  const [takeOffTarget, setTakeOffTarget] = useState<{
    target: TakeOffBoardTarget;
    initialOutcome?: OutcomeColumn;
  } | null>(null);

  // Strip legacy `?tab=conversions` from URL gracefully while keeping Hotspots open.
  useEffect(() => {
    if (!initialHotspotsOpen) return;
    onUpdateSearch({});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const recruitingUnlocked = unlocks.can.team;
  const activeBoard: BoardKind = boardProp ?? (recruitingUnlocked ? "recruiting" : "customer");
  const activeView: "board" | "list" = viewProp === "list" ? "list" : "board";

  const isDownline = !!personId && personId !== me.personId;
  const inspectedPerson = usePerson(isDownline && personId ? personId : "");
  const activeScope: PipelineScope =
    isDownline && personId
      ? scopeProp === "mine"
        ? `person:${personId}:mine`
        : `person:${personId}`
      : scopeProp === "mine"
        ? "mine"
        : "team";

  const privRow = isDownline && personId ? privacy.get(personId) : undefined;
  const privAccess = privRow
    ? activeBoard === "customer"
      ? privRow.contactsAccess
      : privRow.recruitingAccess
    : "edit";
  const isPrivateDownline = isDownline && privAccess === "private";
  const isReadOnlyDownline = isDownline && privAccess !== "edit";

  const isRecruitingLockedView = activeBoard === "recruiting" && !recruitingUnlocked;

  const boardData = usePipelineBoard(activeBoard, activeScope, month);
  const stages = useStageNames(activeBoard);
  const rawDef = useBoardDef(activeBoard);
  const def = stages.board(rawDef);

  const recruitingCols = useMemo(
    () =>
      activeBoard === "recruiting" && boardData
        ? (boardData.columns as PipelineColumn<RecruitingBand>[])
        : [],
    [activeBoard, boardData],
  );
  const customerCols = useMemo(
    () =>
      activeBoard === "customer" && boardData
        ? (boardData.columns as PipelineColumn<CustomerBand>[])
        : [],
    [activeBoard, boardData],
  );

  const recruitingMover = useMoveCard(recruitingCols);
  const customerMover = useCustomerMove(customerCols);
  const { steps: stepConversions, columnConversions } = useBoardStepConversions(
    activeBoard,
    activeScope,
    periodDays,
    boardData?.columns ?? [],
  );

  // Build map from personId -> current card/column on active board (excluding virtual `revisit` duplicate).
  const cardsByPerson = useMemo(() => {
    const map = new Map<string, { card: BoardCard; columnLabel: string; info: ExistingCardInfo }>();
    if (!boardData) return map;
    for (const col of boardData.columns) {
      if (col.id === "revisit") continue;
      for (const band of boardData.bands) {
        const bCol = band.columns.find((c) => c.column.id === col.id);
        if (!bCol) continue;
        for (const card of bCol.cards) {
          map.set(card.personId, {
            card,
            columnLabel: col.label,
            info: {
              personId: card.personId,
              column: col.id,
              columnLabel: col.label,
            },
          });
        }
      }
    }
    // Also map cards surfaced in `revisit` in case not already keyed
    for (const band of boardData.bands) {
      for (const bCol of band.columns) {
        for (const card of bCol.cards) {
          if (!map.has(card.personId)) {
            map.set(card.personId, {
              card,
              columnLabel: bCol.column.label,
              info: {
                personId: card.personId,
                column: card.column,
                columnLabel: bCol.column.label,
              },
            });
          }
        }
      }
    }
    return map;
  }, [boardData]);

  const pickerExistingMap = useMemo(() => {
    const m = new Map<string, ExistingCardInfo>();
    for (const [pid, v] of cardsByPerson.entries()) {
      m.set(pid, v.info);
    }
    return m;
  }, [cardsByPerson]);

  const flatBoardColumns = useMemo<BoardColumn<string>[]>(() => {
    if (!boardData) return [];
    const out: BoardColumn<string>[] = [];
    for (const band of boardData.bands) {
      for (const col of band.columns) out.push(col);
    }
    return out;
  }, [boardData]);

  if (!customerAccess.enabled && !recruitingAccess.enabled) {
    return <NoPipeline />;
  }

  const handleMove = (id: string, name: string, toColumn: string) => {
    if (isReadOnlyDownline) return;
    if (isRevisitOutcomeColumn(toColumn)) {
      const hit = cardsByPerson.get(id);
      setTakeOffTarget({
        target: {
          board: activeBoard,
          personId: id,
          name,
          currentColumn: hit?.card.column ?? "contact",
          revisitAt: hit?.card.revisitAt ?? null,
          revisitNote: hit?.card.revisitNote ?? null,
        },
        initialOutcome: toColumn as OutcomeColumn,
      });
      return;
    }
    if (activeBoard === "customer") {
      customerMover.move(id, name, toColumn);
    } else {
      recruitingMover.move(id, name, toColumn);
    }
  };

  const activeSheetEntry = openPersonId ? (cardsByPerson.get(openPersonId) ?? null) : null;

  const isThisMonth = monthOf(localDate()) === month;

  return (
    <div className="mx-auto flex w-full min-w-0 max-w-[1440px] flex-col gap-4 px-4 py-4 lg:px-6">
      {/* Compact unified pipeline header (F9): Toggles | Goal | Actions on one row on wide screens */}
      <header className="flex flex-col gap-2.5">
        <div className="flex flex-wrap items-center justify-between gap-x-1.5 gap-y-2 sm:gap-2 xl:flex-nowrap xl:gap-2.5 min-[1400px]:grid min-[1400px]:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] min-[1400px]:gap-2.5 2xl:gap-3">
          {/* Unified segmented toggles: clean 2-row pills on phone, single unified pill on sm+ */}
          <div className="contents sm:order-1 sm:inline-flex sm:shrink-0 sm:items-center sm:gap-0.5 sm:rounded-xl sm:border sm:border-line sm:bg-surface sm:p-1 sm:shadow-xs min-[1400px]:col-start-1 min-[1400px]:justify-self-start">
            <div className="order-1 flex w-full items-center gap-1.5 sm:contents">
              <div
                role="group"
                aria-label="Pipeline type"
                className="grid flex-1 grid-cols-2 items-center gap-0.5 rounded-xl border border-line bg-surface p-1 shadow-xs sm:inline-flex sm:flex-none sm:border-0 sm:bg-transparent sm:p-0 sm:shadow-none"
              >
                <Button
                  type="button"
                  size="sm"
                  variant={activeBoard === "customer" ? "default" : "ghost"}
                  aria-pressed={activeBoard === "customer"}
                  title="Customer Pipeline"
                  onClick={() => {
                    setOpenPersonId(null);
                    onUpdateSearch({ board: "customer" });
                  }}
                  className="h-7 rounded-lg px-2 text-xs font-semibold xl:px-1.5 xl:text-[11.5px] 2xl:px-2 2xl:text-xs"
                >
                  Customer
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={activeBoard === "recruiting" ? "default" : "ghost"}
                  aria-pressed={activeBoard === "recruiting"}
                  disabled={!recruitingUnlocked}
                  title={
                    recruitingUnlocked
                      ? "Recruiting Pipeline"
                      : "Unlocks when you sponsor your first team member"
                  }
                  onClick={() => {
                    if (!recruitingUnlocked) return;
                    setOpenPersonId(null);
                    onUpdateSearch({ board: "recruiting" });
                  }}
                  className="h-7 gap-1 rounded-lg px-2 text-xs font-semibold xl:px-1.5 xl:text-[11.5px] 2xl:px-2 2xl:text-xs [&_svg]:size-3"
                >
                  {!recruitingUnlocked ? <Lock className="h-3 w-3" aria-hidden="true" /> : null}
                  <span>Recruiting</span>
                </Button>
              </div>

              <span className="mx-0.5 hidden h-4 w-px bg-line sm:block" aria-hidden="true" />

              <div
                role="group"
                aria-label="Scope"
                className="inline-flex shrink-0 items-center gap-0.5 rounded-xl border border-line bg-surface p-1 shadow-xs sm:border-0 sm:bg-transparent sm:p-0 sm:shadow-none"
              >
                <Button
                  type="button"
                  size="sm"
                  variant={scopeProp !== "mine" ? "secondary" : "ghost"}
                  aria-pressed={scopeProp !== "mine"}
                  onClick={() => onUpdateSearch({ scope: "team" })}
                  className="h-7 rounded-lg px-2 text-xs xl:px-1.5 xl:text-[11.5px] 2xl:px-2 2xl:text-xs"
                >
                  Team
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={scopeProp === "mine" ? "secondary" : "ghost"}
                  aria-pressed={scopeProp === "mine"}
                  onClick={() => onUpdateSearch({ scope: "mine" })}
                  className="h-7 rounded-lg px-2 text-xs xl:px-1.5 xl:text-[11.5px] 2xl:px-2 2xl:text-xs"
                >
                  Personal
                </Button>
              </div>
            </div>

            <span className="mx-0.5 hidden h-4 w-px bg-line sm:block" aria-hidden="true" />

            <div
              role="group"
              aria-label="View"
              className="order-2 inline-flex h-8 shrink-0 items-center gap-0.5 rounded-lg border border-line bg-surface p-0.5 shadow-xs sm:order-none sm:h-auto sm:border-0 sm:bg-transparent sm:p-0 sm:shadow-none"
            >
              <Button
                type="button"
                size="sm"
                variant={activeView === "board" ? "secondary" : "ghost"}
                aria-pressed={activeView === "board"}
                aria-label="Board view"
                title="Board view"
                onClick={() => onUpdateSearch({ view: "board" })}
                className="h-7 gap-1 rounded-md px-1.5 text-xs sm:rounded-lg sm:px-2 xl:px-1.5 xl:text-[11.5px] 2xl:px-2 2xl:text-xs [&_svg]:size-3.5"
              >
                <LayoutGrid className="h-3.5 w-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">Board</span>
              </Button>
              <Button
                type="button"
                size="sm"
                variant={activeView === "list" ? "secondary" : "ghost"}
                aria-pressed={activeView === "list"}
                aria-label="List view"
                title="List view"
                onClick={() => onUpdateSearch({ view: "list" })}
                className="h-7 gap-1 rounded-md px-1.5 text-xs sm:rounded-lg sm:px-2 xl:px-1.5 xl:text-[11.5px] 2xl:px-2 2xl:text-xs [&_svg]:size-3.5"
              >
                <ListIcon className="h-3.5 w-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">List</span>
              </Button>
            </div>
          </div>

          {/* Center Goal Card (F10): page-centered on wide desktop, compact middle on xl, full-width below on mobile */}
          {!isRecruitingLockedView && !isPrivateDownline ? (
            <div className="order-3 w-full xl:order-2 xl:min-w-[240px] xl:flex-1 min-[1400px]:col-start-2 min-[1400px]:w-[310px] min-[1440px]:w-[344px] min-[1520px]:w-[384px] min-[1600px]:w-[420px] min-[1400px]:flex-none min-[1400px]:justify-self-center">
              <GoalHeader
                board={activeBoard}
                scope={activeScope}
                month={month}
                inspectedName={isDownline ? (inspectedPerson?.name ?? null) : null}
              />
            </div>
          ) : null}

          {/* Right Controls: Hotspots + Steps + Month */}
          <div className="order-2 flex flex-1 items-center gap-1.5 sm:flex-none xl:order-3 min-[1400px]:col-start-3 min-[1400px]:justify-self-end">
            {!isRecruitingLockedView && !isPrivateDownline ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  setConversionFocus(null);
                  setHotspotsOpen(true);
                }}
                className="h-8 gap-1 px-2 text-[11.5px] sm:gap-1.5 sm:px-2.5 sm:text-xs [&_svg]:size-3.5"
              >
                <Flame className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                Hotspots
              </Button>
            ) : null}

            {!isRecruitingLockedView && !isDownline ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setStepsDialogOpen(true)}
                title="Customize steps"
                className="h-8 gap-1 px-2 text-[11.5px] sm:gap-1.5 sm:px-2.5 sm:text-xs [&_svg]:size-3.5"
              >
                <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                Steps
              </Button>
            ) : null}

            {/* Month selector */}
            <div
              role="group"
              aria-label="Month"
              className="ml-auto inline-flex h-8 items-center gap-0.5 rounded-lg border border-line bg-surface px-0.5 text-[11.5px] shadow-xs sm:ml-0 sm:px-1 sm:text-xs"
            >
              <button
                type="button"
                onClick={() => setMonth((m) => shiftMonth(m, -1))}
                aria-label="Previous month"
                className="rounded p-0.5 text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring sm:p-1"
              >
                <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
              <span className="min-w-[2rem] text-center font-medium tabular-nums sm:min-w-[2.5rem]">
                {monthName(month, "short")}
              </span>
              <button
                type="button"
                disabled={isThisMonth}
                onClick={() => setMonth((m) => shiftMonth(m, 1))}
                aria-label="Next month"
                className="rounded p-0.5 text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-ring sm:p-1"
              >
                <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>

        {/* Downline inspection context banner */}
        {isDownline ? (
          <div
            role="status"
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-line bg-surface px-3.5 py-2 text-xs"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-muted-foreground">
                Viewing{" "}
                <strong className="font-semibold text-foreground">
                  <Sensitive kind="name">{inspectedPerson?.name ?? "Team member"}</Sensitive>
                </strong>
                &rsquo;s {activeBoard === "customer" ? "customer" : "recruiting"} pipeline
              </span>
              {isPrivateDownline ? (
                <ToneChip tone="warn">Private</ToneChip>
              ) : isReadOnlyDownline ? (
                <ToneChip tone="info">View only</ToneChip>
              ) : null}
            </div>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => onUpdateSearch({ person: undefined, scope: undefined })}
              className="h-7 gap-1 px-2 text-xs"
            >
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              Back to my pipeline
            </Button>
          </div>
        ) : null}
      </header>

      {/* Content */}
      {isRecruitingLockedView ? (
        <div className="mx-auto w-full max-w-lg py-6">
          <EmptyState
            className="border border-line bg-surface"
            icon={<Lock />}
            title="Recruiting pipeline is locked"
            body="Start building your customer base first — Recruiting pipeline unlocks once you sponsor your first team member."
            action={
              <Button type="button" size="sm" onClick={() => onUpdateSearch({ board: "customer" })}>
                Open Customer Pipeline
              </Button>
            }
          />
        </div>
      ) : isPrivateDownline ? (
        <div className="mx-auto w-full max-w-lg py-6">
          <EmptyState
            className="border border-line bg-surface"
            icon={<ShieldAlert />}
            title="Pipeline kept private"
            body={
              <>
                <Sensitive kind="name">{inspectedPerson?.name ?? "This team member"}</Sensitive>{" "}
                keeps their {activeBoard === "customer" ? "customer" : "recruiting"} pipeline
                private.
              </>
            }
            action={
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => onUpdateSearch({ person: undefined, scope: undefined })}
              >
                Back to my pipeline
              </Button>
            }
          />
        </div>
      ) : (
        <>
          {activeBoard === "recruiting" && !isDownline ? <StatRequestsPanel /> : null}

          {boardData ? (
            activeView === "board" ? (
              <BoardView
                board={boardData as unknown as import("@/data").PipelineBoard<string>}
                month={month}
                def={def}
                move={handleMove}
                readOnly={isReadOnlyDownline}
                onAddCard={isReadOnlyDownline ? undefined : (col) => setPickerTarget(col)}
                stepConversions={stepConversions}
                columnConversions={columnConversions}
                onClickConversion={(stepKey) => {
                  setConversionFocus({ kind: "milestone", key: stepKey });
                  setHotspotsOpen(true);
                }}
                onClickColumnConversion={(columnId) => {
                  setConversionFocus({ kind: "column", columnId });
                  setHotspotsOpen(true);
                }}
                onOpenCard={(card) => setOpenPersonId(card.personId)}
              >
                {activeBoard === "customer" ? customerMover.dialog : recruitingMover.dialog}
              </BoardView>
            ) : (
              <ListView
                board={activeBoard}
                columns={flatBoardColumns}
                allColumns={boardData.columns}
                bands={def.bands}
                readOnly={isReadOnlyDownline}
                onOpenCard={(card) => setOpenPersonId(card.personId)}
                onMove={(card, to) => handleMove(card.personId, card.name, to)}
                onTakeOffBoard={(t) => setTakeOffTarget({ target: t })}
              />
            )
          ) : (
            <EmptyState
              title="No pipeline data for this selection"
              body="Switch back to your own team or pick another view."
            />
          )}
        </>
      )}

      {/* Unified Card Sheet (F12) */}
      <CardSheet
        board={activeBoard}
        card={activeSheetEntry?.card ?? null}
        columnLabel={activeSheetEntry?.columnLabel ?? ""}
        columns={boardData?.columns ?? []}
        bands={def.bands}
        readOnly={isReadOnlyDownline}
        onClose={() => setOpenPersonId(null)}
        onMove={(c, to) => handleMove(c.personId, c.name, to)}
        onTakeOffBoard={(t) => {
          setOpenPersonId(null);
          setTakeOffTarget({ target: t });
        }}
        onSwitchBoard={(nextBoard) => {
          if (nextBoard === "recruiting" && !recruitingUnlocked) return;
          setOpenPersonId(null);
          onUpdateSearch({ board: nextBoard });
        }}
      />

      {/* Per-column '+' Contact Picker (F12) */}
      <ContactPickerDialog
        open={!!pickerTarget}
        onOpenChange={(o) => !o && setPickerTarget(null)}
        board={activeBoard}
        targetColumn={pickerTarget}
        boardCardsByPersonId={pickerExistingMap}
      />

      {/* Take off the board / Revisit Timer Dialog (F13) */}
      <TakeOffBoardDialog
        target={takeOffTarget?.target ?? null}
        initialOutcome={takeOffTarget?.initialOutcome}
        onOpenChange={(o) => !o && setTakeOffTarget(null)}
      />

      {/* Interactive Hotspots & Conversion Breakdown Dialog (F11) */}
      <HotspotsDialog
        open={hotspotsOpen}
        onOpenChange={setHotspotsOpen}
        board={activeBoard}
        scope={activeScope}
        periodDays={periodDays}
        onPeriodChange={setPeriodDays}
        columns={boardData?.columns ?? []}
        initialFocus={conversionFocus}
      />

      {/* Customize steps & conversion targets dialog */}
      <CustomizeStepsDialog
        open={stepsDialogOpen}
        onOpenChange={setStepsDialogOpen}
        kind={activeBoard}
      />
    </div>
  );
}

function NoPipeline() {
  return (
    <div className="mx-auto grid w-full max-w-lg px-4 py-10">
      <EmptyState
        className="border border-line bg-surface"
        icon={<Lock />}
        title="Your pipeline opens when you register"
        body="As a candidate you follow the Getting Started path; once you register as an apprentice, your Customer Pipeline opens here."
      />
    </div>
  );
}

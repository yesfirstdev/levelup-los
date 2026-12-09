import { useMemo, useState } from "react";
import { ArchiveRestore, ArrowRightLeft, ArrowUpDown, Search } from "lucide-react";
import { EmptyState, RatingChip, Sensitive, TierBadge, ToneChip } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  isRevisitOutcomeColumn,
  useCurrentUser,
  type BoardCard,
  type BoardColumn,
  type BoardKind,
  type PipelineColumn,
} from "@/data";
import { localDate } from "@/lib/dates";
import { ageLong, plural } from "./format";
import { MoveMenu } from "./moveCard";
import type { TakeOffBoardTarget } from "./TakeOffBoardDialog";

const HEAT_RANK: Record<string, number> = {
  hot: 0,
  warm: 1,
  cold: 2,
};

const TIER_RANK: Record<string, number> = {
  A: 0,
  B: 1,
  C: 2,
};

type SortKey = "heat" | "name" | "tier" | "stage" | "days";

export interface ListViewProps {
  board: BoardKind;
  columns: BoardColumn<string>[];
  allColumns: PipelineColumn<string>[];
  bands?: readonly { id: string; label: string }[];
  readOnly?: boolean;
  onOpenCard: (card: BoardCard, columnLabel: string) => void;
  onMove: (card: BoardCard, toColumn: string) => void;
  onTakeOffBoard: (target: TakeOffBoardTarget) => void;
}

interface ListRow {
  card: BoardCard;
  columnId: string;
  columnLabel: string;
  isRevisitDue: boolean;
}

export function ListView({
  board,
  columns,
  allColumns,
  bands,
  readOnly = false,
  onOpenCard,
  onMove,
  onTakeOffBoard,
}: ListViewProps) {
  const me = useCurrentUser();
  const [query, setQuery] = useState("");
  const [colFilter, setColFilter] = useState<string>("all");
  const [sortKey, setSortKey] = useState<SortKey>("heat");
  const [sortAsc, setSortAsc] = useState(true);

  const today = localDate();

  // Deduplicate by personId (a card due for revisit appears in both `revisit` virtual column
  // and its underlying outcome column; keep the underlying column label and flag `isRevisitDue`).
  const allRows = useMemo<ListRow[]>(() => {
    const byId = new Map<string, ListRow>();
    const dueIds = new Set<string>();
    for (const col of columns) {
      if (col.column.id === "revisit") {
        for (const card of col.cards) dueIds.add(card.personId);
        continue;
      }
      for (const card of col.cards) {
        const due =
          dueIds.has(card.personId) ||
          (isRevisitOutcomeColumn(card.column) &&
            card.revisitAt != null &&
            card.revisitAt.slice(0, 10) <= today);
        byId.set(card.personId, {
          card,
          columnId: col.column.id,
          columnLabel: col.column.label,
          isRevisitDue: due,
        });
      }
    }
    const revisitCol = columns.find((c) => c.column.id === "revisit");
    if (revisitCol) {
      for (const card of revisitCol.cards) {
        if (!byId.has(card.personId)) {
          byId.set(card.personId, {
            card,
            columnId: card.column,
            columnLabel: revisitCol.column.label,
            isRevisitDue: true,
          });
        }
      }
    }
    return [...byId.values()];
  }, [columns, today]);

  const filteredRows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = allRows.filter((row) => {
      if (colFilter === "revisit" && !row.isRevisitDue) return false;
      if (colFilter !== "all" && colFilter !== "revisit" && row.columnId !== colFilter) {
        return false;
      }
      if (!q) return true;
      return (
        row.card.name.toLowerCase().includes(q) ||
        row.columnLabel.toLowerCase().includes(q) ||
        (row.card.source ?? "").toLowerCase().includes(q) ||
        (row.card.revisitNote ?? "").toLowerCase().includes(q) ||
        (row.card.ownerName ?? "").toLowerCase().includes(q)
      );
    });

    const dir = sortAsc ? 1 : -1;
    return [...list].sort((a, b) => {
      if (sortKey === "name") {
        return a.card.name.localeCompare(b.card.name) * dir;
      }
      if (sortKey === "tier") {
        const ra = a.card.listTier ? (TIER_RANK[a.card.listTier] ?? 9) : 9;
        const rb = b.card.listTier ? (TIER_RANK[b.card.listTier] ?? 9) : 9;
        if (ra !== rb) return (ra - rb) * dir;
      } else if (sortKey === "stage") {
        const cmp = a.columnLabel.localeCompare(b.columnLabel);
        if (cmp !== 0) return cmp * dir;
      } else if (sortKey === "days") {
        if (a.card.days !== b.card.days) {
          return (a.card.days - b.card.days) * dir;
        }
      } else {
        const ha = a.card.rating ? (HEAT_RANK[a.card.rating] ?? 9) : 9;
        const hb = b.card.rating ? (HEAT_RANK[b.card.rating] ?? 9) : 9;
        if (ha !== hb) return (ha - hb) * dir;
      }
      return a.card.name.localeCompare(b.card.name);
    });
  }, [allRows, colFilter, query, sortAsc, sortKey]);

  const toggleSort = (next: SortKey) => {
    if (sortKey === next) {
      setSortAsc((prev) => !prev);
      return;
    }
    setSortKey(next);
    setSortAsc(true);
  };

  if (allRows.length === 0) {
    return (
      <EmptyState
        title="No contacts on this board yet"
        body="Use + on any column in Board view to add a contact here."
      />
    );
  }

  return (
    <section aria-label="Pipeline list view" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="relative min-w-0 flex-1 sm:max-w-xs">
          <Search
            className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
            aria-hidden="true"
          />
          <Input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter by name, stage, or note…"
            aria-label="Filter pipeline list"
            className="h-9 pl-8"
          />
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Filter by stage"
            value={colFilter}
            onChange={(e) => setColFilter(e.target.value)}
            className="h-9 rounded-md border border-line bg-surface px-2.5 text-xs text-foreground outline-none focus-visible:border-ring"
          >
            <option value="all">All stages ({plural(allRows.length, "contact")})</option>
            {columns.map((c) => (
              <option key={c.column.id} value={c.column.id}>
                {c.column.label} ({c.cards.length})
              </option>
            ))}
          </select>
        </div>
      </div>

      {filteredRows.length === 0 ? (
        <p className="rounded-xl border border-dashed border-line bg-surface p-6 text-center text-sm text-muted-foreground">
          No contacts match this filter.
        </p>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-line bg-surface">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>
                  <button
                    type="button"
                    onClick={() => toggleSort("name")}
                    className="inline-flex items-center gap-1 font-medium text-foreground"
                  >
                    Name
                    <ArrowUpDown className="h-3 w-3 text-muted-foreground" />
                  </button>
                </TableHead>
                <TableHead>
                  <button
                    type="button"
                    onClick={() => toggleSort("tier")}
                    className="inline-flex items-center gap-1 font-medium text-foreground"
                  >
                    Tier
                    <ArrowUpDown className="h-3 w-3 text-muted-foreground" />
                  </button>
                </TableHead>
                <TableHead>
                  <button
                    type="button"
                    onClick={() => toggleSort("heat")}
                    className="inline-flex items-center gap-1 font-medium text-foreground"
                  >
                    Heat
                    <ArrowUpDown className="h-3 w-3 text-muted-foreground" />
                  </button>
                </TableHead>
                <TableHead>
                  <button
                    type="button"
                    onClick={() => toggleSort("stage")}
                    className="inline-flex items-center gap-1 font-medium text-foreground"
                  >
                    Stage
                    <ArrowUpDown className="h-3 w-3 text-muted-foreground" />
                  </button>
                </TableHead>
                <TableHead>Revisit</TableHead>
                <TableHead className="text-right">
                  <button
                    type="button"
                    onClick={() => toggleSort("days")}
                    className="inline-flex items-center gap-1 font-medium text-foreground"
                  >
                    In stage
                    <ArrowUpDown className="h-3 w-3 text-muted-foreground" />
                  </button>
                </TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {filteredRows.map(({ card, columnId, columnLabel, isRevisitDue }) => {
                const isRegistered = board === "recruiting" && card.column === "registered";
                const canEdit = !readOnly && (card.canEdit ?? true) && !isRegistered;
                const isMine = card.ownerId === me.personId;

                return (
                  <TableRow
                    key={card.personId}
                    data-heat={card.rating ?? undefined}
                    className="cursor-pointer hover:bg-surface-2/60"
                    onClick={() => onOpenCard(card, columnLabel)}
                  >
                    <TableCell className="font-medium text-foreground">
                      <div className="flex flex-col">
                        <Sensitive kind="name">{card.name}</Sensitive>
                        {card.ownerName && !isMine ? (
                          <span className="text-[11px] font-normal text-muted-foreground">
                            <Sensitive kind="name">{card.ownerName}</Sensitive>
                          </span>
                        ) : null}
                      </div>
                    </TableCell>
                    <TableCell>
                      {card.listTier ? (
                        <TierBadge tier={card.listTier} />
                      ) : (
                        <span className="text-xs text-muted-foreground">–</span>
                      )}
                    </TableCell>
                    <TableCell>
                      {card.rating ? (
                        <RatingChip rating={card.rating} />
                      ) : (
                        <span className="text-xs text-muted-foreground">–</span>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1">
                        <ToneChip tone="neutral">{columnLabel}</ToneChip>
                        {isRevisitDue ? <ToneChip tone="warn">Due</ToneChip> : null}
                      </div>
                    </TableCell>
                    <TableCell className="max-w-[200px] text-xs text-muted-foreground">
                      {card.column === "do_not_contact" ? (
                        <span className="text-muted-foreground">Never</span>
                      ) : card.revisitAt ? (
                        <div className="flex flex-col">
                          <span className="tabular-nums">{card.revisitAt.slice(0, 10)}</span>
                          {card.revisitNote ? (
                            <span className="truncate text-[11px] text-muted-foreground">
                              <Sensitive kind="note">{card.revisitNote}</Sensitive>
                            </span>
                          ) : null}
                        </div>
                      ) : (
                        <span className="text-muted-foreground">–</span>
                      )}
                    </TableCell>
                    <TableCell className="text-right text-xs tabular-nums text-muted-foreground">
                      {ageLong(card.days)}
                    </TableCell>
                    <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                      {canEdit ? (
                        <div className="inline-flex items-center justify-end gap-1">
                          <MoveMenu
                            columns={allColumns}
                            bands={bands}
                            current={columnId}
                            onMove={(to) => onMove(card, to)}
                          >
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              className="h-7 gap-1 px-2 text-xs"
                            >
                              <ArrowRightLeft className="h-3 w-3" />
                              Move
                            </Button>
                          </MoveMenu>
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            className="h-7 w-7"
                            aria-label={`Take ${card.name} off the board`}
                            title="Take off the board"
                            onClick={() =>
                              onTakeOffBoard({
                                board,
                                personId: card.personId,
                                name: card.name,
                                currentColumn: card.column,
                                revisitAt: card.revisitAt ?? null,
                                revisitNote: card.revisitNote ?? null,
                              })
                            }
                          >
                            <ArchiveRestore className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      ) : (
                        <span className="text-xs text-muted-foreground">View</span>
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}

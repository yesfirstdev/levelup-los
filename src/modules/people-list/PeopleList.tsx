import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "@tanstack/react-router";
import { Archive, Contact, Download, Info, ListChecks, Plus, SearchX, Users } from "lucide-react";
import { EmptyState, PageHeader, SectionCard, useIsDesktop } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { useCurrentUser, useUnlocks } from "@/data";
import { cn } from "@/lib/utils";
import { AddPersonDialog } from "./AddPersonDialog";
import { BulkBar } from "./BulkBar";
import { exportRowsCsv } from "./exportCsv";
import {
  DEFAULT_FILTERS,
  SORT_OPTIONS,
  activeFilterCount,
  attentionCounts as countAttention,
  baseFilter,
  filterRows,
  filtersFromSearch,
  inSegment,
  plural,
  searchFromFilters,
  selectableRows,
  selectedShown,
  shownSelection,
  stageCounts as countStages,
  toggleAllShown,
  toggleSelected,
  usePeopleRows,
  type Filters,
  type PeopleSearch,
  type PersonRow,
  type Segment,
} from "./model";
import { PeopleCards } from "./PeopleCards";
import { PeopleTable } from "./PeopleTable";
import { DesktopToolbar, PhoneToolbar } from "./Toolbar";

const PAGE =
  "mx-auto grid w-full max-w-[1400px] content-start gap-4 px-4 py-5 lg:px-[26px] lg:py-[22px]";

/**
 * The People page: Contacts (unified contacts, prospects, customers, and Archived view)
 * and Team (IBOs). New apprentices without a sponsored downline get Contacts-only.
 */
export function PeopleList({
  search,
  onSearch,
}: {
  search: PeopleSearch;
  onSearch: (next: PeopleSearch) => void;
}) {
  const user = useCurrentUser();
  const canSeeTeam = useUnlocks().can.team;
  const desktop = useIsDesktop();
  const { rows, customerStatusOptions, recruitingColumnOptions } = usePeopleRows();
  const router = useRouter();
  const preloadedProfile = useRef(false);

  const { segment: parsedSegment, filters: parsedFilters } = useMemo(
    () => filtersFromSearch(search),
    [search],
  );
  const segment: Segment = canSeeTeam ? parsedSegment : "contacts";
  const filters: Filters = useMemo(
    () =>
      canSeeTeam || parsedSegment === "contacts"
        ? parsedFilters
        : { ...parsedFilters, stages: [], sort: "name" },
    [canSeeTeam, parsedSegment, parsedFilters],
  );

  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [selecting, setSelecting] = useState(false);
  const [add, setAdd] = useState<{ open: boolean; path: "contact" | "team"; key: number }>({
    open: false,
    path: "contact",
    key: 0,
  });

  const setFilters = (patch: Partial<Filters>) =>
    onSearch(searchFromFilters(segment, { ...filters, ...patch }));
  const changeSegment = (s: Segment) => {
    if (!canSeeTeam || s === segment) return;
    setSelected(new Set());
    onSearch(
      searchFromFilters(s, {
        ...filters,
        scope: "team",
        stages: [],
        tiers: [],
        ratings: [],
        customerStatus: null,
        recruitingStatus: null,
        minLtv: null,
        minMonthly: null,
        archived: false,
        locations: [],
        sort: SORT_OPTIONS[s].some((o) => o.value === filters.sort) ? filters.sort : "name",
      }),
    );
  };
  const clearFilters = () =>
    onSearch(
      searchFromFilters(segment, {
        ...DEFAULT_FILTERS,
        scope: filters.scope,
        archived: filters.archived,
        sort: DEFAULT_FILTERS.sort,
      }),
    );

  const segmentRows = useMemo(
    () =>
      rows.filter(
        (r) =>
          inSegment(r, segment, segment === "contacts" && filters.archived) &&
          (segment !== "contacts" || filters.scope !== "mine" || !!r.isMine),
      ),
    [rows, segment, filters.archived, filters.scope],
  );
  const activeContactCount = rows.filter(
    (r) => inSegment(r, "contacts", false) && (filters.scope !== "mine" || !!r.isMine),
  ).length;
  const archivedCount = rows.filter(
    (r) => inSegment(r, "contacts", true) && (filters.scope !== "mine" || !!r.isMine),
  ).length;
  const teamMemberCount = rows.filter((r) => inSegment(r, "team") && !r.isSelf).length;
  const teamCount = rows.filter((r) => inSegment(r, "team")).length;

  const base = useMemo(() => baseFilter(rows, segment, filters), [rows, segment, filters]);
  const stageCounts = useMemo(() => countStages(base), [base]);
  const attentionCounts = useMemo(
    () => countAttention(rows, segment, filters),
    [rows, segment, filters],
  );
  const locations = useMemo(
    () =>
      [
        ...new Set(segmentRows.map((r) => r.person.location).filter((l): l is string => !!l)),
      ].sort(),
    [segmentRows],
  );
  const visibleRows = useMemo(() => filterRows(rows, segment, filters), [rows, segment, filters]);
  useEffect(() => {
    if (preloadedProfile.current || visibleRows.length === 0) return;
    preloadedProfile.current = true;
    void router.preloadRoute({ to: "/people/$id", params: { id: visibleRows[0].person.id } });
  }, [router, visibleRows]);
  const selectedRows = selectedShown(selected, visibleRows);
  const allState = shownSelection(selected, visibleRows);

  const toggle = (id: string) => setSelected((s) => toggleSelected(s, id));
  const toggleAll = () => setSelected((s) => toggleAllShown(s, visibleRows));
  const startSelecting = (id: string) => {
    setSelecting(true);
    setSelected((s) => (s.has(id) ? s : toggleSelected(s, id)));
  };
  const clearSelection = () => {
    setSelected(new Set());
    setSelecting(false);
  };
  const openAdd = (path: "contact" | "team") =>
    setAdd((a) => ({ open: true, path, key: a.key + 1 }));
  const filtersActive =
    filters.q.trim() !== "" ||
    activeFilterCount({ ...filters, sort: DEFAULT_FILTERS.sort }, segment) > 0;

  const toolbarProps = {
    segment,
    onSegment: changeSegment,
    canSeeTeam,
    segmentCounts: { contacts: activeContactCount, team: teamCount },
    archivedCount,
    filters,
    setFilters,
    onClearFilters: clearFilters,
    stageCounts,
    attentionCounts,
    customerStatusOptions,
    recruitingColumnOptions,
    locations,
    resultCount: visibleRows.length,
  };

  let body: React.ReactNode;
  if (segment === "contacts" && filters.archived && segmentRows.length === 0) {
    body = (
      <EmptyState
        icon={<Archive />}
        title="No archived contacts"
        body="Contacts you archive stay hidden from your active list while keeping their purchase and activity history."
        action={
          <Button variant="outline" onClick={() => setFilters({ archived: false })}>
            Back to active
          </Button>
        }
      />
    );
  } else if (segment === "contacts" && segmentRows.length === 0) {
    body = (
      <EmptyState
        icon={<Contact />}
        title="No contacts yet"
        body="Add people you know, prospects, and customers in one place."
        action={
          <Button onClick={() => openAdd("contact")}>
            <Plus /> Add contact
          </Button>
        }
      />
    );
  } else if (visibleRows.length === 0) {
    body = (
      <EmptyState
        icon={<SearchX />}
        title={segment === "contacts" ? "No contacts match" : "No team members match"}
        body="Try a different search, or clear the filters to see everyone again."
        action={
          <Button variant="outline" onClick={clearFilters}>
            Clear filters
          </Button>
        }
      />
    );
  } else if (desktop) {
    body = (
      <PeopleTable
        rows={visibleRows}
        segment={segment}
        viewerId={user.personId}
        selected={selected}
        onToggle={toggle}
        onToggleAll={toggleAll}
      />
    );
  } else {
    body = (
      <PeopleCards
        rows={visibleRows}
        viewerId={user.personId}
        selecting={selecting}
        selected={selected}
        onToggle={toggle}
        onLongPress={startSelecting}
      />
    );
  }

  const showTeamHint =
    segment === "team" && teamMemberCount === 0 && !filtersActive && visibleRows.length > 0;
  const listLabel = `${visibleRows.length} ${
    segment === "contacts"
      ? visibleRows.length === 1
        ? "contact"
        : "contacts"
      : visibleRows.length === 1
        ? "person"
        : "people"
  }`;

  const subtitle = canSeeTeam
    ? `${plural(activeContactCount, "contact")} · ${
        teamMemberCount ? `${teamMemberCount} on your team` : "No team members yet"
      }`
    : plural(activeContactCount, "contact");

  return (
    <div className={PAGE}>
      <PageHeader
        title="People"
        subtitle={subtitle}
        actions={
          <>
            <Button
              variant="outline"
              onClick={() =>
                exportRowsCsv(visibleRows, segment === "contacts" ? "contacts" : "team")
              }
              aria-label="Export CSV"
            >
              <Download />
              <span className="hidden sm:inline">Export</span>
            </Button>
            <Button onClick={() => openAdd(segment === "contacts" ? "contact" : "team")}>
              <Plus /> {segment === "contacts" ? "Add contact" : "Add team member"}
            </Button>
          </>
        }
      />

      {desktop ? (
        <SectionCard className="gap-4">
          <DesktopToolbar {...toolbarProps} />
          {visibleRows.length > 0 && (
            <p className="-mb-1 text-[12px] text-muted-foreground" aria-live="polite">
              {filtersActive ? `${listLabel} match` : `Showing ${listLabel}`}
              {selectedRows.length > 0 && ` · ${selectedRows.length} selected`}
            </p>
          )}
          {body}
        </SectionCard>
      ) : (
        <>
          <PhoneToolbar {...toolbarProps} />
          {visibleRows.length > 0 && (
            <div className="-mb-1 flex items-center justify-between gap-2">
              <p
                className="min-w-0 truncate text-[12.5px] text-muted-foreground"
                aria-live="polite"
              >
                {selecting ? `${selectedRows.length} of ${listLabel} selected` : listLabel}
              </p>
              <div className="flex shrink-0 items-center gap-1">
                {selecting && selectableRows(visibleRows).length > 0 && (
                  <Button size="sm" variant="ghost" onClick={toggleAll}>
                    {allState === "all" ? "Clear all" : "Select all"}
                  </Button>
                )}
                <Button
                  size="sm"
                  variant={selecting ? "soft" : "ghost"}
                  onClick={() => (selecting ? clearSelection() : setSelecting(true))}
                  aria-pressed={selecting}
                >
                  <ListChecks />
                  {selecting ? "Done" : "Select"}
                </Button>
              </div>
            </div>
          )}
          {body}
        </>
      )}

      {showTeamHint && (
        <div className="flex items-start gap-2.5 rounded-card bg-info-soft px-4 py-3 text-[13px] text-info-ink">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <p>
            Your team starts here. When someone you sponsor registers, they&rsquo;ll appear here.{" "}
            <button
              type="button"
              onClick={() => openAdd("team")}
              className="rounded-sm font-semibold underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-ring"
            >
              Add a team member
            </button>
          </p>
        </div>
      )}

      {selectedRows.length > 0 && (
        <BulkBar
          rows={selectedRows}
          segment={segment}
          people={rows.map((r) => r.person)}
          viewerId={user.personId}
          shownCount={selectableRows(visibleRows).length}
          onSelectAll={allState === "all" ? undefined : toggleAll}
          onClear={clearSelection}
        />
      )}

      <AddPersonDialog
        open={add.open}
        onOpenChange={(open) => setAdd((a) => ({ ...a, open }))}
        defaultPath={add.path}
        formKey={add.key}
      />
    </div>
  );
}

/** Candidates only see their own record. */
export function CandidatePeople() {
  const user = useCurrentUser();
  const { rows } = usePeopleRows();
  const self: PersonRow[] = rows.filter((r) => r.isSelf);
  return (
    <div className={cn(PAGE, "max-w-3xl")}>
      <PageHeader title="People" subtitle="Just you for now" />
      {self.length > 0 ? (
        <PeopleCards
          rows={self}
          viewerId={user.personId}
          selecting={false}
          selected={new Set()}
          onToggle={() => {}}
        />
      ) : (
        <EmptyState title="Your record isn't set up yet" body="Ask your sponsor to add you." />
      )}
      <div className="flex items-start gap-3 rounded-card border border-line bg-card px-4 py-4">
        <span className="grid size-8 shrink-0 place-items-center rounded-[9px] bg-info-soft text-info-ink">
          <Users className="size-4" aria-hidden="true" />
        </span>
        <div className="grid gap-1">
          <p className="text-[13.5px] font-semibold">Your team will show up here</p>
          <p className="text-[13px] text-muted-foreground">
            As a candidate you see only your own record. Once you start your business, your contacts
            and team members will appear on this page.
          </p>
        </div>
      </div>
    </div>
  );
}

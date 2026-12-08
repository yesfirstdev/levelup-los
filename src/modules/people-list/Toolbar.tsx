import { useState } from "react";
import { AlertTriangle, ChevronDown, Search, SlidersHorizontal, X } from "lucide-react";
import { StageFilterChips } from "@/components/filters/StageFilterChips";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { LIST_TIER_LABEL, Sensitive } from "@/components/brand";
import { RATING_LABEL } from "@/data";
import { toggleInList } from "@/lib/searchList";
import { sensitiveIf } from "@/lib/sensitive";
import { cn } from "@/lib/utils";
import {
  ATTENTION_OPTIONS,
  DEFAULT_FILTERS,
  RATING_KEYS,
  SORT_OPTIONS,
  TEAM_STAGE_KEYS,
  TIER_KEYS,
  activeFilterCount,
  toggleAttention,
  type AttentionFilter,
  type ContactsScope,
  type CustomerStatusFilter,
  type Filters,
  type RatingFilter,
  type Segment,
  type SortKey,
  type StageFilter,
  type TierFilter,
} from "./model";
import { stageChipLook } from "./stageLook";

export interface ToolbarProps {
  segment: Segment;
  onSegment: (s: Segment) => void;
  canSeeTeam: boolean;
  segmentCounts: Record<Segment, number>;
  archivedCount: number;
  filters: Filters;
  setFilters: (patch: Partial<Filters>) => void;
  onClearFilters: () => void;
  stageCounts: Record<StageFilter, number>;
  attentionCounts: Record<AttentionFilter, number>;
  customerStatusOptions: { value: CustomerStatusFilter; label: string }[];
  recruitingColumnOptions: { value: string; label: string }[];
  locations: string[];
  resultCount: number;
}

const FOCUS = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring";

function SegmentedControl({
  segment,
  onSegment,
  counts,
  className,
}: {
  segment: Segment;
  onSegment: (s: Segment) => void;
  counts: Record<Segment, number>;
  className?: string;
}) {
  const items: { value: Segment; label: string }[] = [
    { value: "contacts", label: "Contacts" },
    { value: "team", label: "Team (IBOs)" },
  ];
  return (
    <div
      role="group"
      aria-label="People section"
      className={cn("grid grid-cols-2 gap-0.5 rounded-[10px] bg-surface-2 p-[3px]", className)}
    >
      {items.map((it) => {
        const on = segment === it.value;
        return (
          <button
            key={it.value}
            type="button"
            aria-pressed={on}
            onClick={() => onSegment(it.value)}
            className={cn(
              "inline-flex items-center justify-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12.5px] font-semibold text-muted-foreground transition-colors hover:text-foreground",
              on && "bg-surface text-foreground shadow-xs",
              FOCUS,
            )}
          >
            {it.label}
            <span className="tabular-nums text-faint">{counts[it.value]}</span>
          </button>
        );
      })}
    </div>
  );
}

function ArchivedToggle({
  archived,
  archivedCount,
  onChange,
}: {
  archived: boolean;
  archivedCount: number;
  onChange: (next: boolean) => void;
}) {
  return (
    <div
      role="group"
      aria-label="Contact status view"
      className="inline-grid grid-cols-2 gap-0.5 rounded-[10px] bg-surface-2 p-[3px]"
    >
      <button
        type="button"
        aria-pressed={!archived}
        onClick={() => onChange(false)}
        className={cn(
          "rounded-lg px-2.5 py-1 text-[12px] font-semibold text-muted-foreground transition-colors hover:text-foreground",
          !archived && "bg-surface text-foreground shadow-xs",
          FOCUS,
        )}
      >
        Active
      </button>
      <button
        type="button"
        aria-pressed={archived}
        onClick={() => onChange(true)}
        className={cn(
          "inline-flex items-center justify-center gap-1 rounded-lg px-2.5 py-1 text-[12px] font-semibold text-muted-foreground transition-colors hover:text-foreground",
          archived && "bg-surface text-foreground shadow-xs",
          FOCUS,
        )}
      >
        Archived
        {archivedCount > 0 && <span className="tabular-nums text-faint">{archivedCount}</span>}
      </button>
    </div>
  );
}

function ContactsScopeToggle({
  scope,
  onChange,
}: {
  scope: ContactsScope;
  onChange: (next: ContactsScope) => void;
}) {
  return (
    <div
      role="group"
      aria-label="Contacts scope"
      className="inline-grid grid-cols-2 gap-0.5 rounded-[10px] bg-surface-2 p-[3px]"
    >
      <button
        type="button"
        aria-pressed={scope === "team"}
        onClick={() => onChange("team")}
        className={cn(
          "rounded-lg px-2.5 py-1 text-[12px] font-semibold text-muted-foreground transition-colors hover:text-foreground",
          scope === "team" && "bg-surface text-foreground shadow-xs",
          FOCUS,
        )}
      >
        Team
      </button>
      <button
        type="button"
        aria-pressed={scope === "mine"}
        onClick={() => onChange("mine")}
        className={cn(
          "rounded-lg px-2.5 py-1 text-[12px] font-semibold text-muted-foreground transition-colors hover:text-foreground",
          scope === "mine" && "bg-surface text-foreground shadow-xs",
          FOCUS,
        )}
      >
        Personal
      </button>
    </div>
  );
}

function AttentionToggle({
  value,
  onChange,
  count,
}: {
  value: AttentionFilter[];
  onChange: (v: AttentionFilter[]) => void;
  count: number;
}) {
  const on = value.length > 0;
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={() => onChange(on ? [] : ["any"])}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11.5px] font-semibold transition-colors",
        on
          ? "border-transparent bg-warn-soft text-warn-ink"
          : "border-line text-muted-foreground hover:border-foreground/30 hover:text-foreground",
        FOCUS,
      )}
    >
      <AlertTriangle className="size-3.5" aria-hidden="true" />
      Needs attention
      <span className={cn("tabular-nums", on ? "opacity-80" : "text-faint")}>{count}</span>
    </button>
  );
}

function reasonsLabel(value: AttentionFilter[]): string {
  if (!value.length || value.includes("any")) return "Any reason";
  if (value.length === 1) return ATTENTION_OPTIONS.find((o) => o.value === value[0])!.label;
  return `${value.length} reasons`;
}

function AttentionReasons({
  value,
  onChange,
  counts,
}: {
  value: AttentionFilter[];
  onChange: (v: AttentionFilter[]) => void;
  counts: Record<AttentionFilter, number>;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          className="h-8 min-w-[165px] justify-between text-xs font-normal"
          aria-label={`Attention reasons: ${reasonsLabel(value)}`}
        >
          {reasonsLabel(value)}
          <ChevronDown className="opacity-50" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56">
        {ATTENTION_OPTIONS.map((o) => (
          <DropdownMenuCheckboxItem
            key={o.value}
            checked={value.includes(o.value)}
            onCheckedChange={() => {
              const next = toggleAttention(value, o.value);
              onChange(next.length ? next : ["any"]);
            }}
            onSelect={(e) => e.preventDefault()}
          >
            <span className="flex-1">{o.label}</span>
            <span className="tabular-nums text-faint">{counts[o.value]}</span>
          </DropdownMenuCheckboxItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function TierSelect({
  value,
  onChange,
  className,
}: {
  value: TierFilter[];
  onChange: (v: TierFilter[]) => void;
  className?: string;
}) {
  const current = value[0] ?? "all";
  return (
    <Select value={current} onValueChange={(v) => onChange(v === "all" ? [] : [v as TierFilter])}>
      <SelectTrigger className={cn("h-8 text-xs", className)} aria-label="List tier">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All tiers</SelectItem>
        {TIER_KEYS.map((t) => (
          <SelectItem key={t} value={t}>
            {LIST_TIER_LABEL[t]}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function HeatSelect({
  value,
  onChange,
  className,
}: {
  value: RatingFilter[];
  onChange: (v: RatingFilter[]) => void;
  className?: string;
}) {
  const current = value[0] ?? "all";
  return (
    <Select value={current} onValueChange={(v) => onChange(v === "all" ? [] : [v as RatingFilter])}>
      <SelectTrigger className={cn("h-8 text-xs", className)} aria-label="Heat">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All heat</SelectItem>
        {RATING_KEYS.map((r) => (
          <SelectItem key={r} value={r}>
            {RATING_LABEL[r]}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function CustomerStatusSelect({
  value,
  options,
  onChange,
  className,
}: {
  value: CustomerStatusFilter | null;
  options: { value: CustomerStatusFilter; label: string }[];
  onChange: (v: CustomerStatusFilter | null) => void;
  className?: string;
}) {
  return (
    <Select
      value={value ?? "all"}
      onValueChange={(v) => onChange(v === "all" ? null : (v as CustomerStatusFilter))}
    >
      <SelectTrigger className={cn("h-8 text-xs", className)} aria-label="Customer status">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All customer statuses</SelectItem>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function RecruitingStatusSelect({
  value,
  options,
  onChange,
  className,
}: {
  value: string | null;
  options: { value: string; label: string }[];
  onChange: (v: string | null) => void;
  className?: string;
}) {
  return (
    <Select value={value ?? "all"} onValueChange={(v) => onChange(v === "all" ? null : v)}>
      <SelectTrigger className={cn("h-8 text-xs", className)} aria-label="Recruiting status">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All recruiting statuses</SelectItem>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function LtvSelect({
  value,
  onChange,
  className,
}: {
  value: number | null;
  onChange: (v: number | null) => void;
  className?: string;
}) {
  const current = value === null ? "all" : value > 0 && value < 1 ? "paying" : String(value);
  return (
    <Select
      value={current}
      onValueChange={(v) => {
        if (v === "all") onChange(null);
        else if (v === "paying") onChange(0.01);
        else onChange(Number(v));
      }}
    >
      <SelectTrigger className={cn("h-8 text-xs", className)} aria-label="LTV / Spend">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">Any LTV</SelectItem>
        <SelectItem value="paying">Has purchases</SelectItem>
        <SelectItem value="50">$50+</SelectItem>
        <SelectItem value="100">$100+</SelectItem>
        <SelectItem value="250">$250+</SelectItem>
      </SelectContent>
    </Select>
  );
}

function MonthlyAvgSelect({
  value,
  onChange,
  className,
}: {
  value: number | null;
  onChange: (v: number | null) => void;
  className?: string;
}) {
  const current = value === null ? "all" : value > 0 && value < 1 ? "paying" : String(value);
  return (
    <Select
      value={current}
      onValueChange={(v) => {
        if (v === "all") onChange(null);
        else if (v === "paying") onChange(0.01);
        else onChange(Number(v));
      }}
    >
      <SelectTrigger className={cn("h-8 text-xs", className)} aria-label="Monthly avg">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All monthly avg</SelectItem>
        <SelectItem value="paying">Has spend</SelectItem>
        <SelectItem value="50">$50+/mo</SelectItem>
        <SelectItem value="100">$100+/mo</SelectItem>
        <SelectItem value="250">$250+/mo</SelectItem>
      </SelectContent>
    </Select>
  );
}

function SortSelect({
  segment,
  value,
  onChange,
  className,
}: {
  segment: Segment;
  value: SortKey;
  onChange: (v: SortKey) => void;
  className?: string;
}) {
  return (
    <Select value={value} onValueChange={(v) => onChange(v as SortKey)}>
      <SelectTrigger className={cn("h-9 text-[12.5px]", className)} aria-label="Sort by">
        <span className="flex min-w-0 items-center gap-1.5 truncate">
          <span className="mr-1 text-muted-foreground">Sort:</span>
          <SelectValue />
        </span>
      </SelectTrigger>
      <SelectContent>
        {SORT_OPTIONS[segment].map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function locationsLabel(value: string[]): string {
  if (!value.length) return "All locations";
  return value.length === 1 ? value[0] : `${value.length} locations`;
}

function LocationPicker({
  value,
  onChange,
  locations,
  className,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  locations: string[];
  className?: string;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          className={cn("h-9 justify-between text-[12.5px] font-normal", className)}
          aria-label={`Location: ${locationsLabel(value)}`}
        >
          <span className="truncate" {...sensitiveIf(value.length > 0, "address")}>
            {locationsLabel(value)}
          </span>
          <ChevronDown className="opacity-50" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-h-80 w-60 overflow-y-auto">
        <DropdownMenuCheckboxItem
          checked={value.length === 0}
          onCheckedChange={() => onChange([])}
          onSelect={(e) => e.preventDefault()}
        >
          All locations
        </DropdownMenuCheckboxItem>
        <DropdownMenuSeparator />
        {locations.map((l) => (
          <DropdownMenuCheckboxItem
            key={l}
            checked={value.includes(l)}
            onCheckedChange={() => onChange(toggleInList(value, l, locations))}
            onSelect={(e) => e.preventDefault()}
          >
            <Sensitive kind="address">{l}</Sensitive>
          </DropdownMenuCheckboxItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function LocationChips({
  value,
  onChange,
  locations,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  locations: string[];
}) {
  return (
    <div role="group" aria-label="Location" className="flex flex-wrap gap-1.5">
      {[null, ...locations].map((l) => {
        const on = l === null ? value.length === 0 : value.includes(l);
        return (
          <button
            key={l ?? "all"}
            type="button"
            aria-pressed={on}
            onClick={() => onChange(l === null ? [] : toggleInList(value, l, locations))}
            className={cn(
              "inline-flex items-center rounded-full border px-2.5 py-1 text-[11.5px] font-semibold",
              on
                ? "border-foreground bg-foreground text-background"
                : "border-line text-muted-foreground",
              FOCUS,
            )}
          >
            {l ? <Sensitive kind="address">{l}</Sensitive> : "All"}
          </button>
        );
      })}
    </div>
  );
}

function SearchBox({
  value,
  onChange,
  segment,
  className,
  compact,
}: {
  value: string;
  onChange: (v: string) => void;
  segment: Segment;
  className?: string;
  compact?: boolean;
}) {
  const placeholder =
    segment === "contacts"
      ? compact
        ? "Search contacts"
        : "Search name, email, phone, how known, location"
      : compact
        ? "Search team"
        : "Search name, email, IBO#, location";
  return (
    <div className={cn("relative min-w-0", className)}>
      <Search
        className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-faint"
        aria-hidden="true"
      />
      <Input
        type="search"
        {...sensitiveIf(!!value, "name")}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        aria-label={segment === "contacts" ? "Search contacts" : "Search team"}
        className="h-9 pl-9 pr-8 text-[13px] [&::-webkit-search-cancel-button]:hidden"
      />
      {value && (
        <button
          type="button"
          onClick={() => onChange("")}
          aria-label="Clear search"
          className={cn(
            "absolute right-1.5 top-1/2 grid size-6 -translate-y-1/2 place-items-center rounded-md text-muted-foreground hover:bg-surface-2",
            FOCUS,
          )}
        >
          <X className="size-3.5" />
        </button>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Desktop toolbar (lg+)
// ---------------------------------------------------------------------------

export function DesktopToolbar(p: ToolbarProps) {
  const { segment, filters, setFilters } = p;
  const hasFilters =
    filters.q.trim() !== "" ||
    activeFilterCount({ ...filters, sort: DEFAULT_FILTERS.sort }, segment) > 0;

  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center gap-2">
        {p.canSeeTeam && (
          <SegmentedControl segment={segment} onSegment={p.onSegment} counts={p.segmentCounts} />
        )}
        <SearchBox
          value={filters.q}
          onChange={(q) => setFilters({ q })}
          segment={segment}
          className="w-[300px] max-w-full flex-[0_1_300px]"
        />
        {segment === "contacts" && p.canSeeTeam && (
          <ContactsScopeToggle scope={filters.scope} onChange={(scope) => setFilters({ scope })} />
        )}
        {segment === "contacts" && (
          <ArchivedToggle
            archived={filters.archived}
            archivedCount={p.archivedCount}
            onChange={(archived) => setFilters({ archived })}
          />
        )}
        <div className="ml-auto flex items-center gap-2">
          {p.locations.length > 1 && (
            <LocationPicker
              value={filters.locations}
              onChange={(locations) => setFilters({ locations })}
              locations={p.locations}
              className="w-[165px]"
            />
          )}
          <SortSelect
            segment={segment}
            value={filters.sort}
            onChange={(sort) => setFilters({ sort })}
            className="w-[215px]"
          />
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {segment === "team" ? (
          <>
            <StageFilterChips
              stages={TEAM_STAGE_KEYS}
              look={stageChipLook}
              value={filters.stages}
              onChange={(stages) => setFilters({ stages })}
              counts={p.stageCounts}
              total={p.stageCounts.all}
            />
            <span className="h-5 w-px bg-line" aria-hidden="true" />
          </>
        ) : (
          <>
            <TierSelect
              value={filters.tiers}
              onChange={(tiers) => setFilters({ tiers })}
              className="w-[140px]"
            />
            <HeatSelect
              value={filters.ratings}
              onChange={(ratings) => setFilters({ ratings })}
              className="w-[115px]"
            />
            <CustomerStatusSelect
              value={filters.customerStatus}
              options={p.customerStatusOptions}
              onChange={(customerStatus) => setFilters({ customerStatus })}
              className="w-[175px]"
            />
            <RecruitingStatusSelect
              value={filters.recruitingStatus}
              options={p.recruitingColumnOptions}
              onChange={(recruitingStatus) => setFilters({ recruitingStatus })}
              className="w-[185px]"
            />
            <LtvSelect
              value={filters.minLtv}
              onChange={(minLtv) => setFilters({ minLtv })}
              className="w-[135px]"
            />
            <MonthlyAvgSelect
              value={filters.minMonthly}
              onChange={(minMonthly) => setFilters({ minMonthly })}
              className="w-[155px]"
            />
          </>
        )}
        <AttentionToggle
          value={filters.attention}
          onChange={(attention) => setFilters({ attention })}
          count={p.attentionCounts.any}
        />
        {filters.attention.length > 0 && (
          <AttentionReasons
            value={filters.attention}
            onChange={(attention) => setFilters({ attention })}
            counts={p.attentionCounts}
          />
        )}
        {hasFilters && (
          <Button type="button" variant="ghost" size="sm" onClick={p.onClearFilters}>
            Clear filters
          </Button>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Phone toolbar (< lg)
// ---------------------------------------------------------------------------

export function PhoneToolbar(p: ToolbarProps) {
  const { segment, filters, setFilters } = p;
  const [open, setOpen] = useState(false);
  const active = activeFilterCount(filters, segment);

  return (
    <div className="grid gap-2.5">
      {p.canSeeTeam && (
        <SegmentedControl segment={segment} onSegment={p.onSegment} counts={p.segmentCounts} />
      )}
      <div className="flex gap-2">
        <SearchBox
          value={filters.q}
          onChange={(q) => setFilters({ q })}
          segment={segment}
          className="flex-1"
          compact
        />
        <Button
          variant="outline"
          className="h-9 shrink-0 px-3"
          onClick={() => setOpen(true)}
          aria-label={active ? `Filters, ${active} active` : "Filters"}
        >
          <SlidersHorizontal />
          Filters
          {active > 0 && (
            <span className="grid min-w-[18px] place-items-center rounded-full bg-primary px-1 text-[11px] leading-[18px] text-primary-foreground">
              {active}
            </span>
          )}
        </Button>
      </div>
      {segment === "contacts" ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {p.canSeeTeam && (
            <ContactsScopeToggle
              scope={filters.scope}
              onChange={(scope) => setFilters({ scope })}
            />
          )}
          <ArchivedToggle
            archived={filters.archived}
            archivedCount={p.archivedCount}
            onChange={(archived) => setFilters({ archived })}
          />
        </div>
      ) : (
        <StageFilterChips
          stages={TEAM_STAGE_KEYS}
          look={stageChipLook}
          value={filters.stages}
          onChange={(stages) => setFilters({ stages })}
          counts={p.stageCounts}
          total={p.stageCounts.all}
        />
      )}

      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent
          side="bottom"
          className="flex max-h-[88dvh] flex-col gap-0 rounded-t-card p-0 pb-safe"
        >
          <SheetHeader className="border-b border-line px-5 py-4 text-left">
            <SheetTitle className="text-base font-extrabold">Filter and sort</SheetTitle>
            <SheetDescription className="text-[12.5px]">
              {segment === "contacts"
                ? "Filter your contacts by closeness, heat, customer status, recruiting status or LTV."
                : "Your registered team members."}
            </SheetDescription>
          </SheetHeader>
          <div className="grid min-h-0 flex-1 content-start gap-5 overflow-y-auto px-5 py-4">
            {segment === "contacts" ? (
              <>
                <FieldBlock label="List tier">
                  <TierSelect
                    value={filters.tiers}
                    onChange={(tiers) => setFilters({ tiers })}
                    className="h-9 w-full"
                  />
                </FieldBlock>
                <FieldBlock label="Heat">
                  <HeatSelect
                    value={filters.ratings}
                    onChange={(ratings) => setFilters({ ratings })}
                    className="h-9 w-full"
                  />
                </FieldBlock>
                <FieldBlock label="Customer status">
                  <CustomerStatusSelect
                    value={filters.customerStatus}
                    options={p.customerStatusOptions}
                    onChange={(customerStatus) => setFilters({ customerStatus })}
                    className="h-9 w-full"
                  />
                </FieldBlock>
                <FieldBlock label="Recruiting status">
                  <RecruitingStatusSelect
                    value={filters.recruitingStatus}
                    options={p.recruitingColumnOptions}
                    onChange={(recruitingStatus) => setFilters({ recruitingStatus })}
                    className="h-9 w-full"
                  />
                </FieldBlock>
                <FieldBlock label="LTV / Spend">
                  <LtvSelect
                    value={filters.minLtv}
                    onChange={(minLtv) => setFilters({ minLtv })}
                    className="h-9 w-full"
                  />
                </FieldBlock>
                <FieldBlock label="Monthly avg">
                  <MonthlyAvgSelect
                    value={filters.minMonthly}
                    onChange={(minMonthly) => setFilters({ minMonthly })}
                    className="h-9 w-full"
                  />
                </FieldBlock>
              </>
            ) : (
              <FieldBlock label="Stage">
                <StageFilterChips
                  stages={TEAM_STAGE_KEYS}
                  look={stageChipLook}
                  value={filters.stages}
                  onChange={(stages) => setFilters({ stages })}
                  counts={p.stageCounts}
                  total={p.stageCounts.all}
                />
              </FieldBlock>
            )}
            <FieldBlock label="Needs attention">
              <div role="group" aria-label="Needs attention" className="flex flex-wrap gap-1.5">
                {[{ value: null, label: "Off" } as const, ...ATTENTION_OPTIONS].map((o) => {
                  const on =
                    o.value === null
                      ? filters.attention.length === 0
                      : filters.attention.includes(o.value);
                  return (
                    <button
                      key={o.value ?? "off"}
                      type="button"
                      aria-pressed={on}
                      onClick={() =>
                        setFilters({
                          attention:
                            o.value === null ? [] : toggleAttention(filters.attention, o.value),
                        })
                      }
                      className={cn(
                        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11.5px] font-semibold",
                        on
                          ? o.value
                            ? "border-transparent bg-warn-soft text-warn-ink"
                            : "border-foreground bg-foreground text-background"
                          : "border-line text-muted-foreground",
                        FOCUS,
                      )}
                    >
                      {o.label}
                      {o.value && (
                        <span className={on ? "opacity-80" : "text-faint"}>
                          {p.attentionCounts[o.value]}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            </FieldBlock>
            {p.locations.length > 1 && (
              <FieldBlock label="Location">
                <LocationChips
                  value={filters.locations}
                  onChange={(locations) => setFilters({ locations })}
                  locations={p.locations}
                />
              </FieldBlock>
            )}
            <FieldBlock label="Sort">
              <SortSelect
                segment={segment}
                value={filters.sort}
                onChange={(sort) => setFilters({ sort })}
              />
            </FieldBlock>
          </div>
          <SheetFooter className="flex-row gap-2 border-t border-line px-5 py-3 sm:justify-between">
            <Button variant="ghost" disabled={active === 0} onClick={p.onClearFilters}>
              Reset
            </Button>
            <Button className="flex-1 sm:flex-none" onClick={() => setOpen(false)}>
              Show {p.resultCount} {p.resultCount === 1 ? "result" : "results"}
            </Button>
          </SheetFooter>
        </SheetContent>
      </Sheet>
    </div>
  );
}

function FieldBlock({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-2">
      <div className="text-[11px] font-bold uppercase tracking-[.08em] text-muted-foreground">
        {label}
      </div>
      {children}
    </div>
  );
}

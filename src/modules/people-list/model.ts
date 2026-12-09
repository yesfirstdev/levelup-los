/**
 * People list: row model, filters, URL search params and sorting.
 */
import { useMemo } from "react";
import { addYears, differenceInCalendarDays } from "date-fns";
import {
  EMPTY_CONTACT_SPEND,
  PERSON_TYPE_LABEL,
  REFERRAL_SOURCE_TAG,
  apprenticeAlertLevel,
  bizClassLabel,
  canArchiveContactFor,
  canEditContactFor,
  canSeeRecruitingFor,
  contactOwnerId,
  daysSince,
  downlineIds,
  effectiveBizClass,
  getPersonShowRate,
  isArchived,
  isContact,
  isTeamMember,
  lastSale,
  localDate,
  missingRequiredFields,
  parseDate,
  prospectCheckIn,
  useArchivedContacts,
  useCheckInSettings,
  useContactMetricsMap,
  useContactSettings,
  useCurrentUser,
  useCustomerBoard,
  useCustomerColumns,
  useEvents,
  useLastContactMap,
  usePersonKinds,
  usePipelineCards,
  usePipelineColumns,
  useRecruitingBoard,
  useSales,
  useStageNames,
  useUplinePrivacyMap,
  useVisibleAttendances,
  useVisibleContacts,
  useVisibleTeamMembers,
  visibleTags,
  type ApprenticeAlert,
  type BizClass,
  type BoardCard,
  type ContactRating,
  type ContactSpendMetrics,
  type CrmPerson,
  type ListTier,
  type PersonType,
  type ProspectCheckIn,
  type Sale,
} from "@/data";
import type { Tone } from "@/components/brand";
import { listParam, parseListParam, toggleInList } from "@/lib/searchList";

export type Segment = "contacts" | "team";
export type ContactsScope = "team" | "mine";

export type StageKey = PersonType | "apprentice" | "ibo";
export type TeamStageKey = "apprentice" | "ibo";
export type StageFilter = "all" | StageKey;
export type ClassKey = "prospect" | "apprentice" | "ibo";
export type AttentionFilter = "any" | "contact" | "missing" | "anniversary" | "followup";
export type TierFilter = ListTier;
export type RatingFilter = ContactRating;
export type CustomerStatusFilter =
  | "customers"
  | "active_customer"
  | "first_sale"
  | "on_ditto"
  | "in_progress"
  | "not_contacted"
  | "out";
export type RecruitingStatusFilter = string;
export type SortKey =
  | "name"
  | "lastContact"
  | "tier"
  | "rating"
  | "ltv"
  | "monthlyAvg"
  | "stage"
  | "showRate"
  | "followUp"
  | "lastPurchase"
  | "updated";

export const SORT_OPTIONS: Record<Segment, { value: SortKey; label: string }[]> = {
  contacts: [
    { value: "name", label: "Name" },
    { value: "lastContact", label: "Longest since contact" },
    { value: "tier", label: "List tier" },
    { value: "rating", label: "Heat" },
    { value: "ltv", label: "LTV" },
    { value: "monthlyAvg", label: "Monthly Avg Spend" },
    { value: "lastPurchase", label: "Last purchase" },
    { value: "updated", label: "Recently updated" },
  ],
  team: [
    { value: "name", label: "Name" },
    { value: "lastContact", label: "Longest since contact" },
    { value: "stage", label: "Stage" },
    { value: "showRate", label: "Show rate" },
    { value: "followUp", label: "Next follow-up" },
    { value: "updated", label: "Recently updated" },
  ],
};

export const ATTENTION_OPTIONS: { value: AttentionFilter; label: string }[] = [
  { value: "any", label: "Any reason" },
  { value: "contact", label: "Contact overdue" },
  { value: "missing", label: "Missing info" },
  { value: "anniversary", label: "IBO anniversary" },
  { value: "followup", label: "Follow-up overdue" },
];

export const MISSING_LABEL: Record<string, string> = {
  name: "name",
  owner: "owner",
  iboNumber: "IBO#",
  ltdNumber: "LTD#",
  businessStartDate: "start date",
};

export interface ContactState {
  date?: string;
  days: number | null;
  tone: Tone;
  overdue: boolean;
  limit: number;
}

export interface StatusInfo<K extends string = string> {
  key: K;
  label: string;
}

export interface RecruitingStatusInfo {
  key: string;
  label: string;
  inPipeline: boolean;
  isPrivate: boolean;
}

export interface PersonRow {
  person: CrmPerson;
  segment: Segment;
  archived: boolean;
  stage: BizClass;
  type: PersonType | null;
  listTier: ListTier | null;
  rating: ContactRating | null;
  spend: ContactSpendMetrics;
  customerStatus: StatusInfo<CustomerStatusFilter> & { onDitto: boolean };
  recruitingStatus: RecruitingStatusInfo;
  canEdit: boolean;
  canArchive: boolean;
  referralSource: boolean;
  isSelf: boolean;
  /** True when this contact belongs directly to the signed-in user. */
  isMine?: boolean;
  upline?: CrmPerson;
  contact: ContactState;
  showRate: { attended: number; eligible: number; pct: number };
  followUp?: string;
  followUpOverdue: boolean;
  alert: ApprenticeAlert;
  anniversaryDays?: number;
  anniversaryDate?: string;
  missing: string[];
  lastSale?: Sale;
  attention: Set<Exclude<AttentionFilter, "any">>;
}

export function anniversaryOf(p: CrmPerson): string | undefined {
  if (!p.businessStartDate) return undefined;
  return localDate(addYears(parseDate(p.businessStartDate), 1));
}

function contactState(date: string | undefined, limit: number): ContactState {
  const days = daysSince(date);
  if (days === null) return { date, days, tone: "bad", overdue: true, limit };
  if (days <= limit) return { date, days, tone: "good", overdue: false, limit };
  return { date, days, tone: days > limit * 2 ? "bad" : "warn", overdue: true, limit };
}

export function prospectContactState(date: string | undefined, ci: ProspectCheckIn): ContactState {
  const days = daysSince(date);
  const limit = ci.intervalDays;
  if (!ci.due) return { date, days, tone: "good", overdue: false, limit };
  const tone = days === null || days > limit * 2 ? "bad" : "warn";
  return { date, days, tone, overdue: true, limit };
}

/** Format USD currency cleanly without NaN or decimal clutter on whole dollars. */
export function fmtUsd(amount: number): string {
  const safe = Number.isFinite(amount) && amount >= 0 ? amount : 0;
  const rounded = Math.round(safe * 100) / 100;
  const whole = Math.abs(rounded - Math.round(rounded)) < 0.005;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: whole ? 0 : 2,
    maximumFractionDigits: 2,
  }).format(rounded);
}

/** Every visible team member and contact (active + archived) with unified row fields. */
export function usePeopleRows(): {
  rows: PersonRow[];
  recruitingColumnOptions: { value: string; label: string }[];
  customerStatusOptions: { value: CustomerStatusFilter; label: string }[];
} {
  const user = useCurrentUser();
  const teamMembers = useVisibleTeamMembers();
  const activeContacts = useVisibleContacts();
  const archivedContacts = useArchivedContacts();
  const attendances = useVisibleAttendances();
  const events = useEvents();
  const lastContact = useLastContactMap();
  const settings = useContactSettings();
  const checkIns = useCheckInSettings().months;
  const cards = usePipelineCards();
  const sales = useSales();
  const metricsMap = useContactMetricsMap();
  const privacyMap = useUplinePrivacyMap();
  const kindOf = usePersonKinds();
  const customerNames = useStageNames("customer");
  const recruitingNames = useStageNames("recruiting");
  const customerColumns = useCustomerColumns(user.personId);
  const recruitingColumns = usePipelineColumns(user.personId);
  const currentMonth = localDate().slice(0, 7);
  const customerBoard = useCustomerBoard("team", currentMonth);
  const recruitingBoard = useRecruitingBoard("team", currentMonth);

  return useMemo(() => {
    const today = localDate();
    const viewer = { personId: user.personId, role: user.role };
    const allPeople = [...teamMembers, ...activeContacts, ...archivedContacts];
    const byId = new Map(allPeople.map((p) => [p.id, p]));
    const cardOf = new Map(cards.map((c) => [c.personId, c] as const));

    const custCardMap = new Map<string, BoardCard>();
    if (customerBoard) {
      for (const band of customerBoard.bands) {
        for (const col of band.columns) {
          for (const card of col.cards) custCardMap.set(card.personId, card);
        }
      }
    }
    const recCardMap = new Map<string, BoardCard>();
    if (recruitingBoard) {
      for (const band of recruitingBoard.bands) {
        for (const col of band.columns) {
          for (const card of col.cards) recCardMap.set(card.personId, card);
        }
      }
    }
    const custColLabel = new Map(customerColumns.map((c) => [c.id, c.label]));
    const recColLabel = new Map(recruitingColumns.map((c) => [c.id, c.label]));

    const upcoming = new Set(events.filter((e) => (e.endDate ?? e.date) >= today).map((e) => e.id));
    const followUps = new Map<string, string>();
    for (const a of attendances) {
      if (!a.followUpDate || !upcoming.has(a.eventId)) continue;
      const prev = followUps.get(a.personId);
      if (!prev || a.followUpDate < prev) followUps.set(a.personId, a.followUpDate);
    }

    const rows = allPeople.map((p): PersonRow => {
      const contactPerson = isContact(p);
      const isCustomer = p.bizClass === "customer";
      const isSelf = p.id === user.personId;
      const limit = isCustomer ? settings.customerDays : settings.teamDays;
      const rawCard = cardOf.get(p.id);
      const contact =
        p.bizClass === "prospect"
          ? prospectContactState(
              lastContact.get(p.id),
              prospectCheckIn(p, lastContact.get(p.id), rawCard, checkIns, today),
            )
          : contactState(lastContact.get(p.id), limit);
      const alert = apprenticeAlertLevel(p);
      const anniversaryDate = p.bizClass === "apprentice" ? anniversaryOf(p) : undefined;
      const anniversaryDays = anniversaryDate
        ? differenceInCalendarDays(parseDate(anniversaryDate), parseDate(today))
        : undefined;
      const missing = missingRequiredFields(p);
      const followUp = followUps.get(p.id);
      const followUpOverdue = !!followUp && followUp < today;
      const uplineId = contactPerson ? contactOwnerId(p) : p.sponsorId;
      const kind = kindOf(p);
      const spend = metricsMap.get(p.id) ?? EMPTY_CONTACT_SPEND;

      // Customer status derivation
      const cCard = custCardMap.get(p.id);
      const onDitto = !!p.dittoSince || cCard?.column === "on_ditto";
      let custKey: CustomerStatusFilter = "not_contacted";
      let custLabel = "Not contacted yet";
      if (isCustomer || cCard?.band === "customer") {
        if (onDitto) {
          custKey = "on_ditto";
          custLabel = customerNames.name("on_ditto");
        } else {
          custKey = "first_sale";
          custLabel = customerNames.name("first_sale");
        }
      } else if (cCard) {
        if (cCard.band === "out") {
          custKey = "out";
          custLabel = custColLabel.get(cCard.column) ?? customerNames.band("out");
        } else if (cCard.listed) {
          custKey = "not_contacted";
          custLabel = custColLabel.get(cCard.column) ?? "Not contacted yet";
        } else {
          custKey = "in_progress";
          custLabel = custColLabel.get(cCard.column) ?? customerNames.band(cCard.band);
        }
      }

      // Recruiting status derivation (privacy-checked)
      let recStatus: RecruitingStatusInfo;
      if (!contactPerson) {
        recStatus = {
          key: "registered",
          label: bizClassLabel[effectiveBizClass(p)],
          inPipeline: false,
          isPrivate: false,
        };
      } else if (!canSeeRecruitingFor(viewer, p, privacyMap, allPeople)) {
        recStatus = { key: "private", label: "Private", inPipeline: false, isPrivate: true };
      } else {
        const rCard = recCardMap.get(p.id);
        if (rCard) {
          const inPipeline = rCard.band !== "out";
          const label = recColLabel.get(rCard.column) ?? recruitingNames.band(rCard.band);
          recStatus = { key: rCard.column, label, inPipeline, isPrivate: false };
        } else if (rawCard?.droppedAt) {
          recStatus = {
            key: "not_in_pipeline",
            label: "Not now",
            inPipeline: false,
            isPrivate: false,
          };
        } else {
          recStatus = {
            key: "not_in_pipeline",
            label: "Not in pipeline",
            inPipeline: false,
            isPrivate: false,
          };
        }
      }

      const attention = new Set<Exclude<AttentionFilter, "any">>();
      if (!isSelf && contact.overdue) attention.add("contact");
      if (missing.length) attention.add("missing");
      if (alert) attention.add("anniversary");
      if (followUpOverdue) attention.add("followup");

      return {
        person: p,
        segment: isTeamMember(p) ? "team" : "contacts",
        archived: isArchived(p),
        stage: effectiveBizClass(p),
        type: kind.type,
        listTier: p.listTier ?? null,
        rating: p.rating ?? rawCard?.rating ?? null,
        spend,
        customerStatus: { key: custKey, label: custLabel, onDitto },
        recruitingStatus: recStatus,
        canEdit: contactPerson ? canEditContactFor(viewer, p, privacyMap, allPeople) : !isSelf,
        canArchive:
          contactPerson && !isSelf && canArchiveContactFor(viewer, p, privacyMap, allPeople),
        referralSource: kind.referralSource,
        isSelf,
        isMine: contactPerson && uplineId === user.personId,
        upline: uplineId ? byId.get(uplineId) : undefined,
        contact,
        showRate: getPersonShowRate(p.id, attendances, events),
        followUp,
        followUpOverdue,
        alert,
        anniversaryDays,
        anniversaryDate,
        missing,
        lastSale: contactPerson ? lastSale(sales, p.id) : undefined,
        attention,
      };
    });

    const customerStatusOptions: { value: CustomerStatusFilter; label: string }[] = [
      { value: "customers", label: "Customers" },
      { value: "active_customer", label: "Active customer" },
      { value: "first_sale", label: customerNames.name("first_sale") },
      { value: "on_ditto", label: customerNames.name("on_ditto") },
      { value: "in_progress", label: "In progress" },
      { value: "not_contacted", label: "Not contacted yet" },
      { value: "out", label: "Not now" },
    ];

    const recruitingColumnOptions: { value: string; label: string }[] = [
      { value: "in_pipeline", label: "In pipeline" },
      ...recruitingColumns
        .filter((c) => c.band !== "registered")
        .map((c) => ({ value: c.id, label: c.label })),
      { value: "not_in_pipeline", label: "Not in pipeline" },
    ];

    return { rows, customerStatusOptions, recruitingColumnOptions };
  }, [
    teamMembers,
    activeContacts,
    archivedContacts,
    user.personId,
    user.role,
    attendances,
    events,
    lastContact,
    settings,
    checkIns,
    cards,
    sales,
    metricsMap,
    privacyMap,
    kindOf,
    customerNames,
    recruitingNames,
    customerColumns,
    recruitingColumns,
    customerBoard,
    recruitingBoard,
  ]);
}

export const STAGE_KEYS: readonly StageKey[] = [
  "contact",
  "prospect",
  "filtered",
  "apprentice",
  "ibo",
];
export const TEAM_STAGE_KEYS: readonly TeamStageKey[] = ["apprentice", "ibo"];
export const TIER_KEYS: readonly TierFilter[] = ["A", "B", "C"];
export const RATING_KEYS: readonly RatingFilter[] = ["hot", "warm", "cold"];
export const CUSTOMER_STATUS_KEYS: readonly CustomerStatusFilter[] = [
  "customers",
  "active_customer",
  "first_sale",
  "on_ditto",
  "in_progress",
  "not_contacted",
  "out",
];
export const CLASS_KEYS: readonly ClassKey[] = ["prospect", "apprentice", "ibo"];

export const stageKeyOf = (r: PersonRow): StageKey | "customer" =>
  r.type ?? (r.stage === "prospect" ? "contact" : r.stage);

export const stageWordOf = (r: PersonRow): string =>
  r.type ? PERSON_TYPE_LABEL[r.type] : bizClassLabel[r.stage];

const storedTagsOf = (r: PersonRow): string[] =>
  visibleTags(r.person, r.isSelf ? r.person.id : undefined);

export function tagsOf(r: PersonRow): string[] {
  const own = storedTagsOf(r);
  const has = own.some((t) => t.trim().toLowerCase() === REFERRAL_SOURCE_TAG.toLowerCase());
  return r.referralSource && !r.isSelf && !has ? [...own, REFERRAL_SOURCE_TAG] : own;
}

export type AttentionReason = Exclude<AttentionFilter, "any">;
export const ATTENTION_KEYS: readonly AttentionFilter[] = ATTENTION_OPTIONS.map((o) => o.value);
const SORT_KEYS = new Set<string>(
  [...SORT_OPTIONS.contacts, ...SORT_OPTIONS.team].map((o) => o.value),
);

export interface Filters {
  q: string;
  scope: ContactsScope;
  stages: StageKey[];
  tiers: TierFilter[];
  ratings: RatingFilter[];
  customerStatus: CustomerStatusFilter | null;
  recruitingStatus: RecruitingStatusFilter | null;
  minLtv: number | null;
  minMonthly: number | null;
  archived: boolean;
  attention: AttentionFilter[];
  locations: string[];
  sort: SortKey;
}

export const DEFAULT_FILTERS: Filters = {
  q: "",
  scope: "team",
  stages: [],
  tiers: [],
  ratings: [],
  customerStatus: null,
  recruitingStatus: null,
  minLtv: null,
  minMonthly: null,
  archived: false,
  attention: [],
  locations: [],
  sort: "name",
};

// ---------------------------------------------------------------------------
// URL search params (`/people?seg=team&tier=A&rating=hot&archived=1`)
// ---------------------------------------------------------------------------

export interface PeopleSearch {
  seg?: Segment | "customers";
  scope?: ContactsScope;
  q?: string;
  tier?: string;
  rating?: string;
  cust?: CustomerStatusFilter;
  rec?: string;
  ltv?: string;
  monthly?: string;
  stage?: string;
  attn?: string;
  loc?: string[];
  archived?: "1";
  sort?: SortKey;
}

function parseMinLtv(raw: unknown): string | undefined {
  if (raw === "paying") return "paying";
  if (typeof raw === "number" && Number.isFinite(raw) && raw >= 0) return String(raw);
  if (typeof raw === "string") {
    const t = raw.trim();
    if (t === "paying") return "paying";
    if (/^\d+(?:\.\d+)?$/.test(t)) {
      const n = Number(t);
      if (Number.isFinite(n) && n >= 0) return String(n);
    }
  }
  return undefined;
}

export function validatePeopleSearch(s: Record<string, unknown>): PeopleSearch {
  const loc = (Array.isArray(s.loc) ? s.loc : typeof s.loc === "string" ? [s.loc] : []).filter(
    (v): v is string => typeof v === "string" && v.trim() !== "",
  );
  const seg =
    s.seg === "team"
      ? "team"
      : s.seg === "contacts" || s.seg === "customers"
        ? "contacts"
        : undefined;
  const scope = s.scope === "mine" ? "mine" : undefined;
  const cust =
    typeof s.cust === "string" && (CUSTOMER_STATUS_KEYS as readonly string[]).includes(s.cust)
      ? (s.cust as CustomerStatusFilter)
      : undefined;
  const rec =
    typeof s.rec === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(s.rec.trim())
      ? s.rec.trim()
      : undefined;
  const ltv = parseMinLtv(s.ltv) ?? parseMinLtv(s.minLtv);
  const monthly = parseMinLtv(s.monthly) ?? parseMinLtv(s.minMonthly);

  return {
    seg,
    scope,
    q: typeof s.q === "string" && s.q.trim() !== "" ? s.q : undefined,
    tier: listParam(parseListParam(s.tier, TIER_KEYS)),
    rating: listParam(parseListParam(s.rating, RATING_KEYS)),
    cust,
    rec,
    ltv,
    monthly,
    stage: listParam(parseListParam(s.stage, STAGE_KEYS)),
    attn: listParam(parseListParam(s.attn, ATTENTION_KEYS)),
    loc: loc.length ? [...new Set(loc)] : undefined,
    archived: s.archived === "1" || s.archived === "true" || s.archived === true ? "1" : undefined,
    sort: typeof s.sort === "string" && SORT_KEYS.has(s.sort) ? (s.sort as SortKey) : undefined,
  };
}

function spendThresholdFromParam(v: string | undefined): number | null {
  if (v === "paying") return 0.01;
  if (v) {
    const n = Number(v);
    if (Number.isFinite(n) && n >= 0) return n;
  }
  return null;
}

export function filtersFromSearch(s: PeopleSearch): { segment: Segment; filters: Filters } {
  const segment: Segment = s.seg === "team" ? "team" : "contacts";
  const attention = parseListParam(s.attn, ATTENTION_KEYS) ?? [];
  const sort = s.sort && SORT_OPTIONS[segment].some((o) => o.value === s.sort) ? s.sort : "name";
  const minLtv = spendThresholdFromParam(s.ltv);
  const minMonthly = spendThresholdFromParam(s.monthly);

  return {
    segment,
    filters: {
      q: s.q ?? "",
      scope: segment === "contacts" && s.scope === "mine" ? "mine" : "team",
      stages: segment === "team" ? (parseListParam(s.stage, STAGE_KEYS) ?? []) : [],
      tiers: segment === "contacts" ? (parseListParam(s.tier, TIER_KEYS) ?? []) : [],
      ratings: segment === "contacts" ? (parseListParam(s.rating, RATING_KEYS) ?? []) : [],
      customerStatus: segment === "contacts" ? (s.cust ?? null) : null,
      recruitingStatus: segment === "contacts" ? (s.rec ?? null) : null,
      minLtv: segment === "contacts" ? minLtv : null,
      minMonthly: segment === "contacts" ? minMonthly : null,
      archived: segment === "contacts" && s.archived === "1",
      attention: attention.includes("any") ? ["any"] : attention,
      locations: s.loc ?? [],
      sort,
    },
  };
}

export function searchFromFilters(segment: Segment, f: Filters): PeopleSearch {
  const ltv =
    f.minLtv === null ? undefined : f.minLtv > 0 && f.minLtv < 1 ? "paying" : String(f.minLtv);
  const monthly =
    f.minMonthly === null
      ? undefined
      : f.minMonthly > 0 && f.minMonthly < 1
        ? "paying"
        : String(f.minMonthly);
  return {
    seg: segment === "team" ? "team" : undefined,
    scope: segment === "contacts" && f.scope === "mine" ? "mine" : undefined,
    q: f.q || undefined,
    tier: segment === "contacts" ? listParam(f.tiers) : undefined,
    rating: segment === "contacts" ? listParam(f.ratings) : undefined,
    cust: segment === "contacts" ? (f.customerStatus ?? undefined) : undefined,
    rec: segment === "contacts" ? (f.recruitingStatus ?? undefined) : undefined,
    ltv: segment === "contacts" ? ltv : undefined,
    monthly: segment === "contacts" ? monthly : undefined,
    stage: segment === "team" ? listParam(f.stages) : undefined,
    attn: listParam(f.attention),
    loc: f.locations.length ? f.locations : undefined,
    archived: segment === "contacts" && f.archived ? "1" : undefined,
    sort: f.sort === DEFAULT_FILTERS.sort ? undefined : f.sort,
  };
}

// ---------------------------------------------------------------------------
// Filtering
// ---------------------------------------------------------------------------

export function inSegment(r: PersonRow, segment: Segment, showArchived = false): boolean {
  if (segment === "team") return r.segment === "team" && !r.archived;
  return r.segment === "contacts" && r.archived === showArchived;
}

function matchesQuery(r: PersonRow, needle: string): boolean {
  if (!needle) return true;
  const p = r.person;
  return [p.name, p.email, p.phone, p.iboNumber, p.ltdNumber, p.location, p.howKnown, ...tagsOf(r)]
    .filter(Boolean)
    .some((v) => v!.toLowerCase().includes(needle));
}

export function matchesAttention(
  r: PersonRow,
  a: AttentionFilter | readonly AttentionFilter[] | null,
): boolean {
  const list = a === null ? [] : typeof a === "string" ? [a] : a;
  if (!list.length) return true;
  return list.some((x) => (x === "any" ? r.attention.size > 0 : r.attention.has(x)));
}

export function matchesStages(r: PersonRow, stages: readonly StageKey[]): boolean {
  if (!stages.length) return true;
  const k = stageKeyOf(r);
  return k !== "customer" && stages.includes(k);
}

export function matchesCustomerStatus(r: PersonRow, cust: CustomerStatusFilter | null): boolean {
  if (!cust) return true;
  if (cust === "customers") {
    return (
      r.customerStatus.key === "in_progress" ||
      r.customerStatus.key === "first_sale" ||
      r.customerStatus.key === "on_ditto" ||
      r.spend.hasSales ||
      r.spend.saleCount > 0 ||
      r.spend.ltv > 0 ||
      r.stage === "customer" ||
      Boolean(r.person.dittoSince)
    );
  }
  if (cust === "active_customer") {
    return (
      r.customerStatus.key === "first_sale" ||
      r.customerStatus.key === "on_ditto" ||
      r.stage === "customer"
    );
  }
  return r.customerStatus.key === cust;
}

export function matchesRecruitingStatus(r: PersonRow, rec: RecruitingStatusFilter | null): boolean {
  if (!rec) return true;
  if (rec === "in_pipeline") return r.recruitingStatus.inPipeline;
  if (rec === "not_in_pipeline") {
    return !r.recruitingStatus.inPipeline && !r.recruitingStatus.isPrivate;
  }
  return r.recruitingStatus.key === rec;
}

export function baseFilter(rows: PersonRow[], segment: Segment, f: Filters): PersonRow[] {
  const needle = f.q.trim().toLowerCase();
  const locations = new Set(f.locations);
  return rows.filter((r) => {
    if (!inSegment(r, segment, segment === "contacts" && f.archived)) return false;
    if (!matchesQuery(r, needle)) return false;
    if (!matchesAttention(r, f.attention)) return false;
    if (locations.size && !locations.has(r.person.location ?? "")) return false;
    if (segment === "contacts") {
      if (f.scope === "mine" && !r.isMine) return false;
      if (f.tiers.length && (!r.listTier || !f.tiers.includes(r.listTier))) return false;
      if (f.ratings.length && (!r.rating || !f.ratings.includes(r.rating))) return false;
      if (!matchesCustomerStatus(r, f.customerStatus)) return false;
      if (!matchesRecruitingStatus(r, f.recruitingStatus)) return false;
      if (f.minLtv !== null && r.spend.ltv < f.minLtv) return false;
      if (f.minMonthly !== null && r.spend.monthlyAvgSpend < f.minMonthly) return false;
    }
    return true;
  });
}

export function filterRows(rows: PersonRow[], segment: Segment, f: Filters): PersonRow[] {
  const base = baseFilter(rows, segment, f);
  return sortRows(
    segment === "team" ? base.filter((r) => matchesStages(r, f.stages)) : base,
    f.sort,
  );
}

export function stageCounts(base: PersonRow[]): Record<StageFilter, number> {
  const c: Record<StageFilter, number> = {
    all: base.length,
    contact: 0,
    prospect: 0,
    filtered: 0,
    apprentice: 0,
    ibo: 0,
  };
  for (const r of base) {
    const k = stageKeyOf(r);
    if (k !== "customer") c[k]++;
  }
  return c;
}

export function attentionCounts(
  rows: PersonRow[],
  segment: Segment,
  f: Filters,
): Record<AttentionFilter, number> {
  const pool = baseFilter(rows, segment, { ...f, attention: [] }).filter(
    (r) => segment === "contacts" || matchesStages(r, f.stages),
  );
  const c = {} as Record<AttentionFilter, number>;
  for (const o of ATTENTION_OPTIONS)
    c[o.value] = pool.filter((r) => matchesAttention(r, o.value)).length;
  return c;
}

export function toggleAttention(
  list: readonly AttentionFilter[],
  v: AttentionFilter,
): AttentionFilter[] {
  if (v === "any") return list.includes("any") ? [] : ["any"];
  return toggleInList(
    list.filter((x) => x !== "any"),
    v,
    ATTENTION_KEYS,
  );
}

export function activeFilterCount(f: Filters, segment: Segment): number {
  return (
    Number(segment === "team" && f.stages.length > 0) +
    Number(segment === "contacts" && f.tiers.length > 0) +
    Number(segment === "contacts" && f.ratings.length > 0) +
    Number(segment === "contacts" && f.customerStatus !== null) +
    Number(segment === "contacts" && f.recruitingStatus !== null) +
    Number(segment === "contacts" && f.minLtv !== null) +
    Number(segment === "contacts" && f.minMonthly !== null) +
    Number(f.attention.length > 0) +
    Number(f.locations.length > 0) +
    Number(f.sort !== DEFAULT_FILTERS.sort)
  );
}

// ---------------------------------------------------------------------------
// Selection & Bulk Actions
// ---------------------------------------------------------------------------

export function selectableRows(rows: PersonRow[]): PersonRow[] {
  return rows.filter((r) => !r.isSelf);
}

export function toggleSelected(selected: ReadonlySet<string>, id: string): Set<string> {
  const next = new Set(selected);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  return next;
}

export function shownSelection(
  selected: ReadonlySet<string>,
  shown: PersonRow[],
): "all" | "some" | "none" {
  const sel = selectableRows(shown);
  const n = sel.filter((r) => selected.has(r.person.id)).length;
  return n === 0 ? "none" : n === sel.length ? "all" : "some";
}

export function toggleAllShown(selected: ReadonlySet<string>, shown: PersonRow[]): Set<string> {
  const ids = selectableRows(shown).map((r) => r.person.id);
  const next = new Set(selected);
  if (shownSelection(selected, shown) === "all") ids.forEach((id) => next.delete(id));
  else ids.forEach((id) => next.add(id));
  return next;
}

export function selectedShown(selected: ReadonlySet<string>, shown: PersonRow[]): PersonRow[] {
  return shown.filter((r) => !r.isSelf && selected.has(r.person.id));
}

export interface Plan {
  apply: PersonRow[];
  skipped: { row: PersonRow; reason: string }[];
}

function plan(rows: PersonRow[], why: (r: PersonRow) => string | null): Plan {
  const out: Plan = { apply: [], skipped: [] };
  for (const r of rows) {
    const reason = r.isSelf ? "that's you" : why(r);
    if (reason) out.skipped.push({ row: r, reason });
    else out.apply.push(r);
  }
  return out;
}

export function leadsSomeone(people: CrmPerson[]): Set<string> {
  const out = new Set<string>();
  for (const p of people) {
    const up = isContact(p) ? p.ownerId : p.sponsorId;
    if (up) out.add(up);
  }
  return out;
}

export function stageChangePlan(rows: PersonRow[], to: ClassKey, people: CrmPerson[]): Plan {
  const leads = leadsSomeone(people);
  return plan(rows, (r) => {
    if (r.person.bizClass === "customer") return "a customer";
    if (r.stage === to) return to === "ibo" ? "already an IBO" : `already a ${to}`;
    if (to === "prospect" && leads.has(r.person.id)) return "has people under them";
    return null;
  });
}

export function stagePatch(p: CrmPerson, to: ClassKey, today: string): Partial<CrmPerson> {
  return {
    bizClass: to,
    pipelineStage: to,
    ...(to === "apprentice" && !p.businessStartDate ? { businessStartDate: today } : {}),
  };
}

export function sponsorChoices(people: CrmPerson[], selectedIds: Iterable<string>): CrmPerson[] {
  const blocked = new Set<string>();
  for (const id of selectedIds) downlineIds(people, id).forEach((d) => blocked.add(d));
  return people
    .filter((p) => (p.bizClass === "apprentice" || p.bizClass === "ibo") && !blocked.has(p.id))
    .sort((a, b) => a.name.localeCompare(b.name));
}

export function sponsorChangePlan(rows: PersonRow[], sponsorId: string, people: CrmPerson[]): Plan {
  return plan(rows, (r) => {
    if (r.person.bizClass === "customer") return "a customer";
    if (r.person.sponsorId === sponsorId) return "already under them";
    if (downlineIds(people, r.person.id).has(sponsorId)) return "would be under their own team";
    return null;
  });
}

export function cleanTag(raw: string): string {
  return raw.trim().replace(/\s+/g, " ").slice(0, 40).trim();
}

export function tagPlan(rows: PersonRow[], tag: string): Plan {
  const t = cleanTag(tag).toLowerCase();
  return plan(rows, (r) =>
    storedTagsOf(r).some((x) => x.toLowerCase() === t) ? "already tagged" : null,
  );
}

export function tagSuggestions(people: CrmPerson[], viewerId: string, limit = 8): string[] {
  const key = REFERRAL_SOURCE_TAG.toLowerCase();
  const rest = tagsInUse(people, viewerId).filter((t) => t.trim().toLowerCase() !== key);
  return [REFERRAL_SOURCE_TAG, ...rest].slice(0, limit);
}

export function tagsInUse(people: CrmPerson[], viewerId: string): string[] {
  const n = new Map<string, { tag: string; count: number }>();
  for (const p of people)
    for (const t of visibleTags(p, viewerId)) {
      const k = t.toLowerCase();
      const hit = n.get(k);
      if (hit) hit.count++;
      else n.set(k, { tag: t, count: 1 });
    }
  return [...n.values()]
    .sort((a, b) => b.count - a.count || a.tag.localeCompare(b.tag))
    .map((x) => x.tag);
}

export function uplineIdsOf(people: CrmPerson[], viewerId: string): Set<string> {
  const byId = new Map(people.map((p) => [p.id, p]));
  const out = new Set<string>();
  let cur = byId.get(viewerId);
  while (cur?.sponsorId && !out.has(cur.sponsorId)) {
    out.add(cur.sponsorId);
    cur = byId.get(cur.sponsorId);
  }
  return out;
}

export function deletePlan(rows: PersonRow[], uplineIds: ReadonlySet<string>): Plan {
  return plan(rows, (r) => (uplineIds.has(r.person.id) ? "above you" : null));
}

export function skippedNote(p: Plan): string | undefined {
  if (!p.skipped.length) return undefined;
  const reasons = [...new Set(p.skipped.map((s) => s.reason))];
  return `${p.skipped.length} skipped (${reasons.join(", ")})`;
}

const STAGE_ORDER: Record<StageKey | "customer", number> = {
  ibo: 0,
  apprentice: 1,
  prospect: 2,
  contact: 3,
  filtered: 4,
  customer: 5,
};

const TIER_ORDER: Record<ListTier, number> = { A: 0, B: 1, C: 2 };
const RATING_ORDER: Record<ContactRating, number> = { hot: 0, warm: 1, cold: 2 };

export function sortRows(rows: PersonRow[], sort: SortKey): PersonRow[] {
  const byName = (a: PersonRow, b: PersonRow) => a.person.name.localeCompare(b.person.name);
  const cmp: Record<SortKey, (a: PersonRow, b: PersonRow) => number> = {
    name: byName,
    lastContact: (a, b) =>
      Number(a.isSelf) - Number(b.isSelf) ||
      (b.contact.days ?? Infinity) - (a.contact.days ?? Infinity) ||
      byName(a, b),
    tier: (a, b) =>
      (a.listTier ? TIER_ORDER[a.listTier] : 3) - (b.listTier ? TIER_ORDER[b.listTier] : 3) ||
      byName(a, b),
    rating: (a, b) =>
      (a.rating ? RATING_ORDER[a.rating] : 3) - (b.rating ? RATING_ORDER[b.rating] : 3) ||
      byName(a, b),
    ltv: (a, b) => b.spend.ltv - a.spend.ltv || byName(a, b),
    monthlyAvg: (a, b) => b.spend.monthlyAvgSpend - a.spend.monthlyAvgSpend || byName(a, b),
    stage: (a, b) => STAGE_ORDER[stageKeyOf(a)] - STAGE_ORDER[stageKeyOf(b)] || byName(a, b),
    showRate: (a, b) =>
      Number(b.showRate.eligible > 0) - Number(a.showRate.eligible > 0) ||
      b.showRate.pct - a.showRate.pct ||
      byName(a, b),
    followUp: (a, b) => (a.followUp ?? "9999").localeCompare(b.followUp ?? "9999") || byName(a, b),
    lastPurchase: (a, b) =>
      (b.lastSale?.date ?? "").localeCompare(a.lastSale?.date ?? "") || byName(a, b),
    updated: (a, b) =>
      (b.person.lastUpdatedAt ?? "").localeCompare(a.person.lastUpdatedAt ?? "") || byName(a, b),
  };
  return [...rows].sort(cmp[sort] ?? byName);
}

export function contactLabel(days: number | null): string {
  if (days === null) return "Never";
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return `${days} days ago`;
}

export function shortDate(iso: string): string {
  return parseDate(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function fullDate(iso: string): string {
  return parseDate(iso).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

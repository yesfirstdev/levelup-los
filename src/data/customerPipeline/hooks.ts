/**
 * Customer pipeline hooks (re-exported from "@/data").
 *
 * Every contact lives in `public.people` (active non-archived contacts).
 * Visibility follows `upline_privacy.contacts_access` (open by default;
 * `'view'` is read-only; `'private'` hides downline contacts & cards).
 */
import { useEffect, useMemo, useState } from "react";
import { subDays } from "date-fns";
import { IS_SUPABASE } from "@/lib/config";
import { localDate } from "@/lib/dates";
import {
  effectiveBizClass,
  isArchived,
  isContact,
  usePeopleStore,
  type BizClass,
  type CrmPerson,
} from "@/stores/peopleStore";
import { contactOwnerId } from "../access";
import { useVisibleIds } from "../people";
import { useMe, useViewer } from "../session";
import { useSessionStore } from "@/stores/sessionStore";
import { canEditContactFor, useUplinePrivacyMap } from "../uplinePrivacy";
import { useBoardDef } from "../stageNames/hooks";
import { useChatPeople } from "../chat/hooks";
import { fetchCustomerCounts } from "../remote";
import { useWorkspaceTimezone } from "../workspaceTimezone";
import { zonedDay } from "../pipeline/afterRegistered";
import { useScope as usePipelineScope, usePipelineUplines } from "../pipeline/hooks";
import type { BoardBand, BoardCard, PipelineBoard } from "../pipeline/hooks";
import {
  canSeeStatsOf,
  chainOf,
  chainSteps,
  columnsFor,
  countColumnProgress,
  countColumnProgressByOwner,
  countReaches,
  countReachesByOwner,
  dayOf,
  daysInColumn,
  effectiveSettings,
  goalPace,
  isDueForRevisit,
  monthActivity,
  monthBounds,
  monthOf,
  monthlySeries,
  personKindOf,
  prospectDoNotContactIds,
  resolveColumn,
  type ChainStep,
  type GoalPace,
  type MilestoneCounts,
  type MonthActivity,
  type PersonKind,
  type Reach,
} from "../pipeline/rules";
import { MIN_SAMPLE, REVISIT, type PipelineColumn, type PipelineScope } from "../pipeline/types";
import { usePipelineStore } from "../pipeline/store";
import { ratingRank } from "../rating";
import { useReferralIndex } from "../referrals/hooks";
import { newReferralSources, referralSourcesByStep } from "../referrals/rules";
import { useCustomerPipelineStore } from "./store";
import {
  canEditListOf,
  canOwnList,
  cardBand,
  contactCustomerCards,
  customerReaches,
  doNotContactIds,
  isCustomerStale,
  isSaleBand,
  personToListEntry,
  referralSourcePersonIds,
  visibleCustomerContacts,
} from "./rules";
import {
  CUSTOMER_BOARD,
  CUSTOMER_MILESTONES,
  CUSTOMER_STEP_BANDS,
  NOT_CONTACTED,
  REFERRAL_SOURCE,
  type CustomerBand,
  type CustomerCard,
  type CustomerMilestone,
  type CustomerMove,
  type CustomerStep,
  type CustomerStepBand,
  type ListEntry,
} from "./types";

const firstName = (name: string): string => name.split(" ")[0] ?? name;

let reachCache: { moves: CustomerMove[]; reaches: Reach<CustomerMilestone>[] } | null = null;
/** Customer milestones reached, computed once per moves table. */
function reachesFor(moves: CustomerMove[]): Reach<CustomerMilestone>[] {
  if (reachCache?.moves !== moves) reachCache = { moves, reaches: customerReaches(moves) };
  return reachCache.reaches;
}

/** Who has a customer board: everyone but candidates. */
export function useCustomerPipelineAccess(): { enabled: boolean; personId: string | null } {
  const viewer = useViewer();
  return {
    enabled: !!viewer && viewer.role !== "candidate",
    personId: viewer?.personId ?? null,
  };
}

/** Active non-archived contacts visible on the customer track (honoring upline privacy). */
function useCustomerContacts(): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  return useMemo(() => visibleCustomerContacts(people, viewer, privacy), [people, viewer, privacy]);
}

/** The customer board's columns for a person (their chain's steps, minus hidden ones). */
export function useCustomerColumns(personId: string | undefined): PipelineColumn<CustomerBand>[] {
  const people = usePeopleStore((s) => s.people);
  const uplines = usePipelineUplines();
  const steps = useCustomerPipelineStore((s) => s.steps);
  const hides = useCustomerPipelineStore((s) => s.hides);
  const chatPeople = useChatPeople();
  const viewer = useViewer();
  const def = useBoardDef("customer");
  return useMemo(() => {
    if (!personId) return [];
    return columnsFor(chainOf(people, personId, uplines), steps, hides, def).map((c) =>
      c.ownerId
        ? {
            ...c,
            ownerName:
              c.ownerId === viewer?.personId
                ? "You"
                : firstName(chatPeople.get(c.ownerId)?.name ?? "A leader"),
          }
        : c,
    );
  }, [people, personId, steps, hides, chatPeople, viewer, uplines, def]);
}

// ---------------------------------------------------------------------------
// Compatibility list hooks (backed 100% by unified people)
// ---------------------------------------------------------------------------

export interface ListOwner {
  id: string;
  name: string;
  isMe: boolean;
}

/** Whose contacts the viewer can open: their own, then each non-private downline team member. */
export function useListOwners(): ListOwner[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate") return [];
    return people
      .filter(
        (p) =>
          ids.has(p.id) &&
          canOwnList(p) &&
          (p.id === viewer.personId || (privacy.get(p.id)?.contactsAccess ?? "edit") !== "private"),
      )
      .map((p) => ({ id: p.id, name: p.name, isMe: p.id === viewer.personId }))
      .sort((a, b) => Number(b.isMe) - Number(a.isMe) || a.name.localeCompare(b.name));
  }, [people, ids, viewer, privacy]);
}

export interface ListRow {
  entry: ListEntry;
  card: CustomerCard;
  /** The card's column as the owner's board shows it. */
  column: PipelineColumn<CustomerBand> | null;
  band: CustomerBand;
  /** Still in "Not contacted yet" ("Start" shows). */
  notContacted: boolean;
  /** "Jamal" when an upline added it, else null. */
  addedByName: string | null;
  /** The contact record when they are on a sale band or class `customer`. */
  customer: CrmPerson | undefined;
}

export interface YourList {
  owner: ListOwner | null;
  /** May the viewer add to and edit this list? */
  canEdit: boolean;
  rows: ListRow[];
  notContacted: number;
}

/** One person's active contacts projected onto compatibility ListRow entries. */
export function useYourList(ownerId: string | undefined): YourList {
  const contacts = useCustomerContacts();
  const cards = useCustomerPipelineStore((s) => s.cards);
  const steps = useCustomerPipelineStore((s) => s.steps);
  const recruitingCards = usePipelineStore((s) => s.cards);
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const owners = useListOwners();
  const columns = useCustomerColumns(ownerId);
  const chatPeople = useChatPeople();
  return useMemo(() => {
    const owner = owners.find((o) => o.id === ownerId) ?? null;
    if (!owner) return { owner: null, canEdit: false, rows: [], notContacted: 0 };
    const byId = new Map(people.map((p) => [p.id, p]));
    const recIds = new Set(recruitingCards.filter((c) => !c.droppedAt).map((c) => c.personId));
    const colIds = new Set(columns.map((c) => c.id));
    const order = new Map(columns.map((c, i) => [c.id, i]));
    const rank = (e: ListEntry) => ratingRank(e.rating);
    const mine = contacts.filter((c) => contactOwnerId(c) === owner.id);
    const rows = contactCustomerCards(mine, cards).map(({ person, card }): ListRow => {
      const band = cardBand(card.column, steps);
      const id = resolveColumn(card.column, band, colIds);
      const entry = personToListEntry(person, {
        onRecruiting: recIds.has(person.id),
        onSaleBand: isSaleBand(band),
      });
      const by = entry.addedBy && entry.addedBy !== entry.ownerId ? entry.addedBy : null;
      return {
        entry,
        card,
        column: columns.find((c) => c.id === id) ?? null,
        band,
        notContacted: card.column === NOT_CONTACTED,
        addedByName: by
          ? by === viewer?.personId
            ? "you"
            : firstName(byId.get(by)?.name ?? chatPeople.get(by)?.name ?? "your upline")
          : null,
        customer:
          entry.customerId && ids.has(entry.customerId) ? byId.get(entry.customerId) : undefined,
      };
    });
    rows.sort(
      (a, b) =>
        Number(b.notContacted) - Number(a.notContacted) ||
        (a.notContacted
          ? rank(a.entry) - rank(b.entry)
          : (order.get(a.column?.id ?? "") ?? 99) - (order.get(b.column?.id ?? "") ?? 99)) ||
        a.entry.name.localeCompare(b.entry.name),
    );
    return {
      owner,
      canEdit: canEditListOf(people, viewer, owner.id, privacy),
      rows,
      notContacted: rows.filter((r) => r.notContacted).length,
    };
  }, [
    owners,
    ownerId,
    contacts,
    cards,
    steps,
    recruitingCards,
    people,
    ids,
    viewer,
    privacy,
    columns,
    chatPeople,
  ]);
}

/** Active contacts not yet contacted on the viewer's own customer board. */
export function useNotContactedCount(): number {
  const people = usePeopleStore((s) => s.people);
  const cards = useCustomerPipelineStore((s) => s.cards);
  const viewer = useViewer();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate") return 0;
    const carded = new Set(cards.filter((c) => c.column !== NOT_CONTACTED).map((c) => c.entryId));
    return people.filter(
      (p) =>
        isContact(p) &&
        !isArchived(p) &&
        contactOwnerId(p) === viewer.personId &&
        !carded.has(p.id),
    ).length;
  }, [people, cards, viewer]);
}

/** Compatibility projection of one visible active contact onto `ListEntry`. */
export function useListEntry(entryId: string | null | undefined): ListEntry | undefined {
  const contacts = useCustomerContacts();
  const cards = useCustomerPipelineStore((s) => s.cards);
  const steps = useCustomerPipelineStore((s) => s.steps);
  const recruitingCards = usePipelineStore((s) => s.cards);
  return useMemo(() => {
    if (!entryId) return undefined;
    const person = contacts.find((p) => p.id === entryId);
    if (!person) return undefined;
    const card = cards.find((c) => c.entryId === entryId);
    const band = card ? cardBand(card.column, steps) : "start";
    const onRecruiting = recruitingCards.some((c) => c.personId === entryId && !c.droppedAt);
    return personToListEntry(person, { onRecruiting, onSaleBand: isSaleBand(band) });
  }, [contacts, cards, steps, recruitingCards, entryId]);
}

/** Your upline's first name, for "Jamal (your upline) can see and add to your list". */
export function useListUpline(): string | null {
  const me = useMe();
  const chatPeople = useChatPeople();
  const people = usePeopleStore((s) => s.people);
  const sponsorId = me?.sponsorId;
  if (!sponsorId) return null;
  const name = chatPeople.get(sponsorId)?.name ?? people.find((p) => p.id === sponsorId)?.name;
  return name ? firstName(name) : null;
}

// ---------------------------------------------------------------------------
// The board
// ---------------------------------------------------------------------------

/** The customer board for a scope (whole team, mine, `person:<id>`, `leader:<id>`). */
export function useCustomerBoard(
  scope: PipelineScope,
  month: string,
  enabled = true,
): PipelineBoard<CustomerBand> | null {
  const opt = usePipelineScope(scope);
  const contacts = useCustomerContacts();
  const data = useCustomerPipelineStore();
  const people = usePeopleStore((s) => s.people);
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const columns = useCustomerColumns(opt?.leaderId);
  const refs = useReferralIndex();
  const today = localDate();
  const timeZone = useWorkspaceTimezone();
  return useMemo(() => {
    if (!enabled || !opt || !viewer) return null;
    const byId = new Map(people.map((p) => [p.id, p]));
    const colIds = new Set(columns.map((c) => c.id));
    const stepById = new Map(data.steps.map((s) => [s.id, s]));
    const todayDay = timeZone ? zonedDay(new Date().toISOString(), timeZone) : today;
    const allowedOwners = new Set(
      [...opt.owners].filter(
        (id) => id === viewer.personId || (privacy.get(id)?.contactsAccess ?? "edit") !== "private",
      ),
    );
    const byColumn = new Map<string, BoardCard[]>(columns.map((c) => [c.id, []]));
    const mine = contacts.filter((c) => {
      const o = contactOwnerId(c);
      return !!o && allowedOwners.has(o);
    });
    for (const { person, card, stored } of contactCustomerCards(mine, data.cards)) {
      const band = cardBand(card.column, data.steps);
      const dueRevisit = isDueForRevisit(card, todayDay);
      const col = dueRevisit ? REVISIT : resolveColumn(card.column, band, colIds);
      const step = stepById.get(card.column);
      const ownerId = contactOwnerId(person)!;
      const o = byId.get(ownerId);
      byColumn.get(col)?.push({
        personId: person.id,
        name: person.name,
        ownerId,
        ownerName: o ? firstName(o.name) : "",
        ownerStage: o ? effectiveBizClass(o) : undefined,
        column: col,
        cardColumn: card.column,
        band,
        elsewhere:
          !dueRevisit && col !== card.column && step
            ? { label: step.label, ownerName: firstName(byId.get(step.ownerId)?.name ?? "") }
            : null,
        days: daysInColumn(card.enteredAt, today),
        stale: !dueRevisit && isCustomerStale(card.enteredAt, band, today),
        rating: person.rating ?? null,
        listed: !stored || card.column === NOT_CONTACTED,
        dim: !dueRevisit && band === "out" && card.column !== REFERRAL_SOURCE,
        source: person.howKnown ?? null,
        listTier: person.listTier ?? null,
        revisitAt: card.revisitAt ?? null,
        revisitNote: card.revisitNote ?? null,
        dueRevisit,
        canEdit: canEditContactFor(viewer, person, privacy, people),
        enteredAt: card.enteredAt,
        referredBy: refs.referrerOf({ kind: "person", id: person.id })?.name ?? null,
        referrals: refs.count({ kind: "person", id: person.id }),
      });
    }
    for (const [colId, list] of byColumn.entries()) {
      if (colId === REVISIT) {
        list.sort(
          (a, b) =>
            (a.revisitAt ?? "").localeCompare(b.revisitAt ?? "") ||
            ratingRank(a.rating) - ratingRank(b.rating) ||
            a.name.localeCompare(b.name),
        );
      } else {
        list.sort(
          (a, b) =>
            ratingRank(a.rating) - ratingRank(b.rating) ||
            a.days - b.days ||
            a.name.localeCompare(b.name),
        );
      }
    }
    const reaches = reachesFor(data.moves);
    const { from, to } = monthBounds(month);
    const reached = countReaches(reaches, allowedOwners, from, to, CUSTOMER_MILESTONES);
    let inProgress = 0;
    const bands: BoardBand<CustomerBand>[] = CUSTOMER_BOARD.bands.map(({ id: b }) => {
      const cols = columns
        .filter((c) => c.band === b)
        .map((column) => ({
          column,
          cards: byColumn.get(column.id) ?? [],
          reached:
            column.kind === "milestone" ? (reached[column.band as CustomerMilestone] ?? 0) : null,
        }));
      const count = cols.reduce((s, c) => s + c.cards.length, 0);
      if (b !== "out" && b !== "on_ditto") inProgress += count;
      return { milestone: b, columns: cols, count };
    });
    return { columns, bands, registered: { cards: [], total: 0 }, inProgress };
  }, [
    enabled,
    opt,
    viewer,
    privacy,
    contacts,
    data,
    people,
    columns,
    month,
    today,
    timeZone,
    refs,
  ]);
}

/**
 * Header numbers for a scope: people being worked toward a first sale (Contact
 * and First meeting bands), customers, on Ditto.
 */
export function useCustomerSummary(scope: PipelineScope): {
  inProgress: number;
  customers: number;
  onDitto: number;
} {
  const board = useCustomerBoard(scope, localDate().slice(0, 7));
  return useMemo(() => {
    if (!board) return { inProgress: 0, customers: 0, onDitto: 0 };
    const band = (b: CustomerBand) => board.bands.find((x) => x.milestone === b)?.count ?? 0;
    return {
      inProgress: band("contact") + band("first_meeting"),
      customers: band("first_sale") + band("on_ditto"),
      onDitto: band("on_ditto"),
    };
  }, [board]);
}

export interface CustomerActivity extends MonthActivity<CustomerMilestone> {
  /** First sales per month, six months ending with the chosen one. */
  series: { key: string; count: number }[];
  /** Active monthly meeting goal for this scope (personal goal for mine/:mine, else team goal). */
  goal: number | null;
  teamGoal: number;
  personalGoal: number | null;
  goalFrom: string | null;
  pace: GoalPace | null;
}

/** One month's customer milestones (and the previous month's) + monthly meeting goal for a scope. */
export function useCustomerActivity(scope: PipelineScope, month: string): CustomerActivity | null {
  const opt = usePipelineScope(scope);
  const moves = useCustomerPipelineStore((s) => s.moves);
  const settings = usePipelineStore((s) => s.settings);
  const people = usePeopleStore((s) => s.people);
  const uplines = usePipelineUplines();
  const chatPeople = useChatPeople();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const today = localDate();
  return useMemo(() => {
    if (!opt || !viewer) return null;
    const allowedOwners = new Set(
      [...opt.owners].filter(
        (id) => id === viewer.personId || (privacy.get(id)?.contactsAccess ?? "edit") !== "private",
      ),
    );
    const reaches = reachesFor(moves);
    const act = monthActivity(reaches, allowedOwners, month, today, CUSTOMER_MILESTONES);
    const eff = effectiveSettings(chainOf(people, opt.leaderId, uplines), settings);
    const isPersonal = scope === "mine" || scope.endsWith(":mine");
    const goal = isPersonal ? eff.personalCustomerMeetingGoal : eff.customerMeetingGoal;
    const nameOf = (id: string) =>
      id === viewer.personId ? "You" : (chatPeople.get(id)?.name ?? "Someone");
    return {
      ...act,
      series: monthlySeries(reaches, allowedOwners, "first_sale", month, 6, CUSTOMER_MILESTONES),
      goal,
      teamGoal: eff.customerMeetingGoal,
      personalGoal: eff.personalCustomerMeetingGoal,
      goalFrom: isPersonal
        ? eff.personalCustomerMeetingGoal !== null
          ? nameOf(opt.leaderId)
          : null
        : eff.customerGoalFrom
          ? nameOf(eff.customerGoalFrom)
          : null,
      pace:
        goal !== null && monthOf(today) === month
          ? goalPace(act.counts.first_meeting, goal, today)
          : null,
    };
  }, [opt, viewer, privacy, moves, settings, people, uplines, chatPeople, scope, month, today]);
}

export interface CustomerRate {
  from: CustomerMilestone;
  to: CustomerMilestone;
  fromCount: number;
  toCount: number;
  /** Whole percent, or null with fewer than MIN_SAMPLE names. */
  pct: number | null;
}

export interface CustomerHotspotRow {
  personId: string;
  name: string;
  stage?: BizClass;
  counts: MilestoneCounts<CustomerMilestone>;
  /** Per-column monotonic reach counts for this person in the period (omitted on shared rows). */
  columnCounts?: Record<string, number>;
  rates: CustomerRate[];
  shared?: boolean;
}

export interface CustomerFunnel {
  from: string;
  to: string;
  counts: MilestoneCounts<CustomerMilestone>;
  rates: CustomerRate[];
  /** Per person (the viewer first, then their downline with activity). */
  rows: CustomerHotspotRow[];
  /** Shared per-person rows (loaded via `customer_person_counts` in Supabase mode). */
  sharedRows: CustomerHotspotRow[];
  /** Distinct contacts reaching each non-fixed progress column (or past it) in the period. */
  columnCounts: Record<string, number>;
  /** Contacts moved to Referral source in the period (they passed on names instead of buying). */
  referralSources: number;
  /** Per milestone transition: how many stopped there and became referral sources. */
  referralSourcesByStep: number[];
}

function customerRatesFor(counts: MilestoneCounts<CustomerMilestone>): CustomerRate[] {
  return CUSTOMER_MILESTONES.slice(0, -1).map((m, i): CustomerRate => {
    const next = CUSTOMER_MILESTONES[i + 1];
    const a = counts[m];
    const b = counts[next];
    return {
      from: m,
      to: next,
      fromCount: a,
      toCount: b,
      pct: a >= MIN_SAMPLE ? Math.min(100, Math.round((b / a) * 100)) : null,
    };
  });
}

function useSharedCustomerCounts(
  ownerIds: string[],
  from: string,
  to: string,
): Map<string, MilestoneCounts<CustomerMilestone>> | null {
  const key = `${ownerIds.join(",")}|${from}|${to}`;
  const [state, setState] = useState<{
    key: string;
    counts: Map<string, MilestoneCounts<CustomerMilestone>>;
  } | null>(null);
  useEffect(() => {
    if (!IS_SUPABASE || !ownerIds.length) return;
    let alive = true;
    fetchCustomerCounts(ownerIds, from, to)
      .then((c) => {
        if (alive && c) setState({ key, counts: new Map(Object.entries(c)) });
      })
      .catch((e) => console.warn("[customerPipeline] shared counts", e));
    return () => {
      alive = false;
    };
    // `key` covers ownerIds, from and to.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state?.key === key ? state.counts : null;
}

/** Milestone-to-milestone conversions over the last `periodDays` days (with `customer_person_counts` RPC). */
export function useCustomerFunnel(scope: PipelineScope, periodDays: number): CustomerFunnel | null {
  const opt = usePipelineScope(scope);
  const moves = useCustomerPipelineStore((s) => s.moves);
  const shares = usePipelineStore((s) => s.shares);
  const people = usePeopleStore((s) => s.people);
  const chatPeople = useChatPeople();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const columns = useCustomerColumns(opt?.leaderId);
  const today = localDate();
  const from = localDate(subDays(new Date(), periodDays - 1));
  const sharers = useMemo(
    () =>
      viewer && opt
        ? shares
            .filter((s) => s.viewerId === viewer.personId && !opt.owners.has(s.ownerId))
            .map((s) => s.ownerId)
        : [],
    [shares, viewer, opt],
  );
  const remoteShared = useSharedCustomerCounts(IS_SUPABASE ? sharers : [], from, today);
  return useMemo(() => {
    if (!opt || !viewer) return null;
    const allowedOwners = new Set(
      [...opt.owners].filter(
        (id) => id === viewer.personId || (privacy.get(id)?.contactsAccess ?? "edit") !== "private",
      ),
    );
    const reaches = reachesFor(moves);
    const counts = countReaches(reaches, allowedOwners, from, today, CUSTOMER_MILESTONES);
    const rates = customerRatesFor(counts);
    const byId = new Map(people.map((p) => [p.id, p]));
    const moveLikes = moves.map((m) => ({
      personId: m.entryId,
      ownerId: m.ownerId,
      to: m.to,
      milestone: m.band,
      movedAt: m.movedAt,
    }));
    const rowFor = (
      id: string,
      c: MilestoneCounts<CustomerMilestone>,
      shared: boolean,
      colCounts?: Record<string, number>,
    ): CustomerHotspotRow => {
      const p = byId.get(id);
      const cp = chatPeople.get(id);
      return {
        personId: id,
        name: p?.name ?? cp?.name ?? "Someone",
        stage: p ? effectiveBizClass(p) : cp?.stage,
        counts: c,
        columnCounts: colCounts,
        rates: customerRatesFor(c),
        shared,
      };
    };
    const owners = [...allowedOwners].filter((id) => canSeeStatsOf(people, viewer, id, shares));
    const per = countReachesByOwner(reaches, owners, from, today, CUSTOMER_MILESTONES);
    const perOwnerCols = countColumnProgressByOwner(moveLikes, columns, owners, from, today);
    const rows = owners
      .map((id) => rowFor(id, per.get(id)!, false, perOwnerCols.get(id)))
      .filter(
        (r) =>
          r.counts.contact > 0 ||
          Object.values(r.columnCounts ?? {}).some((v) => v > 0) ||
          r.personId === viewer.personId,
      )
      .sort(
        (a, b) =>
          Number(b.personId === viewer.personId) - Number(a.personId === viewer.personId) ||
          b.counts.contact - a.counts.contact,
      );
    const perSharer = IS_SUPABASE
      ? (remoteShared ?? new Map<string, MilestoneCounts<CustomerMilestone>>())
      : countReachesByOwner(reaches, sharers, from, today, CUSTOMER_MILESTONES);
    const sharedRows = sharers
      .filter((id) => perSharer.has(id))
      .map((id) => rowFor(id, perSharer.get(id)!, true));
    const columnCounts = countColumnProgress(moveLikes, columns, allowedOwners, from, today);
    const referralSources = newReferralSources(moveLikes, allowedOwners, from, today, dayOf);
    const byStep = referralSourcesByStep(
      moveLikes,
      reaches,
      allowedOwners,
      from,
      today,
      CUSTOMER_MILESTONES,
    );
    return {
      from,
      to: today,
      counts,
      rates,
      rows,
      sharedRows,
      columnCounts,
      referralSources,
      referralSourcesByStep: byStep,
    };
  }, [
    opt,
    viewer,
    privacy,
    moves,
    columns,
    shares,
    sharers,
    remoteShared,
    people,
    chatPeople,
    from,
    today,
  ]);
}

/** Alias for `useCustomerFunnel` (inline milestone conversions & hotspots on Customer Pipeline). */
export const useCustomerConversions = useCustomerFunnel;

// ---------------------------------------------------------------------------
// Steps editor
// ---------------------------------------------------------------------------

export interface CustomerStepsEditorBand {
  band: CustomerStepBand;
  steps: (ChainStep<CustomerStep> & {
    ownerName: string;
    hiddenByName: string | null;
    cards: number;
  })[];
}

/** The viewer's customer-board steps per band: inherited (hide/show) and their own (edit). */
export function useCustomerStepsEditor(): CustomerStepsEditorBand[] {
  const viewer = useViewer();
  const people = usePeopleStore((s) => s.people);
  const uplines = usePipelineUplines();
  const steps = useCustomerPipelineStore((s) => s.steps);
  const hides = useCustomerPipelineStore((s) => s.hides);
  const cards = useCustomerPipelineStore((s) => s.cards);
  const chatPeople = useChatPeople();
  return useMemo(() => {
    if (!viewer) return [];
    const chain = chainOf(people, viewer.personId, uplines);
    const counts = new Map<string, number>();
    for (const c of cards) counts.set(c.column, (counts.get(c.column) ?? 0) + 1);
    const name = (id: string) =>
      id === viewer.personId ? "You" : (chatPeople.get(id)?.name ?? "Someone");
    return CUSTOMER_STEP_BANDS.map((band) => ({
      band,
      steps: chainSteps(chain, steps, hides, band).map((s) => ({
        ...s,
        ownerName: s.own ? "You" : firstName(name(s.step.ownerId)),
        hiddenByName: s.hiddenBy ? name(s.hiddenBy) : null,
        cards: counts.get(s.step.id) ?? 0,
      })),
    }));
  }, [viewer, people, steps, hides, cards, chatPeople, uplines]);
}

// ---------------------------------------------------------------------------
// Do not contact & Person kinds
// ---------------------------------------------------------------------------

const NO_IDS: ReadonlySet<string> = new Set();

/**
 * Contacts hidden from every reminder (Today list, event follow-ups):
 * contacts in "Do not contact" on either the customer or recruiting board.
 */
export function useDoNotContactIds(): ReadonlySet<string> {
  const cards = useCustomerPipelineStore((s) => s.cards);
  const prospectCards = usePipelineStore((s) => s.cards);
  return useMemo(() => {
    const ids = doNotContactIds(cards);
    for (const id of prospectDoNotContactIds(prospectCards)) ids.add(id);
    return ids.size ? ids : NO_IDS;
  }, [cards, prospectCards]);
}

/**
 * `personKind` for any person (src/data/pipeline/rules): their type if they
 * are a contact/prospect, and the Referral source tag. Reads recruiting cards
 * and steps, and the customer board's Referral source column.
 */
export function usePersonKinds(): (p: Pick<CrmPerson, "id" | "bizClass" | "tags">) => PersonKind {
  const cards = usePipelineStore((s) => s.cards);
  const steps = usePipelineStore((s) => s.steps);
  const customerCards = useCustomerPipelineStore((s) => s.cards);
  // Nobody sees their own Referral source tag (visibleTags in pipeline/rules).
  const viewerId = useSessionStore((s) => s.user?.personId);
  return useMemo(
    () => personKindOf(cards, steps, referralSourcePersonIds(customerCards), viewerId),
    [cards, steps, customerCards, viewerId],
  );
}

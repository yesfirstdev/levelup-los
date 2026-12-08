/**
 * Pipeline hooks (re-exported from "@/data"). Visibility rules already apply:
 * cards are visible prospects only, activity and conversions count the moves
 * of prospects owned by people in the chosen scope (always inside the
 * viewer's own team), and per-person rows follow canSeeStatsOf.
 */
import { useEffect, useMemo, useState } from "react";
import { IS_SUPABASE } from "@/lib/config";
import {
  usePeopleStore,
  effectiveBizClass,
  isArchived,
  isContact,
  isTeamMember,
  type BizClass,
  type CrmPerson,
  type ListTier,
} from "@/stores/peopleStore";
import { localDate } from "@/lib/dates";
import { subDays } from "date-fns";
import { contactOwnerId, downlineIds, visibleTeamIds } from "../access";
import { useLastContactMap } from "../crm";
import { useVisibleIds } from "../people";
import { useViewer } from "../session";
import { canEditRecruitingFor, canSeeRecruitingFor, useUplinePrivacyMap } from "../uplinePrivacy";
import { useChatPeople, useWorkspaceMembers } from "../chat/hooks";
import { useRemoteStore } from "../remote/extras";
import { fetchPipelineCounts } from "../remote";
import { usePipelineStore } from "./store";
import {
  automaticViewers,
  bandBreakdown,
  biggestGap,
  boardCards,
  canSeeStatsOf,
  chainOf,
  chainSteps,
  countColumnProgress,
  countColumnProgressByOwner,
  countReaches,
  countReachesByOwner,
  daysInColumn,
  dayOf,
  effectiveSettings,
  gapTip,
  goalPace,
  isDueForRevisit,
  isMilestoneBand,
  isStale,
  monthActivity,
  monthBounds,
  monthOf,
  monthlySeries,
  reachesOf,
  recruitingBand,
  shiftMonth,
  resolveColumn,
  transitionStats,
  type BandBreakdown,
  type ChainStep,
  type GoalPace,
  type MilestoneCounts,
  type Reach,
  type TransitionStat,
} from "./rules";
import {
  MILESTONES,
  NOT_INTERESTED,
  POST_REGISTRATION_BAND,
  RECRUITING_BOARD,
  REFERRAL_SOURCE,
  REVISIT,
  STEP_BANDS,
  type BoardKind,
  type ConversionTargets,
  type CustomerConversionTargets,
  type PipelineCard,
  type PipelineColumn,
  type PipelineMove,
  type PipelineScope,
  type RecruitingBand,
  type StatRequest,
  type StatShare,
  type StepTargets,
  type RecruitingStepBand,
} from "./types";
import { columnsFor, isRegisteredPerson } from "./rules";
import { revisitHint, type CheckInMonths } from "./checkIns";
import { afterRegistered, zonedDay, type AfterRegisteredCard } from "./afterRegistered";
import {
  registeredBandCount,
  registeredColumnViews,
  registeredProfile,
  type RegisteredProfile,
} from "./boardView";
import { useWorkspaceTimezone } from "../workspaceTimezone";
import { useBoardDef, useStageNames } from "../stageNames/hooks";
import { ratingRank, type ContactRating } from "../rating";
import { useReferralIndex } from "../referrals/hooks";
import { referralSourcesByStep } from "../referrals/rules";

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------

const NO_UPLINES: string[] = [];
let uplineCache: { chain: unknown; ids: string[] } | null = null;
/** Real accounts: the signed-in person's sponsor line (root first); [] in the demo. */
function useUplines(): string[] {
  const chain = useRemoteStore((s) => s.chain);
  if (!chain.length) return NO_UPLINES;
  if (uplineCache?.chain !== chain) uplineCache = { chain, ids: chain.map((c) => c.personId) };
  return uplineCache.ids;
}

let reachCache: { moves: PipelineMove[]; reaches: Reach[] } | null = null;
/** Milestones reached, computed once per moves table. */
function reachesFor(moves: PipelineMove[]): Reach[] {
  if (reachCache?.moves !== moves) reachCache = { moves, reaches: reachesOf(moves) };
  return reachCache.reaches;
}

const firstName = (name: string): string => name.split(" ")[0] ?? name;

/** Real accounts: the signed-in person's sponsor line (root first); [] in the demo. */
export const usePipelineUplines = useUplines;

/** Who may use the pipeline: everyone but candidates. */
export function usePipelineAccess(): { enabled: boolean; personId: string | null } {
  const viewer = useViewer();
  return {
    enabled: !!viewer && viewer.role !== "candidate",
    personId: viewer?.personId ?? null,
  };
}

export interface ScopeOption {
  value: PipelineScope;
  label: string;
  /** The leader whose team (and steps) the scope shows. */
  leaderId: string;
  /** People whose prospects count. */
  owners: Set<string>;
}

/** The scopes the viewer can pick: whole team, own prospects, each downline leader's team. */
export function usePipelineScopes(): ScopeOption[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate") return [];
    const me = viewer.personId;
    const within = (root: string) => {
      const out = new Set<string>();
      for (const id of downlineIds(people, root)) if (ids.has(id)) out.add(id);
      return out;
    };
    const team = within(me);
    const out: ScopeOption[] = [
      { value: "team", label: "Whole team", leaderId: me, owners: team },
      { value: "mine", label: "My prospects", leaderId: me, owners: new Set([me]) },
    ];
    const leaders = people
      .filter(
        (p) =>
          p.id !== me &&
          ids.has(p.id) &&
          isTeamMember(p) &&
          people.some((c) => c.sponsorId === p.id && isTeamMember(c)),
      )
      .map((p) => ({ p, owners: within(p.id) }))
      .filter((l) => l.owners.size > 1)
      .sort((a, b) => b.owners.size - a.owners.size || a.p.name.localeCompare(b.p.name));
    for (const { p, owners } of leaders) {
      out.push({ value: `leader:${p.id}`, label: `${p.name}'s team`, leaderId: p.id, owners });
    }
    return out;
  }, [people, ids, viewer]);
}

/**
 * The chosen scope, resolving `person:<id>` / `person:<id>:mine` dynamically for
 * any visible Tier-1 team member (returning `undefined` for crosslines so we
 * never leak), and falling back to whole team for standard scopes.
 */
export function useScope(scope: PipelineScope): ScopeOption | undefined {
  const scopes = usePipelineScopes();
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate") return undefined;
    if (scope.startsWith("person:")) {
      const raw = scope.slice("person:".length);
      const personal = raw.endsWith(":mine");
      const targetId = personal ? raw.slice(0, -":mine".length) : raw;
      const visibleTeam = visibleTeamIds(people, viewer);
      if (!targetId || !visibleTeam.has(targetId)) return undefined;
      const target = people.find((p) => p.id === targetId && isTeamMember(p));
      if (!target) return undefined;
      if (personal) {
        return {
          value: scope,
          label: target.name,
          leaderId: targetId,
          owners: new Set([targetId]),
        };
      }
      const owners = new Set<string>();
      for (const id of downlineIds(people, targetId)) if (ids.has(id)) owners.add(id);
      return {
        value: scope,
        label: `${target.name}'s team`,
        leaderId: targetId,
        owners,
      };
    }
    return scopes.find((s) => s.value === scope) ?? scopes[0];
  }, [scopes, scope, people, ids, viewer]);
}

/** The board's columns for a person (their chain's steps, minus hidden ones). */
export function usePipelineColumns(personId: string | undefined): PipelineColumn[] {
  const people = usePeopleStore((s) => s.people);
  const uplines = useUplines();
  const steps = usePipelineStore((s) => s.steps);
  const hides = usePipelineStore((s) => s.hides);
  const chatPeople = useChatPeople();
  const viewer = useViewer();
  const def = useBoardDef("recruiting");
  const settings = usePipelineStore((s) => s.settings);
  return useMemo(() => {
    if (!personId) return [];
    // The Not interested hint names the interval the viewer is using.
    const revisit = revisitHint(
      effectiveSettings(chainOf(people, viewer?.personId ?? personId, uplines), settings).checkIns
        .notInterested,
    );
    return columnsFor(chainOf(people, personId, uplines), steps, hides, def).map((c0) => {
      const c = c0.id === NOT_INTERESTED && c0.kind === "fixed" ? { ...c0, hint: revisit } : c0;
      return c.ownerId
        ? {
            ...c,
            ownerName:
              c.ownerId === viewer?.personId
                ? "You"
                : firstName(chatPeople.get(c.ownerId)?.name ?? "A leader"),
          }
        : c;
    });
  }, [people, personId, steps, hides, chatPeople, viewer, uplines, def, settings]);
}

/** "Maria" or "You". */
function useNamer(): (id: string | undefined) => string {
  const chatPeople = useChatPeople();
  const viewer = useViewer();
  return useMemo(
    () => (id) => {
      if (!id) return "";
      if (id === viewer?.personId) return "You";
      return chatPeople.get(id)?.name ?? "Someone";
    },
    [chatPeople, viewer],
  );
}

// ---------------------------------------------------------------------------
// Board
// ---------------------------------------------------------------------------

export interface BoardCard {
  /** The card's id: a prospect's person id (on the customer board, a list entry id). */
  personId: string;
  name: string;
  ownerId: string;
  ownerName: string;
  ownerStage: BizClass | undefined;
  /** Column on this board. */
  column: string;
  /** The card's own column (a step this board may show under its milestone) and its band. */
  cardColumn: string;
  band: string;
  /** The card's own column when this board shows it under its milestone. */
  elsewhere: { label: string; ownerName: string } | null;
  days: number;
  stale: boolean;
  /** Hot / Warm / Cold, or not rated. */
  rating: ContactRating | null;
  source: string | null;
  enteredAt: string;
  /** Customer board: still on the list (not contacted yet), so no age. */
  listed?: boolean;
  /** An outcome (Not interested, Do not contact), shown dimmed (not Referral source). */
  dim?: boolean;
  /** Who referred them, as the viewer sees it (null: nobody, or nobody the viewer sees). */
  referredBy?: string | null;
  /** How many people they referred (src/data/referrals). */
  referrals?: number;
  /**
   * A registered person's card (an apprentice or IBO in Registered or a step after it, only on a board
   * that has steps after Registered). It has no rating or source and is never `listed` or `dim`.
   */
  registered?: boolean;
  /** Registered cards: the person's class (their avatar). */
  personStage?: BizClass;
  /** Registered cards: in the finishing column (the last step), where nothing goes stale. */
  finishing?: boolean;
  /** Unified Contact connection closeness tier (A / B / C). */
  listTier?: ListTier | null;
  /** Revisit date ("YYYY-MM-DD") when parked in a revisit-capable outcome column. */
  revisitAt?: string | null;
  /** Revisit context note (<= 500 chars). */
  revisitNote?: string | null;
  /** True when surfaced in the virtual "Ready to revisit" column (`revisitAt <= today`). */
  dueRevisit?: boolean;
  /** Whether the viewer may move/edit this card (respects upline privacy). */
  canEdit?: boolean;
}

export interface BoardColumn<B extends string = RecruitingBand> {
  column: PipelineColumn<B>;
  cards: BoardCard[];
  /** Milestones: reached in the chosen month. */
  reached: number | null;
  /**
   * The finishing column (the last step after Registered): how many cards arrived before this month.
   * They are counted here, not listed in `cards`. Undefined for every other column.
   */
  earlier?: number;
}

export interface BoardBand<B extends string = RecruitingBand> {
  milestone: B;
  columns: BoardColumn<B>[];
  /** Cards in the band now (Registered: registered in the month). */
  count: number;
}

export interface RegisteredCard {
  personId: string;
  name: string;
  ownerId: string;
  ownerName: string;
  ownerStage: BizClass | undefined;
  day: string;
}

export interface PipelineBoard<B extends string = RecruitingBand> {
  columns: PipelineColumn<B>[];
  bands: BoardBand<B>[];
  /**
   * Recruiting: the month's registrations (the customer board has none). Empty when the board has steps
   * after Registered: registered people are then real cards in the Registered band's columns.
   */
  registered: { cards: RegisteredCard[]; total: number };
  /** Prospects in progress (registered people on cards after Registered are not counted). */
  inProgress: number;
  /** The board has a step after Registered: registered people have cards in it. */
  afterRegistered?: boolean;
}

/** The recruiting board for a scope: current cards, plus the month's registrations. */
export function useRecruitingBoard(
  scope: PipelineScope,
  month: string,
  enabled = true,
): PipelineBoard | null {
  const opt = useScope(scope);
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const data = usePipelineStore();
  const lastContact = useLastContactMap();
  const columns = usePipelineColumns(opt?.leaderId);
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
        (id) =>
          id === viewer.personId || (privacy.get(id)?.recruitingAccess ?? "edit") !== "private",
      ),
    );
    const ownerOf = (p: CrmPerson): string | null =>
      isContact(p) ? contactOwnerId(p) : (p.sponsorId ?? null);
    const contacts = people.filter((p) => {
      if (!ids.has(p.id) || !isContact(p) || isArchived(p)) return false;
      const o = contactOwnerId(p);
      return !!o && allowedOwners.has(o) && canSeeRecruitingFor(viewer, p, privacy, people);
    });
    const registeredTeam = people.filter(
      (p) => ids.has(p.id) && isRegisteredPerson(p) && !!p.sponsorId && opt.owners.has(p.sponsorId),
    );
    const byColumn = new Map<string, BoardCard[]>(columns.map((c) => [c.id, []]));
    for (const { person, card } of boardCards(contacts, data.cards)) {
      const step = stepById.get(card.column);
      const band = recruitingBand(card.column, data.steps);
      const dueRevisit = isDueForRevisit(card, todayDay);
      const col = dueRevisit ? REVISIT : resolveColumn(card.column, band, colIds);
      const oId = ownerOf(person)!;
      const o = byId.get(oId);
      byColumn.get(col)?.push({
        personId: person.id,
        name: person.name,
        ownerId: oId,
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
        stale:
          !dueRevisit &&
          isMilestoneBand(band) &&
          isStale(card.enteredAt, lastContact.get(person.id), today),
        rating: person.rating ?? card.rating ?? null,
        dim: !dueRevisit && band === "out" && card.column !== REFERRAL_SOURCE,
        source: card.source ?? person.howKnown ?? null,
        listTier: person.listTier ?? null,
        revisitAt: card.revisitAt ?? null,
        revisitNote: card.revisitNote ?? null,
        dueRevisit,
        canEdit: canEditRecruitingFor(viewer, person, privacy, people),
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
    const reached = countReaches(reaches, allowedOwners, from, to);

    // Registered in the month: people still in the CRM get a card.
    const regReaches = reaches.filter(
      (r) =>
        r.milestone === "registered" &&
        r.day >= from &&
        r.day <= to &&
        allowedOwners.has(r.ownerId),
    );
    const regCards: RegisteredCard[] = [];
    for (const r of regReaches) {
      const p = byId.get(r.personId);
      if (!p || !ids.has(p.id)) continue;
      const o = byId.get(r.ownerId);
      regCards.push({
        personId: p.id,
        name: p.name,
        ownerId: r.ownerId,
        ownerName: o ? firstName(o.name) : "",
        ownerStage: o ? effectiveBizClass(o) : undefined,
        day: r.day,
      });
    }
    regCards.sort((a, b) => b.day.localeCompare(a.day));

    // Steps after Registered: registered people are cards in Registered and in those steps.
    const after = afterRegistered({
      columns,
      steps: data.steps,
      people: registeredTeam,
      cards: data.cards,
      moves: data.moves,
      today: todayDay,
      timeZone,
    });
    const afterViews = new Map(registeredColumnViews(after).map((v) => [v.column.id, v]));
    const registeredCard = (c: AfterRegisteredCard, finishing: boolean): BoardCard => {
      const person = byId.get(c.personId)!;
      const o = person.sponsorId ? byId.get(person.sponsorId) : undefined;
      const own = c.cardColumn ? stepById.get(c.cardColumn) : undefined;
      return {
        personId: person.id,
        name: person.name,
        ownerId: person.sponsorId!,
        ownerName: o ? firstName(o.name) : "",
        ownerStage: o ? effectiveBizClass(o) : undefined,
        column: c.column,
        cardColumn: c.cardColumn ?? c.column,
        band: POST_REGISTRATION_BAND,
        elsewhere: own
          ? { label: own.label, ownerName: firstName(byId.get(own.ownerId)?.name ?? "") }
          : null,
        days: daysInColumn(c.enteredAt, today),
        stale: !finishing && isStale(c.enteredAt, lastContact.get(person.id), today),
        rating: null,
        source: null,
        enteredAt: c.enteredAt,
        registered: true,
        personStage: effectiveBizClass(person),
        finishing,
        canEdit: person.id !== viewer.personId,
      };
    };

    let inProgress = 0;
    const bands: BoardBand[] = RECRUITING_BOARD.bands.map(({ id: m }) => {
      const cols = columns
        .filter((c) => c.band === m)
        .map((column): BoardColumn => {
          const view = m === POST_REGISTRATION_BAND ? afterViews.get(column.id) : undefined;
          if (view)
            return {
              column,
              cards: view.cards.map((c) => registeredCard(c, view.earlier !== null)),
              reached: null,
              ...(view.earlier !== null ? { earlier: view.earlier } : {}),
            };
          return {
            column,
            cards: m === "registered" ? [] : (byColumn.get(column.id) ?? []),
            reached: column.kind === "milestone" && isMilestoneBand(m) ? reached[m] : null,
          };
        });
      const count =
        m === "registered"
          ? after.enabled
            ? registeredBandCount([...afterViews.values()])
            : regReaches.length
          : cols.reduce((s, c) => s + c.cards.length, 0);
      if (m !== "registered" && m !== "out") inProgress += count;
      return { milestone: m, columns: cols, count };
    });
    return {
      columns,
      bands,
      registered: after.enabled
        ? { cards: [], total: 0 }
        : { cards: regCards, total: regReaches.length },
      inProgress,
      afterRegistered: after.enabled,
    };
  }, [
    enabled,
    opt,
    viewer,
    privacy,
    people,
    ids,
    data,
    lastContact,
    columns,
    month,
    today,
    refs,
    timeZone,
  ]);
}

// ---------------------------------------------------------------------------
// Activity (milestones reached) and the first-meeting goal
// ---------------------------------------------------------------------------

export interface PipelineActivity {
  counts: MilestoneCounts;
  previous: MilestoneCounts;
  partial: boolean;
  series: { key: string; count: number }[];
  /** Active goal for this scope: personal goal for "mine" / `person:<id>:mine`, else team goal. */
  goal: number | null;
  /** Team monthly goal for `opt.leaderId` (inherited or own). */
  teamGoal: number;
  /** Personal monthly goal for `opt.leaderId` (own-only; null when unset). */
  personalGoal: number | null;
  /** Who set the active goal ("You", "Maria Reyes"), null for the default. */
  goalFrom: string | null;
  /** Current month only. */
  pace: GoalPace | null;
}

export function usePipelineActivity(scope: PipelineScope, month: string): PipelineActivity | null {
  const opt = useScope(scope);
  const people = usePeopleStore((s) => s.people);
  const uplines = useUplines();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const moves = usePipelineStore((s) => s.moves);
  const settings = usePipelineStore((s) => s.settings);
  const name = useNamer();
  const today = localDate();
  return useMemo(() => {
    if (!opt || !viewer) return null;
    const allowedOwners = new Set(
      [...opt.owners].filter(
        (id) =>
          id === viewer.personId || (privacy.get(id)?.recruitingAccess ?? "edit") !== "private",
      ),
    );
    const reaches = reachesFor(moves);
    const act = monthActivity(reaches, allowedOwners, month, today);
    const eff = effectiveSettings(chainOf(people, opt.leaderId, uplines), settings);
    const isPersonal = scope === "mine" || scope.endsWith(":mine");
    const goal = isPersonal ? eff.personalMg1Goal : eff.mg1Goal;
    return {
      ...act,
      series: monthlySeries(reaches, allowedOwners, "first_meeting", month, 6),
      goal,
      teamGoal: eff.mg1Goal,
      personalGoal: eff.personalMg1Goal,
      goalFrom: isPersonal
        ? eff.personalMg1Goal !== null
          ? name(opt.leaderId)
          : null
        : eff.goalFrom
          ? name(eff.goalFrom)
          : null,
      pace:
        goal !== null && monthOf(today) === month
          ? goalPace(act.counts.first_meeting, goal, today)
          : null,
    };
  }, [opt, viewer, privacy, people, moves, settings, name, month, today, scope, uplines]);
}

/** Months that have activity (oldest first, up to 12), always including this one. */
export function usePipelineMonths(): string[] {
  const moves = usePipelineStore((s) => s.moves);
  const today = localDate();
  return useMemo(() => {
    const cur = monthOf(today);
    let first = cur;
    for (const m of moves) {
      const k = monthOf(dayOf(m.movedAt));
      if (k < first) first = k;
    }
    const out: string[] = [];
    for (let k = cur; out.length < 12 && k >= first; k = shiftMonth(k, -1)) out.unshift(k);
    return out;
  }, [moves, today]);
}

/** Numbers for the My business tile: this month's first meetings and the board by band. */
export function usePipelineSummary(): {
  mg1: number;
  goal: number;
  bands: Record<RecruitingBand, number>;
} | null {
  const month = monthOf(localDate());
  const board = useRecruitingBoard("team", month);
  const act = usePipelineActivity("team", month);
  return useMemo(() => {
    if (!board || !act) return null;
    const bands = Object.fromEntries(board.bands.map((b) => [b.milestone, b.count])) as Record<
      RecruitingBand,
      number
    >;
    return { mg1: act.counts.first_meeting, goal: act.goal ?? 0, bands };
  }, [board, act]);
}

// ---------------------------------------------------------------------------
// Team & personal settings / goals
// ---------------------------------------------------------------------------

export interface TeamSettingsView {
  /** The leader whose settings these are. */
  personId: string;
  mg1Goal: number;
  goalFrom: string | null;
  goalFromId: string | null;
  customerMeetingGoal: number;
  customerGoalFrom: string | null;
  customerGoalFromId: string | null;
  personalMg1Goal: number | null;
  personalCustomerMeetingGoal: number | null;
  targets: ConversionTargets;
  targetsFrom: string | null;
  targetsFromId: string | null;
  customerTargets: CustomerConversionTargets;
  customerTargetsFrom: string | null;
  customerTargetsFromId: string | null;
  stepTargets: StepTargets;
  ownStepTargets: StepTargets;
  /** The viewer's own team: they may change it. */
  canEdit: boolean;
  /** What the viewer would inherit if they cleared their own values. */
  inherited: {
    mg1Goal: number;
    customerMeetingGoal: number;
    targets: ConversionTargets;
    customerTargets: CustomerConversionTargets;
    stepTargets: StepTargets;
    from: string | null;
    customerFrom: string | null;
    targetsFrom: string | null;
    customerTargetsFrom: string | null;
  };
}

export function useTeamSettings(scope: PipelineScope): TeamSettingsView | null {
  const opt = useScope(scope);
  const people = usePeopleStore((s) => s.people);
  const uplines = useUplines();
  const settings = usePipelineStore((s) => s.settings);
  const viewer = useViewer();
  const name = useNamer();
  return useMemo(() => {
    if (!opt || !viewer) return null;
    const chain = chainOf(people, opt.leaderId, uplines);
    const eff = effectiveSettings(chain, settings);
    const up = effectiveSettings(chain.slice(0, -1), settings);
    return {
      personId: opt.leaderId,
      mg1Goal: eff.mg1Goal,
      goalFrom: eff.goalFrom ? name(eff.goalFrom) : null,
      goalFromId: eff.goalFrom,
      customerMeetingGoal: eff.customerMeetingGoal,
      customerGoalFrom: eff.customerGoalFrom ? name(eff.customerGoalFrom) : null,
      customerGoalFromId: eff.customerGoalFrom,
      personalMg1Goal: eff.personalMg1Goal,
      personalCustomerMeetingGoal: eff.personalCustomerMeetingGoal,
      targets: eff.targets,
      targetsFrom: eff.targetsFrom ? name(eff.targetsFrom) : null,
      targetsFromId: eff.targetsFrom,
      customerTargets: eff.customerTargets,
      customerTargetsFrom: eff.customerTargetsFrom ? name(eff.customerTargetsFrom) : null,
      customerTargetsFromId: eff.customerTargetsFrom,
      stepTargets: eff.stepTargets,
      ownStepTargets: eff.ownStepTargets,
      canEdit: opt.leaderId === viewer.personId && viewer.role !== "candidate",
      inherited: {
        mg1Goal: up.mg1Goal,
        customerMeetingGoal: up.customerMeetingGoal,
        targets: up.targets,
        customerTargets: up.customerTargets,
        stepTargets: up.stepTargets,
        from: up.goalFrom ? name(up.goalFrom) : null,
        customerFrom: up.customerGoalFrom ? name(up.customerGoalFrom) : null,
        targetsFrom: up.targetsFrom ? name(up.targetsFrom) : null,
        customerTargetsFrom: up.customerTargetsFrom ? name(up.customerTargetsFrom) : null,
      },
    };
  }, [opt, people, settings, viewer, name, uplines]);
}

export interface PipelineGoalsView {
  board: BoardKind;
  /** Whose goals these are (self, or a downline inspected via `person:<id>`). */
  personId: string;
  /** Team monthly meeting goal (inherited down sponsor chain when unset). */
  teamGoal: number;
  teamGoalFrom: string | null;
  teamGoalFromId: string | null;
  /** Own-only personal monthly meeting goal (null when unset; never inherited). */
  personalGoal: number | null;
  /** True when `personId` explicitly set their own team goal (not inherited). */
  ownTeamGoal: boolean;
  /** What `personId` would inherit if they cleared their own team goal. */
  inherited: { teamGoal: number; from: string | null };
  /** True when the viewer is editing their own goals. */
  canEdit: boolean;
}

/** Adaptive Team + Personal monthly meeting goals for either pipeline and any scope. */
export function usePipelineGoals(board: BoardKind, scope: PipelineScope): PipelineGoalsView | null {
  const s = useTeamSettings(scope);
  return useMemo(() => {
    if (!s) return null;
    if (board === "customer") {
      return {
        board,
        personId: s.personId,
        teamGoal: s.customerMeetingGoal,
        teamGoalFrom: s.customerGoalFrom,
        teamGoalFromId: s.customerGoalFromId,
        personalGoal: s.personalCustomerMeetingGoal,
        ownTeamGoal: s.customerGoalFromId === s.personId,
        inherited: {
          teamGoal: s.inherited.customerMeetingGoal,
          from: s.inherited.customerFrom,
        },
        canEdit: s.canEdit,
      };
    }
    return {
      board,
      personId: s.personId,
      teamGoal: s.mg1Goal,
      teamGoalFrom: s.goalFrom,
      teamGoalFromId: s.goalFromId,
      personalGoal: s.personalMg1Goal,
      ownTeamGoal: s.goalFromId === s.personId,
      inherited: {
        teamGoal: s.inherited.mg1Goal,
        from: s.inherited.from,
      },
      canEdit: s.canEdit,
    };
  }, [board, s]);
}

// ---------------------------------------------------------------------------
// Prospect check-in intervals
// ---------------------------------------------------------------------------

export interface CheckInSettingsView {
  /** The four intervals in use for the viewer. */
  months: CheckInMonths;
  /** Whose they are (name); null = the app's defaults. */
  from: string | null;
  fromId: string | null;
  /** The viewer set them themselves (so using the upline's again does something). */
  own: boolean;
  /** What the viewer would use if they cleared their own. */
  inherited: { months: CheckInMonths; from: string | null };
}

/** The viewer's prospect check-in intervals: their own, else the nearest upline's, else the defaults. */
export function useCheckInSettings(): CheckInSettingsView {
  const people = usePeopleStore((s) => s.people);
  const uplines = useUplines();
  const settings = usePipelineStore((s) => s.settings);
  const viewer = useViewer();
  const name = useNamer();
  return useMemo(() => {
    const chain = viewer ? chainOf(people, viewer.personId, uplines) : [];
    const eff = effectiveSettings(chain, settings);
    const up = effectiveSettings(chain.slice(0, -1), settings);
    return {
      months: eff.checkIns,
      from: eff.checkInsFrom ? name(eff.checkInsFrom) : null,
      fromId: eff.checkInsFrom,
      own: !!viewer && eff.checkInsFrom === viewer.personId,
      inherited: { months: up.checkIns, from: up.checkInsFrom ? name(up.checkInsFrom) : null },
    };
  }, [people, settings, viewer, name, uplines]);
}

/** The recruiting board's cards (Today reads their rating and column). */
export function usePipelineCards(): PipelineCard[] {
  return usePipelineStore((s) => s.cards);
}

// ---------------------------------------------------------------------------
// Conversions
// ---------------------------------------------------------------------------

export interface HotspotRow {
  personId: string;
  name: string;
  stage: BizClass | undefined;
  counts: MilestoneCounts;
  /** Per-column monotonic reach counts for this person in the period (omitted on shared rows). */
  columnCounts?: Record<string, number>;
  stats: TransitionStat[];
  /** Shared with the viewer (outside their team). */
  shared: boolean;
}

export interface PipelineConversions {
  from: string;
  to: string;
  counts: MilestoneCounts;
  stats: TransitionStat[];
  gap: TransitionStat | null;
  tip: string | null;
  breakdowns: BandBreakdown[];
  targets: ConversionTargets;
  rows: HotspotRow[];
  sharedRows: HotspotRow[];
  /** Distinct contacts reaching each non-fixed progress column (or past it) in the period. */
  columnCounts: Record<string, number>;
  /**
   * Per step between milestones (as `stats`): of those who stopped there in
   * the period, how many became referral sources (passed on names instead).
   */
  referralSources: number[];
}

/**
 * Real accounts: milestone totals of people who shared their numbers with you
 * (their prospects and moves aren't loaded; pipeline_person_counts() returns
 * totals only). Null while loading; the demo computes them from its moves.
 */
function useSharedCounts(
  ownerIds: string[],
  from: string,
  to: string,
): Map<string, MilestoneCounts> | null {
  const key = `${ownerIds.join(",")}|${from}|${to}`;
  const [state, setState] = useState<{ key: string; counts: Map<string, MilestoneCounts> } | null>(
    null,
  );
  useEffect(() => {
    if (!IS_SUPABASE || !ownerIds.length) return;
    let alive = true;
    fetchPipelineCounts(ownerIds, from, to)
      .then((c) => {
        if (alive && c) setState({ key, counts: new Map(Object.entries(c)) });
      })
      .catch((e) => console.warn("[pipeline] shared counts", e));
    return () => {
      alive = false;
    };
    // `key` covers ownerIds, from and to.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state?.key === key ? state.counts : null;
}

export const PERIODS = [30, 90, 180, 365] as const;
export type PeriodDays = (typeof PERIODS)[number];

export function usePipelineConversions(
  scope: PipelineScope,
  periodDays: PeriodDays,
): PipelineConversions | null {
  const opt = useScope(scope);
  const people = usePeopleStore((s) => s.people);
  const uplines = useUplines();
  const moves = usePipelineStore((s) => s.moves);
  const settings = usePipelineStore((s) => s.settings);
  const shares = usePipelineStore((s) => s.shares);
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const columns = usePipelineColumns(opt?.leaderId);
  const chatPeople = useChatPeople();
  const names = useStageNames("recruiting");
  const today = localDate();
  const from = localDate(subDays(new Date(), periodDays - 1));
  const to = today;
  // People outside the scope who shared their numbers with you.
  const sharers = useMemo(
    () =>
      viewer && opt
        ? shares
            .filter((s) => s.viewerId === viewer.personId && !opt.owners.has(s.ownerId))
            .map((s) => s.ownerId)
        : [],
    [shares, viewer, opt],
  );
  const remoteShared = useSharedCounts(IS_SUPABASE ? sharers : [], from, to);
  return useMemo(() => {
    if (!opt || !viewer) return null;
    const allowedOwners = new Set(
      [...opt.owners].filter(
        (id) =>
          id === viewer.personId || (privacy.get(id)?.recruitingAccess ?? "edit") !== "private",
      ),
    );
    const reaches = reachesFor(moves);
    const counts = countReaches(reaches, allowedOwners, from, to);
    const { targets } = effectiveSettings(chainOf(people, opt.leaderId, uplines), settings);
    const stats = transitionStats(counts, targets);
    const gap = biggestGap(stats);
    const breakdowns = STEP_BANDS.map((b) =>
      bandBreakdown(moves, reaches, columns, allowedOwners, b, from, to),
    );
    const byId = new Map(people.map((p) => [p.id, p]));
    const rowFor = (
      id: string,
      c: MilestoneCounts,
      shared: boolean,
      colCounts?: Record<string, number>,
    ): HotspotRow => {
      const p = byId.get(id);
      const cp = chatPeople.get(id);
      return {
        personId: id,
        name: p?.name ?? cp?.name ?? "Someone",
        stage: p ? effectiveBizClass(p) : cp?.stage,
        counts: c,
        columnCounts: colCounts,
        stats: transitionStats(c, targets),
        shared,
      };
    };
    const own = [...allowedOwners].filter((id) => canSeeStatsOf(people, viewer, id, shares));
    const perOwner = countReachesByOwner(reaches, own, from, to);
    const perOwnerCols = countColumnProgressByOwner(moves, columns, own, from, to);
    const rows = own
      .map((id) => rowFor(id, perOwner.get(id)!, false, perOwnerCols.get(id)))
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
      ? (remoteShared ?? new Map<string, MilestoneCounts>())
      : countReachesByOwner(reaches, sharers, from, to);
    const sharedRows = sharers
      .filter((id) => perSharer.has(id))
      .map((id) => rowFor(id, perSharer.get(id)!, true));
    const columnCounts = countColumnProgress(moves, columns, allowedOwners, from, to);
    const stall = gap ? breakdowns.find((b) => b.band === gap.from) : undefined;
    return {
      from,
      to,
      counts,
      stats,
      gap,
      tip: gap ? gapTip(gap, stall, names) : null,
      breakdowns,
      targets,
      rows,
      sharedRows,
      columnCounts,
      referralSources: referralSourcesByStep(moves, reaches, allowedOwners, from, to, MILESTONES),
    };
  }, [
    opt,
    viewer,
    privacy,
    from,
    to,
    moves,
    people,
    settings,
    columns,
    shares,
    sharers,
    remoteShared,
    chatPeople,
    uplines,
    names,
  ]);
}

// ---------------------------------------------------------------------------
// One prospect (profile card)
// ---------------------------------------------------------------------------

export interface ProspectPipeline {
  /** On the board now (a prospect whose card isn't dropped). */
  onBoard: boolean;
  dropped: boolean;
  card: PipelineCard | null;
  /** The card's column as the viewer's board shows it. */
  column: PipelineColumn | null;
  /** The card's own step, when the viewer's board shows it under its milestone. */
  ownStep: string | null;
  days: number;
  stale: boolean;
  history: {
    id: string;
    to: string;
    toLabel: string;
    milestone: RecruitingBand;
    at: string;
    by: string;
  }[];
  /** The viewer's board columns (for "Move to…"). */
  columns: PipelineColumn[];
  ownerId: string | null;
  /**
   * A registered person whose card is in progress on the viewer's board (it has steps after Registered):
   * where it is. Null for a prospect, and for a registered person who is finished or not on the board.
   */
  registered: (RegisteredProfile & { days: number; stale: boolean }) | null;
  /** A registered person taken off the board (on a board with steps after Registered): can be put back. */
  registeredDropped: boolean;
  /** False when view-only or for the viewer's own card. */
  canMove: boolean;
  revisitAt?: string | null;
  revisitNote?: string | null;
  dueRevisit?: boolean;
}

export function useProspectPipeline(personId: string | undefined): ProspectPipeline | null {
  const viewer = useViewer();
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const privacy = useUplinePrivacyMap();
  const data = usePipelineStore();
  const lastContact = useLastContactMap();
  const columns = usePipelineColumns(viewer?.personId);
  const name = useNamer();
  const today = localDate();
  const timeZone = useWorkspaceTimezone();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate" || !personId || !ids.has(personId)) return null;
    const person = people.find((p) => p.id === personId);
    if (!person || isArchived(person)) return null;
    const contact = isContact(person);
    const registered = isRegisteredPerson(person);
    if (!contact && !registered) return null;
    if (contact && !canSeeRecruitingFor(viewer, person, privacy, people)) return null;
    const moves = data.moves
      .filter((m) => m.personId === personId)
      .sort((a, b) => b.movedAt.localeCompare(a.movedAt));
    const stored = data.cards.find((c) => c.personId === personId) ?? null;
    const onRecruiting =
      contact && (person.bizClass === "prospect" || (!!stored && !stored.droppedAt));
    const todayDay = timeZone ? zonedDay(new Date().toISOString(), timeZone) : today;
    // A registered person on a board with steps after Registered: in progress, finished or off it.
    const after = registered
      ? afterRegistered({
          columns,
          steps: data.steps,
          people: [person],
          cards: data.cards,
          moves: data.moves,
          today: todayDay,
          timeZone,
        })
      : null;
    const reg = after ? registeredProfile(after, personId) : null;
    if (!onRecruiting && !stored && moves.length === 0 && !reg) return null;
    const card = contact
      ? (boardCards([person], stored ? [stored] : [])[0]?.card ?? stored)
      : stored;
    const colIds = new Set(columns.map((c) => c.id));
    const stepById = new Map(data.steps.map((s) => [s.id, s]));
    const labelOf = (id: string, band: RecruitingBand) =>
      columns.find((c) => c.id === id)?.label ??
      stepById.get(id)?.label ??
      columns.find((c) => c.id === band)?.label ??
      id;
    let column: PipelineColumn | null = null;
    let ownStep: string | null = null;
    if (card) {
      const id = resolveColumn(card.column, recruitingBand(card.column, data.steps), colIds);
      column = columns.find((c) => c.id === id) ?? null;
      if (id !== card.column) ownStep = stepById.get(card.column)?.label ?? null;
    }
    const dueRevisit = !!card && isDueForRevisit(card, todayDay);
    return {
      onBoard: onRecruiting && !!card && !card.droppedAt,
      dropped: contact && !!card?.droppedAt,
      card,
      column,
      ownStep,
      days: card ? daysInColumn(card.enteredAt, today) : 0,
      stale:
        card && !dueRevisit && isMilestoneBand(recruitingBand(card.column, data.steps))
          ? isStale(card.enteredAt, lastContact.get(personId), today)
          : false,
      history: moves.map((m) => ({
        id: m.id,
        to: m.to,
        toLabel: labelOf(m.to, m.milestone),
        milestone: m.milestone,
        at: m.movedAt,
        by: name(m.movedBy),
      })),
      columns,
      ownerId: contact ? contactOwnerId(person) : (person.sponsorId ?? null),
      registered: reg
        ? {
            ...reg,
            days: daysInColumn(reg.enteredAt, today),
            stale: !reg.finishing && isStale(reg.enteredAt, lastContact.get(personId), today),
          }
        : null,
      registeredDropped: !!after?.enabled && !reg && !!stored?.droppedAt,
      canMove: registered
        ? personId !== viewer.personId
        : canEditRecruitingFor(viewer, person, privacy, people),
      revisitAt: card?.revisitAt ?? null,
      revisitNote: card?.revisitNote ?? null,
      dueRevisit,
    };
  }, [viewer, personId, ids, privacy, people, data, columns, lastContact, today, name, timeZone]);
}

// ---------------------------------------------------------------------------
// Steps editor
// ---------------------------------------------------------------------------

export interface StepsEditorBand {
  band: RecruitingStepBand;
  steps: (ChainStep & { ownerName: string; hiddenByName: string | null; cards: number })[];
}

/**
 * The viewer's steps per band: inherited (hide/show) and their own (edit). `bands` defaults to the three
 * before Registered (the editor as it is); pass `RECRUITING_STEP_BANDS` to include the steps after it.
 */
export function useStepsEditor(
  bands: readonly RecruitingStepBand[] = STEP_BANDS,
): StepsEditorBand[] {
  const viewer = useViewer();
  const people = usePeopleStore((s) => s.people);
  const uplines = useUplines();
  const steps = usePipelineStore((s) => s.steps);
  const hides = usePipelineStore((s) => s.hides);
  const cards = usePipelineStore((s) => s.cards);
  const name = useNamer();
  return useMemo(() => {
    if (!viewer) return [];
    const chain = chainOf(people, viewer.personId, uplines);
    const counts = new Map<string, number>();
    for (const c of cards) if (!c.droppedAt) counts.set(c.column, (counts.get(c.column) ?? 0) + 1);
    return bands.map((band) => ({
      band,
      steps: chainSteps(chain, steps, hides, band).map((s) => ({
        ...s,
        ownerName: s.own ? "You" : firstName(name(s.step.ownerId)),
        hiddenByName: s.hiddenBy ? name(s.hiddenBy) : null,
        cards: counts.get(s.step.id) ?? 0,
      })),
    }));
  }, [viewer, people, steps, hides, cards, name, uplines, bands]);
}

// ---------------------------------------------------------------------------
// Sharing per-person numbers
// ---------------------------------------------------------------------------

export interface NamedPerson {
  id: string;
  name: string;
  stage: BizClass | undefined;
}

export interface StatSharing {
  /** People you shared your numbers with. */
  sharesOut: (StatShare & { person: NamedPerson })[];
  /** People who shared theirs with you. */
  sharesIn: (StatShare & { person: NamedPerson })[];
  /** Requests waiting for your answer. */
  incoming: (StatRequest & { person: NamedPerson })[];
  /** Your requests still waiting. */
  outgoing: (StatRequest & { person: NamedPerson })[];
  /** Uplines: they see your numbers without asking. */
  automatic: NamedPerson[];
  /** Who you could share with (not you, not your uplines, not already). */
  shareCandidates: NamedPerson[];
  /** Whose numbers you could ask for (crosslines and uplines you can't see yet). */
  requestCandidates: NamedPerson[];
}

export function useStatSharing(): StatSharing | null {
  const viewer = useViewer();
  const people = usePeopleStore((s) => s.people);
  const uplines = useUplines();
  const shares = usePipelineStore((s) => s.shares);
  const requests = usePipelineStore((s) => s.requests);
  const members = useWorkspaceMembers();
  const chatPeople = useChatPeople();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate") return null;
    const me = viewer.personId;
    const named = (id: string): NamedPerson => {
      const p = chatPeople.get(id);
      return { id, name: p?.name ?? "Someone", stage: p?.stage };
    };
    const auto = new Set(automaticViewers(people, me, uplines));
    const sharesOut = shares.filter((s) => s.ownerId === me);
    const sharesIn = shares.filter((s) => s.viewerId === me);
    const pendingOut = requests.filter((r) => r.requesterId === me && r.status === "pending");
    const team = downlineIds(people, me);
    const pool = members.filter((m) => m.id !== me);
    return {
      sharesOut: sharesOut.map((s) => ({ ...s, person: named(s.viewerId) })),
      sharesIn: sharesIn.map((s) => ({ ...s, person: named(s.ownerId) })),
      incoming: requests
        .filter((r) => r.ownerId === me && r.status === "pending")
        .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
        .map((r) => ({ ...r, person: named(r.requesterId) })),
      outgoing: pendingOut.map((r) => ({ ...r, person: named(r.ownerId) })),
      automatic: [...auto].map(named),
      shareCandidates: pool
        .filter((m) => !auto.has(m.id) && !sharesOut.some((s) => s.viewerId === m.id))
        .map((m) => ({ id: m.id, name: m.name, stage: m.stage })),
      requestCandidates: pool
        .filter(
          (m) =>
            !team.has(m.id) &&
            !sharesIn.some((s) => s.ownerId === m.id) &&
            !pendingOut.some((r) => r.ownerId === m.id),
        )
        .map((m) => ({ id: m.id, name: m.name, stage: m.stage })),
    };
  }, [viewer, people, shares, requests, members, chatPeople, uplines]);
}

/** Requests to and from the viewer (for the inbox rows). */
export function useStatRequests(): StatRequest[] {
  const viewer = useViewer();
  const requests = usePipelineStore((s) => s.requests);
  return useMemo(
    () =>
      viewer
        ? requests.filter((r) => r.ownerId === viewer.personId || r.requesterId === viewer.personId)
        : [],
    [viewer, requests],
  );
}

/** Requests waiting for the viewer's answer. */
export function usePendingStatRequests(): StatRequest[] {
  const viewer = useViewer();
  const requests = usePipelineStore((s) => s.requests);
  return useMemo(
    () =>
      viewer ? requests.filter((r) => r.ownerId === viewer.personId && r.status === "pending") : [],
    [viewer, requests],
  );
}

/** Stat requests waiting for the viewer's answer (for an inbox badge). */
export function usePendingStatRequestCount(): number {
  const viewer = useViewer();
  const requests = usePipelineStore((s) => s.requests);
  return useMemo(
    () =>
      viewer
        ? requests.filter((r) => r.ownerId === viewer.personId && r.status === "pending").length
        : 0,
    [viewer, requests],
  );
}

/** Can the viewer see this person's per-person numbers? */
export function useCanSeeStats(personId: string | undefined): boolean {
  const viewer = useViewer();
  const people = usePeopleStore((s) => s.people);
  const shares = usePipelineStore((s) => s.shares);
  return useMemo(
    () => !!personId && canSeeStatsOf(people, viewer, personId, shares),
    [people, viewer, personId, shares],
  );
}

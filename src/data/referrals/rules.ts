/**
 * Referrals (pure, unit-tested in rules.test.ts): who referred whom.
 *
 * A referral source is someone who isn't a fit or isn't interested but passes
 * on names of people who are (the "Referral source" column on both boards).
 * Every human is one unified `public.people` row, so referrals are a single
 * self-referential link `CrmPerson.referredBy -> people.id`.
 *
 * `RefKind` keeps `"person" | "entry"` for compatibility with existing UI
 * components; both kinds address the same unified `people.id`.
 */
import { differenceInCalendarDays } from "date-fns";
import { parseDate } from "@/lib/dates";
import { isContact, type BizClass } from "@/stores/peopleStore";
import { REFERRAL_SOURCE, type BoardKind } from "../pipeline/types";

export type RefKind = "person" | "entry";
/** Reference to a person/contact (both kinds address the same unified `people.id`). */
export interface Ref {
  kind: RefKind;
  id: string;
}

/** What the rules need of a person. */
export interface RefPerson {
  id: string;
  name: string;
  bizClass: BizClass;
  referredBy?: string | null;
}

/** One person/contact as the viewer sees them. */
export interface ReferralContact {
  ref: Ref;
  name: string;
  personId: string | null;
  bizClass: BizClass | null;
  /** Compatibility id for contacts (`p.id` for Contacts, `null` for Team). */
  entryId: string | null;
}

/** The link field a referred person carries. */
export interface ReferralLinks {
  referredBy: string | null;
}

/** Days in Referral source with nobody referred before Home says "Ask … for names". */
export const REFERRAL_ASK_DAYS = 7;

export const NO_LINKS: ReferralLinks = { referredBy: null };

export const sameRef = (a: Ref | null, b: Ref | null): boolean => !!a && !!b && a.id === b.id;

/** The referrer a row's link names, or null. */
export function referrerRef(x: { referredBy?: string | null }): Ref | null {
  return x.referredBy ? { kind: "person", id: x.referredBy } : null;
}

/** The link field that names `ref` (null: nobody). */
export function linksFor(ref: Ref | null): ReferralLinks {
  return ref ? { referredBy: ref.id } : { ...NO_LINKS };
}

export interface ReferralIndex {
  /** The contact a ref belongs to (null when the viewer does not see them). */
  contact(ref: Ref): ReferralContact | null;
  /** Do two refs point to the same person? */
  same(a: Ref, b: Ref): boolean;
  /** The single unified row ref when visible, else []. */
  rows(ref: Ref): Ref[];
  /** Who referred this person (null: nobody, or nobody the viewer can see). */
  referrerOf(ref: Ref): ReferralContact | null;
  /** The people this one referred, sorted by name. */
  referralsOf(ref: Ref): ReferralContact[];
  count(ref: Ref): number;
}

/**
 * Index the visible people. A referrer outside the visible set is never shown.
 */
export function referralIndex(people: readonly RefPerson[]): ReferralIndex {
  const byId = new Map<string, RefPerson>();
  const contactCache = new Map<string, ReferralContact>();
  const referrerById = new Map<string, string>();
  const referred = new Map<string, Set<string>>();

  for (const p of people) {
    byId.set(p.id, p);
    contactCache.set(p.id, {
      ref: { kind: "person", id: p.id },
      name: p.name,
      personId: p.id,
      bizClass: p.bizClass,
      entryId: isContact(p) ? p.id : null,
    });
  }
  for (const p of people) {
    if (!p.referredBy || p.referredBy === p.id) continue;
    referrerById.set(p.id, p.referredBy);
    const set = referred.get(p.referredBy) ?? new Set<string>();
    set.add(p.id);
    referred.set(p.referredBy, set);
  }

  const referredBy = (id: string): string[] => {
    if (!byId.has(id)) return [];
    return [...(referred.get(id) ?? [])].filter((x) => byId.has(x));
  };

  return {
    contact: (ref) => contactCache.get(ref.id) ?? null,
    same: (a, b) => a.id === b.id,
    rows: (ref) => (byId.has(ref.id) ? [{ kind: "person", id: ref.id }] : []),
    referrerOf: (ref) => {
      const rid = referrerById.get(ref.id);
      return rid ? (contactCache.get(rid) ?? null) : null;
    },
    referralsOf: (ref) =>
      referredBy(ref.id)
        .map((id) => contactCache.get(id)!)
        .sort((a, b) => a.name.localeCompare(b.name)),
    count: (ref) => referredBy(ref.id).length,
  };
}

/**
 * Why `referrer` can't be recorded for `target` (null: it can). Nobody refers
 * themselves or someone who referred them, and the referrer must be visible.
 */
export function referralError(index: ReferralIndex, target: Ref, referrer: Ref): string | null {
  if (!index.contact(referrer)) return "Pick someone you can see.";
  if (index.same(target, referrer)) return "Someone can't refer themselves.";
  const back = index.referrerOf(referrer);
  if (back && index.same(back.ref, target))
    return `${index.contact(referrer)!.name} was referred by them, not the other way round.`;
  return null;
}

/**
 * The link change that makes `referrer` (or nobody) the person's referrer.
 * Rows already right are left out.
 */
export function referralWrites(
  rows: { ref: Ref; links: ReferralLinks }[],
  referrer: Ref | null,
): { ref: Ref; links: ReferralLinks }[] {
  const out: { ref: Ref; links: ReferralLinks }[] = [];
  rows.forEach((r, i) => {
    const want = i === 0 ? linksFor(referrer) : { ...NO_LINKS };
    if (r.links.referredBy !== want.referredBy) out.push({ ref: r.ref, links: want });
  });
  return out;
}

/** "Referred 1 person" / "Referred 3 people" / "No names yet". */
export function referredLine(n: number): string {
  if (n === 0) return "No names yet";
  return `Referred ${n} ${n === 1 ? "person" : "people"}`;
}

// ---------------------------------------------------------------------------
// Reminders: "Ask Sarah for names"
// ---------------------------------------------------------------------------

/** A card in Referral source, on either board. */
export interface ReferralSourceCard {
  board: BoardKind;
  /** A prospect's person id, or a list entry id. */
  cardId: string;
  ref: Ref;
  name: string;
  /** Whose card (the prospect's sponsor, the list's owner). */
  ownerId: string;
  column: string;
  enteredAt: string;
  dropped?: boolean;
  /** People behind the card (the prospect; a name's customer and prospect), for "Do not contact". */
  personIds: string[];
}

export interface ReferralReminder {
  board: BoardKind;
  cardId: string;
  ref: Ref;
  name: string;
  /** Days in Referral source. */
  days: number;
}

/**
 * One reminder per referral source on the viewer's own cards that has
 * referred nobody after REFERRAL_ASK_DAYS days in the column (people in "Do
 * not contact" left out), longest waiting first.
 */
export function referralReminders(
  cards: ReferralSourceCard[],
  viewerId: string,
  today: string,
  count: (ref: Ref) => number,
  skip?: ReadonlySet<string>,
): ReferralReminder[] {
  const out: ReferralReminder[] = [];
  for (const c of cards) {
    if (c.column !== REFERRAL_SOURCE || c.dropped || c.ownerId !== viewerId) continue;
    if (c.personIds.some((id) => skip?.has(id))) continue;
    const days = differenceInCalendarDays(parseDate(today), parseDate(c.enteredAt));
    if (days < REFERRAL_ASK_DAYS || count(c.ref) > 0) continue;
    out.push({ board: c.board, cardId: c.cardId, ref: c.ref, name: c.name, days });
  }
  return out.sort((a, b) => b.days - a.days || a.name.localeCompare(b.name));
}

// ---------------------------------------------------------------------------
// Conversions: a referral source isn't a lost contact
// ---------------------------------------------------------------------------

/** What these rules need of a move (recruiting and customer moves both fit). */
export interface ReferralMoveLike {
  /** A prospect's person id, or a list entry id. */
  personId: string;
  ownerId: string;
  to: string;
  movedAt: string;
}

/** Local "YYYY-MM-DD" of a move (the same day reachesOf uses). */
type DayOf = (iso: string) => string;

/**
 * Cards moved into Referral source between two days (inclusive) by these
 * owners' cards, each counted once ("3 became referral sources").
 */
export function newReferralSources(
  moves: readonly ReferralMoveLike[],
  owners: ReadonlySet<string> | null,
  from: string,
  to: string,
  dayOf: DayOf,
): number {
  const seen = new Set<string>();
  for (const m of moves) {
    if (m.to !== REFERRAL_SOURCE || (owners && !owners.has(m.ownerId))) continue;
    const day = dayOf(m.movedAt);
    if (day >= from && day <= to) seen.add(m.personId);
  }
  return seen.size;
}

/**
 * Of the people who reached each milestone in the period but never the next
 * one, how many went to Referral source instead (one number per step between
 * milestones, in order). The funnel says so next to "never met", so passing
 * on names doesn't read as a plain loss.
 */
export function referralSourcesByStep<B extends string>(
  moves: readonly ReferralMoveLike[],
  reaches: readonly { personId: string; ownerId: string; milestone: B; day: string }[],
  owners: ReadonlySet<string> | null,
  from: string,
  to: string,
  milestones: readonly B[],
): number[] {
  const sources = new Set(moves.filter((m) => m.to === REFERRAL_SOURCE).map((m) => m.personId));
  const reached = new Map<string, Set<B>>();
  for (const r of reaches) {
    const s = reached.get(r.personId) ?? new Set<B>();
    s.add(r.milestone);
    reached.set(r.personId, s);
  }
  return milestones.slice(0, -1).map((m, i) => {
    const next = milestones[i + 1];
    const people = new Set<string>();
    for (const r of reaches) {
      if (r.milestone !== m || r.day < from || r.day > to) continue;
      if (owners && !owners.has(r.ownerId)) continue;
      if (!sources.has(r.personId) || reached.get(r.personId)?.has(next)) continue;
      people.add(r.personId);
    }
    return people.size;
  });
}

/**
 * Customer pipeline: pure rules (no React, no stores), unit-tested in
 * rules.test.ts. The board itself (columns, inheritance, reaches, step edits,
 * revisit rules) uses the recruiting pipeline's rules with CUSTOMER_BOARD; what
 * is particular to customers lives here.
 */
import { differenceInCalendarDays } from "date-fns";
import { parseDate } from "@/lib/dates";
import { isArchived, isContact, isTeamMember, type CrmPerson } from "@/stores/peopleStore";
import { contactOwnerId, visibleTeamIds, type UplinePrivacyMap, type Viewer } from "../access";
import { canSeeContactFor } from "../uplinePrivacy/rules";
import { dayOf, localNoon, reachesOf, type MoveLike, type Reach } from "../pipeline/rules";
import { STALE_DAYS } from "../pipeline/types";
import {
  CUSTOMER_BOARD,
  CUSTOMER_MILESTONES,
  DO_NOT_CONTACT,
  MAX_ENTRY_NAME,
  MAX_ENTRY_NOTES,
  MAX_HOW_KNOWN,
  NOT_CONTACTED,
  REFERRAL_SOURCE,
  type CustomerBand,
  type CustomerCard,
  type CustomerMilestone,
  type CustomerMove,
  type ListEntry,
} from "./types";

// ---------------------------------------------------------------------------
// Bands
// ---------------------------------------------------------------------------

/** Position of a band on the board (start 0 … out 5). */
export const customerBandIndex = (b: CustomerBand): number =>
  CUSTOMER_BOARD.bands.findIndex((x) => x.id === b);

export const isCustomerMilestone = (id: string): id is CustomerMilestone =>
  (CUSTOMER_MILESTONES as readonly string[]).includes(id);

/** Bands at or past First sale. */
export const isSaleBand = (b: CustomerBand): boolean => b === "first_sale" || b === "on_ditto";

/**
 * Bands where a card can go quiet: someone being worked toward a first sale
 * (not-contacted, customers and outcomes never do; customers have their own
 * contact reminders).
 */
export const isWorkingBand = (b: CustomerBand): boolean => b === "contact" || b === "first_meeting";

// ---------------------------------------------------------------------------
// Who sees which contacts & customer board
// ---------------------------------------------------------------------------

/** Who can own contacts / a customer board: Tier-1 team members (`apprentice` / `ibo`). */
export const canOwnList = (p: Pick<CrmPerson, "bizClass"> | undefined): boolean =>
  !!p && isTeamMember(p);

/**
 * Active non-archived Contacts visible on the customer track (respecting
 * `upline_privacy.contacts_access` across every ancestor hop).
 */
export function visibleCustomerContacts(
  people: CrmPerson[],
  viewer: Viewer,
  privacy?: UplinePrivacyMap,
  opts?: { includeArchived?: boolean },
): CrmPerson[] {
  if (!viewer || viewer.role === "candidate") return [];
  const team = visibleTeamIds(people, viewer);
  const byId = new Map(people.map((p) => [p.id, p]));
  const teamOwnerOf = (p: CrmPerson): string | null => {
    const seen = new Set<string>([p.id]);
    let cur = contactOwnerId(p);
    while (cur && !seen.has(cur)) {
      seen.add(cur);
      const anc = byId.get(cur);
      if (!anc) return cur;
      if (isTeamMember(anc)) return anc.id;
      cur = contactOwnerId(anc);
    }
    return cur;
  };
  return people.filter((p) => {
    if (!isContact(p)) return false;
    if (!opts?.includeArchived && isArchived(p)) return false;
    const owner = teamOwnerOf(p);
    if (!owner) return false;
    if (owner !== viewer.personId && !team.has(owner)) return false;
    return canSeeContactFor(viewer, p, privacy, people);
  });
}

/** May the viewer add to or edit `ownerId`'s contacts / customer board? */
export function canEditListOf(
  people: CrmPerson[],
  viewer: Viewer,
  ownerId: string,
  privacy?: UplinePrivacyMap,
): boolean {
  if (!viewer || viewer.role === "candidate") return false;
  const owner = people.find((p) => p.id === ownerId);
  if (!canOwnList(owner)) return false;
  if (ownerId === viewer.personId) return true;
  if (!visibleTeamIds(people, viewer).has(ownerId)) return false;
  return (privacy?.get(ownerId)?.contactsAccess ?? "edit") === "edit";
}

/** Compatibility adapter deriving a `ListEntry` projection from a unified `CrmPerson` contact. */
export function personToListEntry(
  p: CrmPerson,
  ctx?: { onRecruiting?: boolean; onSaleBand?: boolean },
): ListEntry {
  const ownerId = contactOwnerId(p) ?? "";
  const at = p.joinedDate
    ? localNoon(p.joinedDate)
    : (p.lastUpdatedAt ?? new Date(0).toISOString());
  return {
    id: p.id,
    ownerId,
    name: p.name,
    howKnown: p.howKnown ?? null,
    phone: p.phone ?? null,
    email: p.email ?? null,
    notes: p.notes ?? null,
    rating: p.rating ?? null,
    customerId: p.bizClass === "customer" || ctx?.onSaleBand ? p.id : null,
    prospectId: p.bizClass === "prospect" || ctx?.onRecruiting ? p.id : null,
    referredBy: p.referredBy ?? null,
    addedBy: p.addedBy ?? ownerId,
    createdAt: at,
    updatedAt: p.lastUpdatedAt ?? at,
  };
}

// ---------------------------------------------------------------------------
// Entries / Contact validation
// ---------------------------------------------------------------------------

export interface EntryInput {
  name: string;
  howKnown?: string | null;
  phone?: string | null;
  email?: string | null;
  notes?: string | null;
}

/** Why a contact / entry can't be saved, or null when it's fine. */
export function entryError(input: EntryInput): string | null {
  const name = input.name.trim();
  if (!name) return "Add a name.";
  if (name.length > MAX_ENTRY_NAME) return `Keep the name to ${MAX_ENTRY_NAME} characters.`;
  if ((input.howKnown?.trim().length ?? 0) > MAX_HOW_KNOWN)
    return `Keep "how you know them" to ${MAX_HOW_KNOWN} characters.`;
  if ((input.notes?.length ?? 0) > MAX_ENTRY_NOTES)
    return `Keep notes to ${MAX_ENTRY_NOTES} characters.`;
  const email = input.email?.trim();
  if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return "That email doesn't look right.";
  return null;
}

/** Trim a text field to null when empty. */
export const clean = (v: string | null | undefined): string | null => {
  const t = v?.trim();
  return t ? t : null;
};

// ---------------------------------------------------------------------------
// Cards
// ---------------------------------------------------------------------------

/** A contact without a customer card sits in "Not contacted yet" from the day they were added. */
export function implicitCustomerCard(
  person:
    Pick<CrmPerson, "id" | "joinedDate" | "lastUpdatedAt"> | Pick<ListEntry, "id" | "createdAt">,
): CustomerCard {
  const at =
    "createdAt" in person
      ? person.createdAt
      : person.joinedDate
        ? localNoon(person.joinedDate)
        : (person.lastUpdatedAt ?? new Date(0).toISOString());
  return {
    entryId: person.id,
    column: NOT_CONTACTED,
    enteredAt: at,
    revisitAt: null,
    revisitNote: null,
    updatedAt: at,
  };
}

/** Every active non-archived contact with their customer card (stored, or implicit "Not contacted yet"). */
export function contactCustomerCards(
  contacts: CrmPerson[],
  cards: CustomerCard[],
): { person: CrmPerson; card: CustomerCard; stored: boolean }[] {
  const byId = new Map(cards.map((c) => [c.entryId, c]));
  const out: { person: CrmPerson; card: CustomerCard; stored: boolean }[] = [];
  for (const person of contacts) {
    if (!isContact(person) || isArchived(person)) continue;
    const card = byId.get(person.id);
    out.push(
      card
        ? { person, card, stored: true }
        : { person, card: implicitCustomerCard(person), stored: false },
    );
  }
  return out;
}

/** The band of a card's column (a deleted or unknown step counts as Contact). */
export function cardBand(column: string, steps: { id: string; band: string }[]): CustomerBand {
  if (isCustomerMilestone(column)) return column;
  const fixed = CUSTOMER_BOARD.fixed.find((f) => f.id === column);
  if (fixed) return fixed.band;
  return (steps.find((s) => s.id === column)?.band as CustomerBand | undefined) ?? "contact";
}

/** No movement for STALE_DAYS days, only while someone is being worked (not start, customers, or outcomes). */
export function isCustomerStale(
  enteredAt: string,
  band: CustomerBand,
  today: string,
  days = STALE_DAYS,
): boolean {
  if (!isWorkingBand(band)) return false;
  return differenceInCalendarDays(parseDate(today), parseDate(dayOf(enteredAt))) >= days;
}

// ---------------------------------------------------------------------------
// Moves
// ---------------------------------------------------------------------------

/**
 * What a move into `band` does to the unified Contact row (matching Postgres
 * `move_customer_card`): NEVER duplicates the `people` row and never mutates
 * `biz_class`; reaching On Ditto marks `dittoSince` if not already set.
 */
export function moveEffects(
  person: Pick<CrmPerson, "dittoSince"> | undefined,
  band: CustomerBand,
): { setDitto: boolean } {
  return { setDitto: band === "on_ditto" && !person?.dittoSince };
}

/** The shape reachesOf counts (a customer move's entryId is a unified person id). */
export const asMoveLike = (m: CustomerMove): MoveLike => ({
  personId: m.entryId,
  ownerId: m.ownerId,
  milestone: m.band,
  movedAt: m.movedAt,
});

/** First time each contact reached each customer milestone (outcomes and start columns reach nothing). */
export const customerReaches = (moves: CustomerMove[]): Reach<CustomerMilestone>[] =>
  reachesOf(moves.map(asMoveLike), CUSTOMER_MILESTONES);

/** ISO timestamp for local noon of a day (seed and tests). */
export const noonOf = localNoon;

// ---------------------------------------------------------------------------
// Do not contact & Referral sources
// ---------------------------------------------------------------------------

/** People hidden from every reminder: contacts whose customer card is in "Do not contact". */
export function doNotContactIds(cards: readonly CustomerCard[]): Set<string> {
  return new Set(cards.filter((c) => c.column === DO_NOT_CONTACT).map((c) => c.entryId));
}

/** Contacts whose customer card is in "Referral source". */
export function referralSourcePersonIds(cards: readonly CustomerCard[]): Set<string> {
  return new Set(cards.filter((c) => c.column === REFERRAL_SOURCE).map((c) => c.entryId));
}

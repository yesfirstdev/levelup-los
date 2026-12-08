/**
 * Customer pipeline writes (re-exported from "@/data").
 * Plain functions that apply at once to the store; the ones a person may want
 * to take back return an `undo` for the toast.
 *
 * Every contact lives in `public.people` (one unified row per human).
 * With real accounts moves go through `move_customer_card()` (which NEVER
 * duplicates `people` and sets `ditto_since` on `on_ditto`); undo deletes the
 * move and `customer_moves_after_delete` restores the card and `ditto_since`.
 */
import {
  isArchived,
  isContact,
  isTeamMember,
  usePeopleStore,
  type CrmPerson,
  type ListTier,
} from "@/stores/peopleStore";
import { IS_SUPABASE } from "@/lib/config";
import { localDate } from "@/lib/dates";
import { normalizePhone } from "@/lib/phone";
import { contactOwnerId } from "../access";
import { serverSide } from "../remote";
import { useRemoteStore } from "../remote/extras";
import { addPerson, archiveContact, removePerson, updatePerson } from "../people";
import { getViewer } from "../session";
import { canEditContactFor, canEditRecruitingFor, getUplinePrivacyMap } from "../uplinePrivacy";
import { getBoardDef } from "../stageNames/hooks";
import {
  chainOf,
  columnsFor,
  isRevisitOutcomeColumn,
  resolveRevisit,
  revisitError,
  validateMove,
} from "../pipeline/rules";
import { movePipelineCard } from "../pipeline/mutations";
import { rememberMoveRevisit } from "../pipeline/revisitStash";
import { pipeline, updatePipeline } from "../pipeline/store";
import type { Ref } from "../referrals/rules";
import type { MoveRevisitOptions, PipelineColumn } from "../pipeline/types";
import { customerPipeline, updateCustomerPipeline } from "./store";
import {
  canEditListOf,
  cardBand,
  clean,
  entryError,
  implicitCustomerCard,
  isSaleBand,
  moveEffects,
  personToListEntry,
  visibleCustomerContacts,
  type EntryInput,
} from "./rules";
import {
  NOT_CONTACTED,
  type CustomerBand,
  type CustomerCard,
  type CustomerMove,
  type ListEntry,
  type ListRating,
} from "./types";

const now = () => new Date().toISOString();

/** Real accounts: your uplines (root first), which the people list doesn't hold. */
const uplines = () => useRemoteStore.getState().chain.map((c) => c.personId);

/** The current user, when they may use the customer board (not candidates). */
function actor(): string | null {
  const v = getViewer();
  return v && v.role !== "candidate" ? v.personId : null;
}

/** Active non-archived contact visible on the customer track (honoring upline privacy). */
function visibleContact(id: string): CrmPerson | undefined {
  const people = usePeopleStore.getState().people;
  return visibleCustomerContacts(people, getViewer(), getUplinePrivacyMap()).find(
    (p) => p.id === id,
  );
}

/** Nearest Tier-1 team member owning `person` (cycle-safe), else `fallback`. */
function teamOwnerOf(person: CrmPerson, people: CrmPerson[], fallback: string): string {
  const byId = new Map(people.map((p) => [p.id, p]));
  const seen = new Set<string>([person.id]);
  let cur = contactOwnerId(person);
  while (cur && !seen.has(cur)) {
    seen.add(cur);
    const anc = byId.get(cur);
    if (!anc || isTeamMember(anc)) return cur;
    cur = contactOwnerId(anc);
  }
  return fallback;
}

/** Columns a card may move to: its owner's board and the viewer's board. */
function columnsForMove(ownerId: string, me: string): PipelineColumn<CustomerBand>[] {
  const { steps, hides } = customerPipeline();
  const people = usePeopleStore.getState().people;
  const def = getBoardDef("customer");
  const mine = columnsFor(chainOf(people, me, uplines()), steps, hides, def);
  if (ownerId === me) return mine;
  const theirs = columnsFor(chainOf(people, ownerId, uplines()), steps, hides, def);
  const ids = new Set(mine.map((c) => c.id));
  return [...mine, ...theirs.filter((c) => !ids.has(c.id))];
}

function cardOf(person: CrmPerson): { card: CustomerCard; stored: boolean } {
  const stored = customerPipeline().cards.find((c) => c.entryId === person.id);
  return stored
    ? { card: stored, stored: true }
    : { card: implicitCustomerCard(person), stored: false };
}

function putCard(card: CustomerCard): void {
  updateCustomerPipeline((s) => ({
    cards: s.cards.some((c) => c.entryId === card.entryId)
      ? s.cards.map((c) => (c.entryId === card.entryId ? card : c))
      : [...s.cards, card],
  }));
}

function restoreCard(entryId: string, prev: CustomerCard | null): void {
  updateCustomerPipeline((s) => ({
    cards: prev
      ? s.cards.some((c) => c.entryId === entryId)
        ? s.cards.map((c) => (c.entryId === entryId ? prev : c))
        : [...s.cards, prev]
      : s.cards.filter((c) => c.entryId !== entryId),
  }));
}

/** Mark a contact on Ditto from `day` (undefined: not on Ditto). No activity entry. */
function setDitto(personId: string, day: string | undefined): void {
  usePeopleStore.setState((s) => ({
    people: s.people.map((p) =>
      p.id === personId ? { ...p, dittoSince: day, lastUpdatedAt: now() } : p,
    ),
  }));
}

// ---------------------------------------------------------------------------
// Unified Contact list mutations (compatibility API backed by people)
// ---------------------------------------------------------------------------

export interface ListEntryInput extends EntryInput {
  /** Whose contact (default: yours). An upline may add to a downline's contacts if permitted. */
  ownerId?: string;
  listTier?: ListTier;
  rating?: ListRating | null;
  /** Who referred them (a Ref or person id; src/data/referrals). */
  referredBy?: Ref | string | null;
}

export type EntryResult =
  | { ok: true; entry: ListEntry; person: CrmPerson; undo: () => void }
  | { ok: false; error: string };

/** Add a unified Contact (`bizClass: "contact"`, starting in "Not contacted yet"). */
export function addListEntry(input: ListEntryInput): EntryResult {
  const me = actor();
  const viewer = getViewer();
  if (!me || !viewer) return { ok: false, error: "Your list starts when you register." };
  const ownerId = input.ownerId ?? me;
  if (!canEditListOf(usePeopleStore.getState().people, viewer, ownerId, getUplinePrivacyMap())) {
    return { ok: false, error: "You can add to your own list and your team's." };
  }
  const error = entryError(input);
  if (error) return { ok: false, error };
  const referredById =
    typeof input.referredBy === "string" ? input.referredBy : (input.referredBy?.id ?? null);
  const person = addPerson({
    name: input.name.trim(),
    bizClass: "contact",
    ownerId,
    sponsorId: ownerId,
    listTier: input.listTier ?? "B",
    howKnown: clean(input.howKnown) ?? undefined,
    phone: clean(normalizePhone(input.phone)) ?? undefined,
    email: clean(input.email) ?? undefined,
    notes: clean(input.notes) ?? undefined,
    rating: input.rating ?? undefined,
    referredBy: referredById,
    addedBy: me,
    joinedDate: localDate(),
  });
  const entry = personToListEntry(person);
  return { ok: true, entry, person, undo: () => removePerson(person.id) };
}

/** Edit a Contact's details (name, howKnown, phone, email, notes, rating, listTier). */
export function updateListEntry(
  id: string,
  patch: Partial<
    Pick<ListEntry, "name" | "howKnown" | "phone" | "email" | "notes" | "rating"> & {
      listTier?: ListTier;
    }
  >,
): { ok: true } | { ok: false; error: string } {
  const viewer = getViewer();
  const person = actor() ? visibleContact(id) : undefined;
  if (!viewer || !person) return { ok: false, error: "That name isn't on a list you can see." };
  const people = usePeopleStore.getState().people;
  if (!canEditContactFor(viewer, person, getUplinePrivacyMap(), people)) {
    return { ok: false, error: "This contact is view-only." };
  }
  const curEntry = personToListEntry(person);
  const next = { ...curEntry, ...patch };
  const error = entryError(next);
  if (error) return { ok: false, error };
  updatePerson(id, {
    ...(patch.name !== undefined ? { name: patch.name.trim() } : {}),
    ...(patch.howKnown !== undefined ? { howKnown: clean(patch.howKnown) ?? undefined } : {}),
    ...(patch.phone !== undefined
      ? { phone: clean(normalizePhone(patch.phone)) ?? undefined }
      : {}),
    ...(patch.email !== undefined ? { email: clean(patch.email) ?? undefined } : {}),
    ...(patch.notes !== undefined ? { notes: clean(patch.notes) ?? undefined } : {}),
    ...(patch.rating !== undefined ? { rating: patch.rating ?? undefined } : {}),
    ...(patch.listTier !== undefined ? { listTier: patch.listTier } : {}),
  });
  if (patch.rating !== undefined && pipeline().cards.some((c) => c.personId === id)) {
    updatePipeline((s) => ({
      cards: s.cards.map((c) =>
        c.personId === id ? { ...c, rating: patch.rating ?? null, updatedAt: now() } : c,
      ),
    }));
  }
  return { ok: true };
}

/**
 * Remove a contact from the active list / board via reversible Archive
 * (`archivedAt`/`archivedBy`), preserving historical sales & PV.
 */
export function removeListEntry(id: string): void {
  const viewer = getViewer();
  const person = actor() ? visibleContact(id) : undefined;
  if (!viewer || !person) return;
  if (!canEditContactFor(viewer, person, getUplinePrivacyMap(), usePeopleStore.getState().people)) {
    return;
  }
  archiveContact(id);
}

// ---------------------------------------------------------------------------
// The board
// ---------------------------------------------------------------------------

export type CustomerMoveFailure = "no-access" | "not-found" | "unknown-column" | "same-column";

export type CustomerMoveResult =
  | {
      ok: true;
      move: CustomerMove;
      band: CustomerBand;
      /** The unified contact id when on a sale band or class `customer` (never duplicated). */
      customerId: string | null;
      /** True when this move first brought a non-customer contact into a sale band. */
      becameCustomer: boolean;
      /** True when this move marked them on Ditto. */
      setDitto: boolean;
      undo: () => void;
    }
  | { ok: false; reason: CustomerMoveFailure; error?: string };

/**
 * Move a contact's customer card to a column (milestone, fixed column, or step)
 * and record the move. Matches Postgres `move_customer_card`:
 *  - NEVER duplicates `people` rows (`createdCustomerId: null`)
 *  - Sets `dittoSince` on `on_ditto` when unset (reverted on undo)
 *  - Preserves `{ revisitAt, revisitNote }` on `not_now`, `referral_source`, `not_interested`
 *    (supporting same-column revisit updates) and clears both on `do_not_contact` & active columns.
 */
export function moveCustomerCard(
  entryId: string,
  to: string,
  opts?: MoveRevisitOptions,
): CustomerMoveResult {
  const viewer = getViewer();
  const me = actor();
  if (!me || !viewer) return { ok: false, reason: "no-access" };
  const person = visibleContact(entryId);
  if (!person || !isContact(person) || isArchived(person)) {
    return { ok: false, reason: "not-found" };
  }
  const people = usePeopleStore.getState().people;
  if (!canEditContactFor(viewer, person, getUplinePrivacyMap(), people)) {
    return { ok: false, reason: "no-access" };
  }
  if (isRevisitOutcomeColumn(to)) {
    const rErr = revisitError(opts);
    if (rErr) return { ok: false, reason: "unknown-column", error: rErr };
  }
  const { card, stored } = cardOf(person);
  const ownerId = teamOwnerOf(person, people, me);
  const check = validateMove(
    { ...card, droppedAt: null },
    to,
    columnsForMove(ownerId, me),
    opts,
    true,
  );
  if (!check.ok) {
    return { ok: false, reason: check.reason === "not-on-board" ? "not-found" : check.reason };
  }
  const band = check.to.band;
  const prevBand = cardBand(card.column, customerPipeline().steps);
  const fx = moveEffects(person, band);
  const { revisitAt, revisitNote } = resolveRevisit(to, opts);
  const today = localDate();
  const at = now();
  const move: CustomerMove = {
    id: crypto.randomUUID(),
    entryId,
    ownerId: contactOwnerId(person) ?? me,
    from: stored ? card.column : null,
    to,
    band,
    movedAt: at,
    movedBy: me,
    createdCustomerId: null,
    setDitto: fx.setDitto,
  };
  rememberMoveRevisit(move.id, { revisitAt, revisitNote });
  putCard({
    ...card,
    column: to,
    enteredAt: at,
    revisitAt,
    revisitNote,
    updatedAt: at,
  });
  updateCustomerPipeline((s) => ({ moves: [...s.moves, move] }));

  // Real accounts: move_customer_card() sets ditto_since on `on_ditto`.
  const prevDitto = person.dittoSince;
  if (fx.setDitto) {
    const apply = () => setDitto(entryId, today);
    if (IS_SUPABASE) serverSide(apply);
    else apply();
  }

  const isCustomerNow = isSaleBand(band) || person.bizClass === "customer";
  const becameCustomer =
    isSaleBand(band) && !isSaleBand(prevBand) && person.bizClass !== "customer";

  return {
    ok: true,
    move,
    band,
    customerId: isCustomerNow ? entryId : null,
    becameCustomer,
    setDitto: fx.setDitto,
    undo: () => {
      updateCustomerPipeline((s) => ({ moves: s.moves.filter((m) => m.id !== move.id) }));
      restoreCard(entryId, stored ? card : null);
      // Real accounts: customer_moves_after_delete restores card + clears ditto_since.
      if (fx.setDitto) {
        const revert = () => setDitto(entryId, prevDitto);
        if (IS_SUPABASE) serverSide(revert);
        else revert();
      }
    },
  };
}

/** Start reaching out: move contact to Contact on the customer pipeline. */
export function startListEntry(entryId: string): CustomerMoveResult {
  return moveCustomerCard(entryId, "contact");
}

/**
 * Add a new unified Contact and place them directly in `column` (default "contact").
 */
export function addCustomerContact(input: ListEntryInput & { column?: string }): EntryResult {
  const r = addListEntry(input);
  if (!r.ok) return r;
  const column = input.column ?? "contact";
  if (column === NOT_CONTACTED) return r;
  const moved = moveCustomerCard(r.entry.id, column);
  return {
    ok: true,
    entry: r.entry,
    person: r.person,
    undo: () => {
      if (moved.ok) moved.undo();
      r.undo();
    },
  };
}

/**
 * Put an existing unified Contact onto the recruiting pipeline too (ZERO
 * duplicate `people` rows — opens a `pipeline_cards` row on the same `people.id`).
 */
export function addContactToRecruiting(
  personId: string,
  column = "contact",
): { person: CrmPerson; undo: () => void } | null {
  const viewer = getViewer();
  const person = actor() ? visibleContact(personId) : undefined;
  if (!viewer || !person) return null;
  const people = usePeopleStore.getState().people;
  const privacy = getUplinePrivacyMap();
  if (
    !canEditContactFor(viewer, person, privacy, people) ||
    !canEditRecruitingFor(viewer, person, privacy, people)
  ) {
    return null;
  }
  if (pipeline().cards.some((c) => c.personId === personId && !c.droppedAt)) return null;
  const r = movePipelineCard(personId, column);
  if (!r.ok) return null;
  return { person, undo: r.undo };
}

/** Compatibility alias for `addContactToRecruiting` (never duplicates `people`). */
export function addEntryToRecruiting(
  entryId: string,
): { person: CrmPerson; undo: () => void } | null {
  return addContactToRecruiting(entryId, "contact");
}

/** Non-reactive compatibility lookup: active visible contact projected as `ListEntry`. */
export function getListEntry(id: string): ListEntry | undefined {
  const person = visibleContact(id);
  if (!person) return undefined;
  const card = customerPipeline().cards.find((c) => c.entryId === id);
  const band = card ? cardBand(card.column, customerPipeline().steps) : "start";
  const onRecruiting = pipeline().cards.some((c) => c.personId === id && !c.droppedAt);
  return personToListEntry(person, { onRecruiting, onSaleBand: isSaleBand(band) });
}

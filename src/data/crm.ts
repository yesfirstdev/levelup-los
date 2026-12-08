import { useMemo } from "react";
import {
  useCrmStore,
  learningGoalFor,
  type Contact,
  type ContactSource,
  type Learning,
  type LearningGoal,
  type LearningEdit,
  type LearningKind,
  type LearningUnit,
  type Sale,
  type Settings,
} from "@/stores/crmStore";
import { useSessionStore } from "@/stores/sessionStore";
import { usePeopleStore } from "@/stores/peopleStore";
import { saleSellerId } from "./growth/engine";
import { localDate, parseDate } from "@/lib/dates";
import { useVisibleIds } from "./people";
import { useViewer } from "./session";
import { canViewDetailedSalesFor, useUplinePrivacyMap } from "./uplinePrivacy";

// ---- Contacts (check-ins with team members and customers) ----

/** Contacts the current user may see, newest first; pass a personId to narrow. */
export function useContacts(personId?: string): Contact[] {
  const contacts = useCrmStore((s) => s.contacts);
  const ids = useVisibleIds();
  return useMemo(
    () =>
      contacts
        .filter((c) => ids.has(c.personId) && (!personId || c.personId === personId))
        .sort((a, b) => b.date.localeCompare(a.date)),
    [contacts, ids, personId],
  );
}

/** Map of personId -> last contact date ("YYYY-MM-DD") for every visible person. */
export function useLastContactMap(): Map<string, string> {
  const contacts = useCrmStore((s) => s.contacts);
  const ids = useVisibleIds();
  return useMemo(() => {
    const m = new Map<string, string>();
    for (const c of contacts) {
      if (!ids.has(c.personId)) continue;
      const prev = m.get(c.personId);
      if (!prev || c.date > prev) m.set(c.personId, c.date);
    }
    return m;
  }, [contacts, ids]);
}

/** Last contact date for one person, or undefined (never / not visible). */
export function useLastContact(personId: string | undefined): string | undefined {
  const map = useLastContactMap();
  return personId ? map.get(personId) : undefined;
}

/** "Due for contact" thresholds: team after N days, customers after N days. */
export function useContactSettings(): Settings {
  return useCrmStore((s) => s.settings);
}

// ---- Sales ----

/**
 * Sales to visible customers, newest first; pass a customerId to narrow.
 * Personal orders (a business person buying for themselves) aren't customer
 * sales and are left out; they count toward PV (src/data/growth).
 */
export function useSales(customerId?: string): Sale[] {
  const sales = useCrmStore((s) => s.sales);
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  return useMemo(() => {
    const byId = new Map(people.map((p) => [p.id, p]));
    return sales
      .filter((s) => {
        if (!ids.has(s.customerId)) return false;
        if (s.personId === s.customerId) return false;
        if (customerId && s.customerId !== customerId) return false;
        const seller = saleSellerId(s, byId);
        if (seller && !canViewDetailedSalesFor(viewer, seller, privacy, true)) return false;
        return true;
      })
      .sort((a, b) => b.date.localeCompare(a.date));
  }, [sales, people, ids, viewer, privacy, customerId]);
}

export interface ContactSpendMetrics {
  /** Total dollar revenue / spend across all logged purchases for this contact. */
  ltv: number;
  /** Average monthly spend across inclusive calendar months from first purchase to today. */
  monthlyAvgSpend: number;
  /** Number of logged purchases. */
  saleCount: number;
  /** True when at least one purchase is on record. */
  hasSales: boolean;
}

export const EMPTY_CONTACT_SPEND: ContactSpendMetrics = {
  ltv: 0,
  monthlyAvgSpend: 0,
  saleCount: 0,
  hasSales: false,
};

/**
 * Pure contact spend calculator (LTV & monthly average spend from `sale.amount`).
 * Uses inclusive calendar months from earliest purchase date to `now` (minimum 1).
 */
export function computeContactSpend(
  sales: readonly Pick<Sale, "amount" | "date">[],
  now: Date | string = localDate(),
): ContactSpendMetrics {
  if (!sales.length) return { ...EMPTY_CONTACT_SPEND };
  let total = 0;
  let firstDate: string | null = null;
  for (const s of sales) {
    const amt = Number(s.amount ?? 0);
    if (Number.isFinite(amt) && amt > 0) total += amt;
    if (s.date && /^\d{4}-\d{2}-\d{2}/.test(s.date)) {
      const d = s.date.slice(0, 10);
      if (!firstDate || d < firstDate) firstDate = d;
    }
  }
  const today =
    typeof now === "string"
      ? parseDate(now.slice(0, 10))
      : new Date(now.getFullYear(), now.getMonth(), now.getDate());
  let months = 1;
  if (firstDate) {
    const first = parseDate(firstDate);
    months = Math.max(
      1,
      (today.getFullYear() - first.getFullYear()) * 12 + (today.getMonth() - first.getMonth()) + 1,
    );
  }
  const ltv = Math.round(total * 100) / 100;
  const monthlyAvgSpend = Math.round((ltv / months) * 100) / 100;
  return { ltv, monthlyAvgSpend, saleCount: sales.length, hasSales: true };
}

/** LTV and monthly average spend for a single contact (honors sales privacy & archived history). */
export function useContactMetrics(personId: string | undefined): ContactSpendMetrics {
  const sales = useSales(personId);
  return useMemo(
    () => (personId ? computeContactSpend(sales) : EMPTY_CONTACT_SPEND),
    [personId, sales],
  );
}

/** Map of `contactId -> ContactSpendMetrics` for all visible contacts with purchases. */
export function useContactMetricsMap(): Map<string, ContactSpendMetrics> {
  const sales = useSales();
  return useMemo(() => {
    const byPerson = new Map<string, Sale[]>();
    for (const s of sales) {
      const arr = byPerson.get(s.customerId);
      if (arr) arr.push(s);
      else byPerson.set(s.customerId, [s]);
    }
    const out = new Map<string, ContactSpendMetrics>();
    const today = localDate();
    for (const [id, list] of byPerson) out.set(id, computeContactSpend(list, today));
    return out;
  }, [sales]);
}

// ---- Learning ----

/** A visible person's learning log, newest first (empty if not visible). */
export function useLearning(personId: string | undefined): Learning[] {
  const learning = useCrmStore((s) => s.learning);
  const ids = useVisibleIds();
  return useMemo(
    () =>
      personId && ids.has(personId)
        ? learning
            .filter((l) => l.personId === personId)
            .sort((a, b) => b.date.localeCompare(a.date))
        : [],
    [learning, ids, personId],
  );
}

/** Learning entries for every visible person (team rollups), newest first. */
export function useTeamLearning(): Learning[] {
  const learning = useCrmStore((s) => s.learning);
  const ids = useVisibleIds();
  return useMemo(
    () => learning.filter((l) => ids.has(l.personId)).sort((a, b) => b.date.localeCompare(a.date)),
    [learning, ids],
  );
}

/** A person's weekly goal (defaults to Reading 60 pages · Podcasts 3 · Workshops 1). */
export function useLearningGoal(personId: string | undefined): LearningGoal {
  const goals = useCrmStore((s) => s.goals);
  return learningGoalFor(goals, personId ?? "");
}

// ---- Mutations ----

const me = () => useSessionStore.getState().user?.personId ?? "";

/**
 * Record a check-in / contact. `byId` defaults to the current user, `date` to
 * today, `source` to "manual" ("message" = logged from a chat conversation,
 * "event" = from an event). Returns the saved contact (pass its id to
 * removeContact to undo).
 */
export function logContact(input: {
  personId: string;
  byId?: string;
  date?: string;
  note?: string;
  source?: ContactSource;
}): Contact {
  return useCrmStore.getState().logContact({
    personId: input.personId,
    byId: input.byId ?? me(),
    date: input.date ?? localDate(),
    source: input.source ?? "manual",
    ...(input.note ? { note: input.note } : {}),
  });
}

/**
 * Log learning. `personId` defaults to the current user, `date` to today and
 * `amount` to 1. For reading and podcasts, `amount` is in `unit` (missing =
 * pages for reading, episodes for podcasts).
 */
export function logLearning(input: {
  /** Library completions only: the row's fixed id (otherwise a new one is made). */
  id?: string;
  kind: LearningKind;
  title: string;
  amount?: number;
  unit?: LearningUnit;
  date?: string;
  personId?: string;
}): void {
  useCrmStore.getState().logLearning({
    ...(input.id ? { id: input.id } : {}),
    personId: input.personId ?? me(),
    kind: input.kind,
    title: input.title,
    amount: input.amount ?? 1,
    ...(input.unit ? { unit: input.unit } : {}),
    date: input.date ?? localDate(),
  });
}

/** One learning entry by id (any the store holds), or undefined. */
export function getLearning(id: string): Learning | undefined {
  return useCrmStore.getState().learning.find((l) => l.id === id);
}

/**
 * Change one of the current user's own learning entries in place (same id,
 * person and `createdAt`): kind, title, amount, unit and date are replaced as
 * given (no `unit` clears it). Returns the entry as it was, so the caller can
 * undo by passing those values back, or null (nothing changed) when there is
 * no such entry of yours. Never adds or removes an entry.
 */
export function updateLearning(id: string, next: LearningEdit): Learning | null {
  if (getLearning(id)?.personId !== me()) return null;
  return useCrmStore.getState().updateLearning(id, next) ?? null;
}

/** Delete a learning entry (any; callers that act for a person use `deleteLearning`). */
export function removeLearning(id: string): void {
  useCrmStore.getState().removeLearning(id);
}

/** An entry taken out of the list with its place in it, so `restoreLearning` can put it back exactly. */
export interface RemovedLearning {
  entry: Learning;
  index: number;
}

/**
 * Delete one of the current user's own learning entries. Returns the entry
 * as it was (and where it stood), or null (nothing changed) when there is no
 * such entry of yours. Removes exactly that one entry.
 */
export function deleteLearning(id: string): RemovedLearning | null {
  const list = useCrmStore.getState().learning;
  const index = list.findIndex((l) => l.id === id);
  if (index < 0 || list[index].personId !== me()) return null;
  const entry = list[index];
  useCrmStore.getState().removeLearning(id);
  return { entry, index };
}

/**
 * Undo of `deleteLearning`: the same entry back (same id, values and
 * `createdAt`) in its place. Does nothing and returns false when an entry
 * with that id exists again meanwhile (so an undo never makes a second one),
 * or when the entry is not the current user's.
 */
export function restoreLearning({ entry, index }: RemovedLearning): boolean {
  if (entry.personId !== me() || getLearning(entry.id)) return false;
  useCrmStore.getState().restoreLearning(entry, index);
  return true;
}

/**
 * Record a purchase. `customerId` is a customer, or a business person's own id
 * for a personal order. `date` defaults to today; `pv` (point value) counts
 * toward the monthly PV of `personId`, which defaults to the customer's owner
 * (or the buyer, for a personal order; see saleSellerId). Returns the sale.
 */
export function logSale(input: {
  customerId: string;
  product: string;
  date?: string;
  amount?: number;
  pv?: number;
  personId?: string;
}): Sale {
  const personId =
    input.personId ??
    saleSellerId(
      { id: "", customerId: input.customerId, product: "", date: "" },
      new Map(usePeopleStore.getState().people.map((p) => [p.id, p])),
    );
  return useCrmStore.getState().logSale({
    customerId: input.customerId,
    product: input.product,
    date: input.date ?? localDate(),
    ...(input.amount !== undefined ? { amount: input.amount } : {}),
    ...(input.pv !== undefined ? { pv: input.pv } : {}),
    ...(personId ? { personId } : {}),
  });
}

/** Delete a logged check-in / contact (also used to undo logContact). */
export function removeContact(id: string): void {
  useCrmStore.getState().removeContact(id);
}

/** Delete a logged sale. */
export function removeSale(id: string): void {
  useCrmStore.getState().removeSale(id);
}

/** Update "due for contact" thresholds. */
export function setContactSettings(patch: Partial<Settings>): void {
  useCrmStore.getState().setSettings(patch);
}

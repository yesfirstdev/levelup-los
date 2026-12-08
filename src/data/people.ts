import { useMemo } from "react";
import {
  isArchived,
  isContact,
  isTeamMember,
  usePeopleStore,
  type CrmPerson,
  type LosSyncEntry,
} from "@/stores/peopleStore";
import { useAttendanceStore } from "@/stores/attendanceStore";
import { useOpsStore } from "@/stores/opsStore";
import { logPerson } from "@/stores/activityStore";
import { IS_SUPABASE } from "@/lib/config";
import { normalizePhone } from "@/lib/phone";
import { scheduleRefresh, serverSide } from "./remote";
import { rosterWithout } from "./cascade";
import { removeCardFollowups } from "./cardTasks/mutations";
import { usePipelineStore } from "./pipeline/store";
import { useCustomerPipelineStore } from "./customerPipeline/store";
import { canArchiveContactFor, getUplinePrivacyMap, useUplinePrivacyMap } from "./uplinePrivacy";
import {
  contactOwnerId,
  downlineOf,
  sponsorChain,
  visibleCustomers,
  visibleIdSet,
  type UplinePrivacyMap,
  type Viewer,
} from "./access";
import { getViewer, useViewer } from "./session";

function activeRecruitingIds(cards: { personId: string; droppedAt: string | null }[]): Set<string> {
  const out = new Set<string>();
  for (const c of cards) {
    if (!c.droppedAt) out.add(c.personId);
  }
  return out;
}

function useActiveRecruitingIds(): Set<string> {
  const cards = usePipelineStore((s) => s.cards);
  return useMemo(() => activeRecruitingIds(cards), [cards]);
}

function getActiveRecruitingIds(): Set<string> {
  return activeRecruitingIds(usePipelineStore.getState().cards);
}

// One shared computation per (people, viewer, privacy, recruitingIds) tuple, so many
// components calling useVisibleIds() in the same render don't each walk the tree.
let cache: {
  people: CrmPerson[];
  viewer: Viewer;
  privacy: UplinePrivacyMap;
  recruitingIds: Set<string>;
  ids: Set<string>;
} | null = null;
function cachedVisibleIds(
  people: CrmPerson[],
  viewer: Viewer,
  privacy: UplinePrivacyMap,
  recruitingIds: Set<string>,
): Set<string> {
  if (
    cache &&
    cache.people === people &&
    cache.viewer === viewer &&
    cache.privacy === privacy &&
    cache.recruitingIds === recruitingIds
  ) {
    return cache.ids;
  }
  const ids = visibleIdSet(people, viewer, privacy, recruitingIds);
  cache = { people, viewer, privacy, recruitingIds, ids };
  return ids;
}

/** Non-reactive visible id set (includes archived contacts, matching Postgres `visible_person_ids()`). */
export function getVisibleIdSet(): Set<string> {
  return visibleIdSet(
    usePeopleStore.getState().people,
    getViewer(),
    getUplinePrivacyMap(),
    getActiveRecruitingIds(),
  );
}

/** Ids of everyone the current user may see (team + visible contacts, including archived). */
export function useVisibleIds(): Set<string> {
  const people = usePeopleStore((s) => s.people);
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const recruitingIds = useActiveRecruitingIds();
  return cachedVisibleIds(people, viewer, privacy, recruitingIds);
}

/**
 * Everyone the current user may see: self, team downline, and visible contacts.
 * Excludes archived contacts by default; pass `{ includeArchived: true }` for
 * historical lookups.
 */
export function useVisiblePeople(opts?: { includeArchived?: boolean }): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const includeArchived = !!opts?.includeArchived;
  return useMemo(
    () => people.filter((p) => ids.has(p.id) && (includeArchived || !isArchived(p))),
    [people, ids, includeArchived],
  );
}

/** Tier 1 — visible Team members only (`apprentice` and `ibo`). */
export function useVisibleTeamMembers(): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  return useMemo(() => people.filter((p) => ids.has(p.id) && isTeamMember(p)), [people, ids]);
}

/**
 * Tier 2 — visible Contacts (`contact`, `prospect`, `customer`).
 * Excludes archived contacts by default; pass `{ includeArchived: true }` to include them.
 */
export function useVisibleContacts(opts?: { includeArchived?: boolean }): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const includeArchived = !!opts?.includeArchived;
  return useMemo(
    () =>
      people.filter((p) => ids.has(p.id) && isContact(p) && (includeArchived || !isArchived(p))),
    [people, ids, includeArchived],
  );
}

/** Archived Contacts the current user may see, most recently archived first. */
export function useArchivedContacts(): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  return useMemo(
    () =>
      people
        .filter((p) => ids.has(p.id) && isContact(p) && isArchived(p))
        .sort((a, b) => (b.archivedAt ?? "").localeCompare(a.archivedAt ?? "")),
    [people, ids],
  );
}

/** Visible business-path people (Team + active prospects; excludes plain contacts, customers & archived). */
export function useVisibleTeam(): CrmPerson[] {
  const visible = useVisiblePeople();
  return useMemo(
    () => visible.filter((p) => isTeamMember(p) || p.bizClass === "prospect"),
    [visible],
  );
}

/** One person, or undefined when missing OR not visible (resolves archived contacts too). */
export function usePerson(id: string | undefined): CrmPerson | undefined {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  return useMemo(
    () => (id && ids.has(id) ? people.find((p) => p.id === id) : undefined),
    [people, ids, id],
  );
}

/** Visible active customers (`bizClass === "customer"`), highest monthly volume first. */
export function useVisibleCustomers(opts?: { includeArchived?: boolean }): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const includeArchived = !!opts?.includeArchived;
  return useMemo(
    () =>
      visibleCustomers(people, viewer, privacy, { includeArchived }).sort(
        (a, b) => (b.monthlyVolume ?? 0) - (a.monthlyVolume ?? 0),
      ),
    [people, viewer, privacy, includeArchived],
  );
}

/**
 * Visible customers owned by `personId` (respecting upline privacy).
 */
export function useCustomersOf(personId: string | undefined): CrmPerson[] {
  const customers = useVisibleCustomers();
  return useMemo(
    () => (personId ? customers.filter((c) => contactOwnerId(c) === personId) : []),
    [customers, personId],
  );
}

/**
 * Number of active customers owned by each visible business person (respecting
 * upline privacy). Keys are owner person ids.
 */
export function useCustomerCounts(): Record<string, number> {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  return useMemo(() => {
    const out: Record<string, number> = {};
    for (const p of people) {
      if (p.bizClass !== "customer" || isArchived(p)) continue;
      const owner = contactOwnerId(p);
      if (!owner || !ids.has(owner)) continue;
      if (
        owner !== viewer?.personId &&
        (privacy.get(owner)?.contactsAccess ?? "edit") === "private"
      ) {
        continue;
      }
      out[owner] = (out[owner] ?? 0) + 1;
    }
    return out;
  }, [people, ids, viewer, privacy]);
}

/**
 * Sponsors above `personId`, root-first, limited to people the current user
 * may see (so it stops at the viewer). Empty if the person is not visible.
 */
export function useSponsorChain(personId: string | undefined, max?: number): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  return useMemo(
    () => (personId && ids.has(personId) ? sponsorChain(people, ids, personId, max) : []),
    [people, ids, personId, max],
  );
}

/**
 * Business-path downline of `personId` (not including them), visible people
 * only. Pass `{ directOnly: true }` for the first level.
 */
export function useDownline(
  personId: string | undefined,
  opts: { directOnly?: boolean } = {},
): CrmPerson[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const directOnly = !!opts.directOnly;
  return useMemo(
    () => (personId && ids.has(personId) ? downlineOf(people, ids, personId, directOnly) : []),
    [people, ids, personId, directOnly],
  );
}

/**
 * Non-reactive lookup for code outside React (e.g. a route loader building the
 * page title): the person, or undefined when missing or not visible. Resolves
 * archived contacts too so their profile page can restore them.
 */
export function getPerson(id: string): CrmPerson | undefined {
  const people = usePeopleStore.getState().people;
  return getVisibleIdSet().has(id) ? people.find((p) => p.id === id) : undefined;
}

// ---- Mutations ----

/** Add a person (team member or contact). Logs to the activity timeline. */
export function addPerson(p: Omit<CrmPerson, "id"> & { id?: string }): CrmPerson {
  const viewer = getViewer();
  const next =
    isContact(p) && !p.addedBy && viewer?.personId ? { ...p, addedBy: viewer.personId } : p;
  return usePeopleStore.getState().add(withPhone(next));
}

/** Patch a person. Stage changes are recorded in stageHistory + activity. */
export function updatePerson(id: string, patch: Partial<CrmPerson>): void {
  usePeopleStore.getState().update(id, withPhone(patch));
}

export type ArchiveContactResult = { ok: true; undo: () => void } | { ok: false; error: string };

/**
 * Reversibly archive a Contact (`archivedAt` + `archivedBy`).
 * Excludes them from active contacts lists, pipelines, pickers, and reminders
 * while preserving historical sales & Growth Path PV.
 * Team members (`apprentice`/`ibo`) and self can never be archived.
 */
export function archiveContact(id: string): ArchiveContactResult {
  const viewer = getViewer();
  if (!viewer || viewer.role === "candidate") {
    return { ok: false, error: "You can't archive contacts." };
  }
  const person = getPerson(id);
  if (!person) return { ok: false, error: "Contact not found." };
  if (person.id === viewer.personId) {
    return { ok: false, error: "You cannot archive yourself." };
  }
  if (isTeamMember(person)) {
    return { ok: false, error: "Team members cannot be archived." };
  }
  const people = usePeopleStore.getState().people;
  if (!canArchiveContactFor(viewer, person, getUplinePrivacyMap(), people)) {
    return { ok: false, error: "This contact is view-only." };
  }
  if (isArchived(person)) {
    return { ok: false, error: "Contact is already archived." };
  }
  const at = new Date().toISOString();
  updatePerson(id, { archivedAt: at, archivedBy: viewer.personId });
  return {
    ok: true,
    undo: () => {
      updatePerson(id, { archivedAt: null, archivedBy: null });
    },
  };
}

/**
 * Restore an archived Contact back into active lists and pipelines.
 */
export function restoreContact(id: string): ArchiveContactResult {
  const viewer = getViewer();
  if (!viewer || viewer.role === "candidate") {
    return { ok: false, error: "You can't restore contacts." };
  }
  const person = getPerson(id);
  if (!person) return { ok: false, error: "Contact not found." };
  if (isTeamMember(person)) {
    return { ok: false, error: "Team members cannot be archived." };
  }
  const people = usePeopleStore.getState().people;
  if (!canArchiveContactFor(viewer, person, getUplinePrivacyMap(), people)) {
    return { ok: false, error: "This contact is view-only." };
  }
  if (!isArchived(person)) {
    return { ok: false, error: "Contact is not archived." };
  }
  const prevAt = person.archivedAt ?? null;
  const prevBy = person.archivedBy ?? null;
  updatePerson(id, { archivedAt: null, archivedBy: null });
  return {
    ok: true,
    undo: () => {
      updatePerson(id, { archivedAt: prevAt, archivedBy: prevBy });
    },
  };
}

/** Phone numbers are stored one way: "(512) 555-0102" (src/lib/phone.ts). */
function withPhone<T extends { phone?: string }>(p: T): T {
  if (!("phone" in p) || p.phone === undefined) return p;
  return { ...p, phone: normalizePhone(p.phone) || undefined };
}

/**
 * Patch several people at once (bulk actions on the People list); each change
 * is recorded like `updatePerson`. Returns an undo that puts back exactly the
 * fields that changed, stage history included, so an undone stage change
 * doesn't count as a registration.
 */
export function updatePeople(changes: { id: string; patch: Partial<CrmPerson> }[]): () => void {
  const store = usePeopleStore.getState();
  const before = new Map<string, { prev: CrmPerson; keys: (keyof CrmPerson)[] }>();
  for (const { id, patch } of changes) {
    const prev = store.getById(id);
    if (!prev || before.has(id)) continue;
    before.set(id, {
      prev,
      keys: [...(Object.keys(patch) as (keyof CrmPerson)[]), "stageHistory", "lastUpdatedAt"],
    });
    store.update(id, patch);
  }
  return () => {
    usePeopleStore.setState({
      people: usePeopleStore.getState().people.map((p) => {
        const b = before.get(p.id);
        if (!b) return p;
        const restored: Record<string, unknown> = { ...p };
        for (const k of b.keys) restored[k] = b.prev[k];
        return restored as unknown as CrmPerson;
      }),
    });
    for (const id of before.keys()) logPerson("updated", id, "Change undone");
  };
}

/**
 * Delete a person. Their direct downline and any customers they own move to
 * their sponsor (so nobody drops out of view); their attendance rows, travel
 * plans and shared-cost memberships are removed, and shared costs they
 * organized pass to that sponsor. Rules: src/data/cascade.ts.
 */
function dropPersonCards(id: string): void {
  const pCards = usePipelineStore.getState().cards;
  if (pCards.some((c) => c.personId === id)) {
    usePipelineStore.setState({ cards: pCards.filter((c) => c.personId !== id) });
  }
  const cCards = useCustomerPipelineStore.getState().cards;
  if (cCards.some((c) => c.entryId === id)) {
    useCustomerPipelineStore.setState({ cards: cCards.filter((c) => c.entryId !== id) });
  }
}

export function removePerson(id: string): void {
  if (!usePeopleStore.getState().getById(id)) return;
  if (IS_SUPABASE) {
    removePersonRemote(id);
    return;
  }
  const heirId = usePeopleStore.getState().remove(id);
  useAttendanceStore.getState().removeWhere((a) => a.personId === id);
  useAttendanceStore.getState().removeNotesWhere((n) => n.personId === id);
  useOpsStore.getState().removePerson(id, heirId);
  dropPersonCards(id);
  // Both recruiting and customer board tasks/notes go with the person (and assignee/author cleared).
  removeCardFollowups({ personId: id, entryId: id });
}

/**
 * Real accounts: only the delete is written. The database moves the downline
 * and contacts, hands over costs, removes attendance / travel / cost / card rows and
 * writes the activity entries itself (people_before_delete trigger and
 * foreign-key cascades), so the same changes are shown here without writing
 * them; the activity entries arrive with the next refetch.
 */
function removePersonRemote(id: string): void {
  const people = usePeopleStore.getState().people;
  const r = rosterWithout(people, id);
  if (!r.removed) return;
  const after = new Map(r.people.map((p) => [p.id, p]));
  serverSide(() => {
    usePeopleStore.setState({ people: people.map((p) => after.get(p.id) ?? p) });
    useAttendanceStore.getState().removeWhere((a) => a.personId === id);
    useAttendanceStore.getState().removeNotesWhere((n) => n.personId === id);
    useOpsStore.getState().removePerson(id, r.heirId);
    dropPersonCards(id);
    // The database cascades both recruiting and customer tasks/notes (and clears assignee/author).
    removeCardFollowups({ personId: id, entryId: id });
  });
  usePeopleStore.setState({ people: usePeopleStore.getState().people.filter((p) => p.id !== id) });
  scheduleRefresh(["crm"], 1500);
}

// ---- Mind map sync (non-reactive; used by the mind map's tree store) ----

/**
 * Upsert mind-map members into the roster: match by losUid, then by a unique
 * unclaimed name, else create (rules in src/data/losSync.ts).
 */
export function syncPeopleFromLos(entries: LosSyncEntry[]): void {
  usePeopleStore.getState().syncFromLos(entries);
}

/** The roster person linked to a mind-map uid, if any (not visibility-filtered). */
export function getPersonByLosUid(uid: string): CrmPerson | undefined {
  return usePeopleStore.getState().getByLosUid(uid);
}

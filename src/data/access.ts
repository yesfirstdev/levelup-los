/**
 * Visibility rules (pure functions, no React, no stores).
 *
 * Mirrors Postgres RLS (migrations 20261121000100_unified_contacts.sql):
 *  - leader, ibo, apprentice: themselves + their Team (apprentice/ibo)
 *    downline, plus their own Contacts (`contact`/`prospect`/`customer`) and
 *    their downline's Contacts unless the owner set `upline_privacy` to
 *    `'private'`.
 *  - candidate: only themselves.
 *  - a leader's deputy (`viewer.deputyOf`): also sees the leader, the leader's
 *    team downline, and their Contacts (subject to `upline_privacy`).
 *  - Events: everyone sees the event list; attendance rows / rosters are
 *    filtered to visible people.
 *  - A person id that is not visible behaves as "not found".
 */
import { isArchived, isTeamMember, type CrmPerson } from "@/stores/personClass";
import type { Attendance } from "@/stores/attendanceStore";
import type { Role } from "@/stores/sessionStore";

/**
 * Who is looking. `null` = nobody logged in (sees nothing). `deputyOf` lists
 * the leaders this person is a deputy of (src/data/team).
 */
export type Viewer = { personId: string; role: Role; deputyOf?: readonly string[] } | null;

export interface UplinePrivacyRule {
  contactsAccess?: "edit" | "view" | "private";
  salesAccess?: "detailed" | "totals_only";
  recruitingAccess?: "edit" | "view" | "private";
}

export type UplinePrivacyMap = ReadonlyMap<string, UplinePrivacyRule>;

/** The apprentice/IBO who owns a Contact (`ownerId ?? sponsorId ?? null`). */
export const contactOwnerId = (p: Pick<CrmPerson, "ownerId" | "sponsorId">): string | null =>
  p.ownerId ?? p.sponsorId ?? null;

/** Business-path children by sponsor id (team members only: apprentice / ibo). */
function childrenIndex(people: CrmPerson[]): Map<string, string[]> {
  const kids = new Map<string, string[]>();
  for (const p of people) {
    if (!isTeamMember(p) || !p.sponsorId) continue;
    const arr = kids.get(p.sponsorId) ?? [];
    arr.push(p.id);
    kids.set(p.sponsorId, arr);
  }
  return kids;
}

/** All team ids (apprentice/ibo) in `rootId`'s downline, including `rootId` itself. */
export function downlineIds(people: CrmPerson[], rootId: string): Set<string> {
  const kids = childrenIndex(people);
  const out = new Set<string>([rootId]);
  const stack = [rootId];
  while (stack.length) {
    const id = stack.pop()!;
    for (const c of kids.get(id) ?? []) {
      if (!out.has(c)) {
        out.add(c);
        stack.push(c);
      }
    }
  }
  return out;
}

/** Team (apprentice/ibo) ids visible to the viewer (mirrors `visible_team_ids()`). */
export function visibleTeamIds(people: CrmPerson[], viewer: Viewer): Set<string> {
  if (!viewer) return new Set();
  if (viewer.role === "candidate") return new Set([viewer.personId]);
  const team = downlineIds(people, viewer.personId);
  for (const leaderId of viewer.deputyOf ?? []) {
    for (const id of downlineIds(people, leaderId)) team.add(id);
  }
  return team;
}

interface ContactVisibility {
  person: CrmPerson;
  contactsOk: boolean;
  recruitingOk: boolean;
}

/**
 * Walk all contacts directly or transitively owned/sponsored by `viewer` or
 * `visibleTeamIds(people, viewer)`, propagating per-track privacy flags across
 * contact-under-contact hops (exact parity with Postgres `visible_person_ids()`).
 */
function walkVisibleContacts(
  people: CrmPerson[],
  viewer: NonNullable<Viewer>,
  team: Set<string>,
  privacy?: UplinePrivacyMap,
): ContactVisibility[] {
  const byParent = new Map<string, CrmPerson[]>();
  const roots: {
    person: CrmPerson;
    contactsOk: boolean;
    recruitingOk: boolean;
    path: Set<string>;
  }[] = [];
  for (const p of people) {
    if (isTeamMember(p)) continue;
    const owner = contactOwnerId(p);
    if (!owner) continue;
    const arr = byParent.get(owner);
    if (arr) arr.push(p);
    else byParent.set(owner, [p]);

    if (owner === viewer.personId) {
      roots.push({ person: p, contactsOk: true, recruitingOk: true, path: new Set([p.id]) });
    } else if (team.has(owner)) {
      const rule = privacy?.get(owner);
      const contactsOk = (rule?.contactsAccess ?? "edit") !== "private";
      const recruitingOk = (rule?.recruitingAccess ?? "edit") !== "private";
      if (contactsOk || recruitingOk) {
        roots.push({ person: p, contactsOk, recruitingOk, path: new Set([p.id]) });
      }
    }
  }

  const out: ContactVisibility[] = [];
  const queue = roots;
  for (let i = 0; i < queue.length; i++) {
    const cur = queue[i];
    out.push({
      person: cur.person,
      contactsOk: cur.contactsOk,
      recruitingOk: cur.recruitingOk,
    });
    const kids = byParent.get(cur.person.id);
    if (!kids) continue;
    const rule = privacy?.get(cur.person.id);
    const nextContactsOk =
      cur.contactsOk &&
      (cur.person.id === viewer.personId || (rule?.contactsAccess ?? "edit") !== "private");
    const nextRecruitingOk =
      cur.recruitingOk &&
      (cur.person.id === viewer.personId || (rule?.recruitingAccess ?? "edit") !== "private");
    if (!nextContactsOk && !nextRecruitingOk) continue;
    for (const child of kids) {
      if (cur.path.has(child.id)) continue;
      const nextPath = new Set(cur.path);
      nextPath.add(child.id);
      queue.push({
        person: child,
        contactsOk: nextContactsOk,
        recruitingOk: nextRecruitingOk,
        path: nextPath,
      });
    }
  }
  return out;
}

/**
 * Ids of every person (team + visible Contacts) the viewer may see.
 * `recruitingPersonIds` optionally marks Contacts who have an active recruiting card
 * (needed only when a Contact owner sets `contactsAccess: "private"` while leaving `recruitingAccess` open).
 */
export function visibleIdSet(
  people: CrmPerson[],
  viewer: Viewer,
  privacy?: UplinePrivacyMap,
  recruitingPersonIds?: ReadonlySet<string>,
): Set<string> {
  if (!viewer) return new Set();
  if (viewer.role === "candidate") return new Set([viewer.personId]);
  const team = visibleTeamIds(people, viewer);
  const out = new Set<string>(team);
  for (const { person, contactsOk, recruitingOk } of walkVisibleContacts(
    people,
    viewer,
    team,
    privacy,
  )) {
    const onRecruiting =
      person.bizClass === "prospect" || (recruitingPersonIds?.has(person.id) ?? false);
    if (contactsOk || (onRecruiting && recruitingOk)) out.add(person.id);
  }
  return out;
}

/** People (team + visible Contacts) the viewer may see, in roster order. */
export function visiblePeople(
  people: CrmPerson[],
  viewer: Viewer,
  privacy?: UplinePrivacyMap,
  recruitingPersonIds?: ReadonlySet<string>,
): CrmPerson[] {
  const ids = visibleIdSet(people, viewer, privacy, recruitingPersonIds);
  return people.filter((p) => ids.has(p.id));
}

/**
 * Customers the viewer may see (`bizClass === "customer"`, respecting upline privacy).
 * Excludes archived contacts unless `opts.includeArchived` is true.
 */
export function visibleCustomers(
  people: CrmPerson[],
  viewer: Viewer,
  privacy?: UplinePrivacyMap,
  opts?: { includeArchived?: boolean },
): CrmPerson[] {
  if (!viewer || viewer.role === "candidate") return [];
  const team = visibleTeamIds(people, viewer);
  const allowed = new Set<string>();
  for (const { person, contactsOk } of walkVisibleContacts(people, viewer, team, privacy)) {
    if (
      contactsOk &&
      person.bizClass === "customer" &&
      (opts?.includeArchived || !isArchived(person))
    ) {
      allowed.add(person.id);
    }
  }
  return people.filter((p) => allowed.has(p.id));
}

/** True when `id` is visible to the viewer. */
export function canSeePerson(
  people: CrmPerson[],
  viewer: Viewer,
  id: string,
  privacy?: UplinePrivacyMap,
  recruitingPersonIds?: ReadonlySet<string>,
): boolean {
  return visibleIdSet(people, viewer, privacy, recruitingPersonIds).has(id);
}

/** Attendance rows whose person is visible. */
export function filterAttendances(
  attendances: Attendance[],
  visibleIds: Set<string>,
): Attendance[] {
  return attendances.filter((a) => visibleIds.has(a.personId));
}

/**
 * Sponsor chain above `personId`, root-first, stopping at the first sponsor
 * the viewer cannot see (so an IBO never sees their upline's upline).
 * Excludes the person themselves. `max` limits how many levels are returned.
 */
export function sponsorChain(
  people: CrmPerson[],
  visibleIds: Set<string>,
  personId: string,
  max = Infinity,
): CrmPerson[] {
  const byId = new Map(people.map((p) => [p.id, p]));
  const chain: CrmPerson[] = [];
  let cur = byId.get(personId);
  const seen = new Set<string>();
  while (cur?.sponsorId && chain.length < max && !seen.has(cur.sponsorId)) {
    seen.add(cur.sponsorId);
    const sp = byId.get(cur.sponsorId);
    if (!sp || !visibleIds.has(sp.id)) break;
    chain.unshift(sp);
    cur = sp;
  }
  return chain;
}

/**
 * Team-path downline of `personId` (excluding them), filtered to visible
 * people. `directOnly` returns just their first level.
 */
export function downlineOf(
  people: CrmPerson[],
  visibleIds: Set<string>,
  personId: string,
  directOnly = false,
): CrmPerson[] {
  if (directOnly) {
    return people.filter(
      (p) => isTeamMember(p) && p.sponsorId === personId && visibleIds.has(p.id),
    );
  }
  const ids = downlineIds(people, personId);
  ids.delete(personId);
  return people.filter((p) => ids.has(p.id) && isTeamMember(p) && visibleIds.has(p.id));
}

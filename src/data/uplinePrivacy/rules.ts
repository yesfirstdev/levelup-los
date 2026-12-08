/**
 * Pure upline-privacy rules (no React, no stores).
 *
 * Mirrors Postgres RLS in `20261121000100_unified_contacts.sql`:
 *  - Absent row => open defaults (`edit`, `detailed`, `edit`).
 *  - Contacts / Recruiting: owner always has full access; uplines & deputies
 *    need `!== 'private'` to view and `=== 'edit'` to modify.
 *  - Archive / Restore: matches `people_guard()` — downline archive/restore
 *    requires BOTH `contactsAccess === 'edit'` AND `recruitingAccess === 'edit'`.
 *  - Sales: owner always sees own sales; uplines need `salesAccess === 'detailed'`
 *    and (for customer sales) `contactsAccess !== 'private'`.
 */
import { isContact, isTeamMember, type CrmPerson } from "@/stores/peopleStore";
import { contactOwnerId, visibleTeamIds, type UplinePrivacyMap, type Viewer } from "../access";
import { DEFAULT_UPLINE_PRIVACY, type UplinePrivacy } from "./types";

export { DEFAULT_UPLINE_PRIVACY };

export function privacyFor(rows: readonly UplinePrivacy[], personId: string): UplinePrivacy {
  const existing = rows.find((r) => r.personId === personId);
  if (existing) return existing;
  return {
    personId,
    ...DEFAULT_UPLINE_PRIVACY,
    updatedAt: "",
  };
}

export function toPrivacyMap(rows: readonly UplinePrivacy[]): UplinePrivacyMap {
  const map = new Map<string, UplinePrivacy>();
  for (const r of rows) map.set(r.personId, r);
  return map;
}

/**
 * Walk contact-ownership ancestors (cycle-safe) from `person` up to (and
 * including) its governing Tier-1 team owner — matching Postgres `walk` CTE in
 * `board_card_access()`. When `people` is omitted, checks only the direct owner.
 */
function contactAncestors(
  person: Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">,
  people?: readonly Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">[],
): { ancestors: string[]; teamOwner: string | null } {
  const direct = contactOwnerId(person);
  if (!direct) return { ancestors: [], teamOwner: null };
  if (!people?.length) return { ancestors: [direct], teamOwner: direct };
  const byId = new Map(people.map((p) => [p.id, p]));
  const ancestors: string[] = [];
  const seen = new Set<string>([person.id]);
  let cur: string | null = direct;
  let teamOwner: string | null = null;
  while (cur && !seen.has(cur)) {
    seen.add(cur);
    ancestors.push(cur);
    const anc = byId.get(cur);
    if (!anc) {
      teamOwner = cur;
      break;
    }
    if (isTeamMember(anc)) {
      teamOwner = anc.id;
      break;
    }
    cur = contactOwnerId(anc);
  }
  return { ancestors, teamOwner };
}

function inViewerTeam(
  viewer: Viewer,
  targetId: string | null,
  people?: readonly Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">[],
): boolean {
  if (!viewer || viewer.role === "candidate" || !targetId) return false;
  if (targetId === viewer.personId) return true;
  if (!people?.length) return true;
  return visibleTeamIds(people as CrmPerson[], viewer).has(targetId);
}

/** Whether the viewer can see a Contact's customer/contact details under upline privacy. */
export function canSeeContactFor(
  viewer: Viewer,
  person: Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">,
  privacy?: UplinePrivacyMap,
  people?: readonly Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">[],
): boolean {
  if (!viewer || viewer.role === "candidate" || !isContact(person)) return false;
  const { ancestors, teamOwner } = contactAncestors(person, people);
  if (!ancestors.length || !inViewerTeam(viewer, teamOwner, people)) return false;
  for (const anc of ancestors) {
    if (anc === viewer.personId) return true;
    if ((privacy?.get(anc)?.contactsAccess ?? "edit") === "private") return false;
  }
  return true;
}

/** Whether the viewer can edit a Contact (profile details, customer board, tasks, notes). */
export function canEditContactFor(
  viewer: Viewer,
  person: Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">,
  privacy?: UplinePrivacyMap,
  people?: readonly Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">[],
): boolean {
  if (!viewer || viewer.role === "candidate" || !isContact(person)) return false;
  const { ancestors, teamOwner } = contactAncestors(person, people);
  if (!ancestors.length || !inViewerTeam(viewer, teamOwner, people)) return false;
  for (const anc of ancestors) {
    if (anc === viewer.personId) return true;
    if ((privacy?.get(anc)?.contactsAccess ?? "edit") !== "edit") return false;
  }
  return true;
}

/** Whether the viewer can see a person on the Recruiting pipeline under upline privacy. */
export function canSeeRecruitingFor(
  viewer: Viewer,
  person: Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">,
  privacy?: UplinePrivacyMap,
  people?: readonly Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">[],
): boolean {
  if (!viewer || viewer.role === "candidate") return false;
  if (isTeamMember(person)) return inViewerTeam(viewer, person.id, people);
  const { ancestors, teamOwner } = contactAncestors(person, people);
  if (!ancestors.length || !inViewerTeam(viewer, teamOwner, people)) return false;
  for (const anc of ancestors) {
    if (anc === viewer.personId) return true;
    if ((privacy?.get(anc)?.recruitingAccess ?? "edit") === "private") return false;
  }
  return true;
}

/** Whether the viewer can edit/move a person on the Recruiting pipeline. */
export function canEditRecruitingFor(
  viewer: Viewer,
  person: Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">,
  privacy?: UplinePrivacyMap,
  people?: readonly Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">[],
): boolean {
  if (!viewer || viewer.role === "candidate" || person.id === viewer.personId) return false;
  if (isTeamMember(person)) return inViewerTeam(viewer, person.id, people);
  const { ancestors, teamOwner } = contactAncestors(person, people);
  if (!ancestors.length || !inViewerTeam(viewer, teamOwner, people)) return false;
  for (const anc of ancestors) {
    if (anc === viewer.personId) return true;
    if ((privacy?.get(anc)?.recruitingAccess ?? "edit") !== "edit") return false;
  }
  return true;
}

/**
 * Whether the viewer can archive or restore a Contact.
 * Mirrors `people_guard()`: team members & self can never be archived; for a
 * downline's contact, BOTH `contactsAccess === 'edit'` AND
 * `recruitingAccess === 'edit'` are required.
 */
export function canArchiveContactFor(
  viewer: Viewer,
  person: Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">,
  privacy?: UplinePrivacyMap,
  people?: readonly Pick<CrmPerson, "id" | "bizClass" | "ownerId" | "sponsorId">[],
): boolean {
  if (
    !viewer ||
    viewer.role === "candidate" ||
    !isContact(person) ||
    person.id === viewer.personId
  ) {
    return false;
  }
  const owner = contactOwnerId(person);
  if (!owner) return false;
  if (owner === viewer.personId) return true;
  return (
    canEditContactFor(viewer, person, privacy, people) &&
    canEditRecruitingFor(viewer, person, privacy, people)
  );
}

/**
 * Whether the viewer may read granular sales rows attributed to `sellerId`.
 * Mirrors `sales` SELECT RLS: owner always sees own sales; uplines need
 * `salesAccess === 'detailed'` and (when `isCustomerSale`) `contactsAccess !== 'private'`.
 */
export function canViewDetailedSalesFor(
  viewer: Viewer,
  sellerId: string,
  privacy?: UplinePrivacyMap,
  isCustomerSale = true,
): boolean {
  if (!viewer || viewer.role === "candidate") return false;
  if (sellerId === viewer.personId) return true;
  const rule = privacy?.get(sellerId);
  if ((rule?.salesAccess ?? "detailed") !== "detailed") return false;
  if (isCustomerSale && (rule?.contactsAccess ?? "edit") === "private") return false;
  return true;
}

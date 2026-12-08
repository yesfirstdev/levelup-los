import type { ContactRating } from "@/data/rating";

/**
 * Two-tier CRM model:
 *  - Tier 1 — Team (IBOs): `apprentice` and `ibo`. They sit on the org tree,
 *    sponsor others, and use Growth Path, Chats, Events, and Team map.
 *  - Tier 2 — Contacts: `contact` (and legacy `prospect` / `customer`). Every
 *    person not yet in your business is ONE row belonging to an owner/sponsor
 *    and can simultaneously participate in the Customer and Recruiting tracks.
 */
export type BizClass = "contact" | "prospect" | "apprentice" | "ibo" | "customer";

export type ListTier = "A" | "B" | "C";

export type PipelineStage = "prospect" | "apprentice" | "ibo";

export type PersonPath = "business" | "customer";

export interface StageChange {
  stage: PipelineStage;
  at: string; // ISO timestamp
}

export interface CrmPerson {
  id: string;
  name: string;
  email?: string;
  phone?: string;
  bizClass: BizClass;
  iboNumber?: string;
  ltdNumber?: string;
  location?: string;
  sponsorId?: string | null;
  /** Date the business was started — drives the apprentice -> IBO promotion. */
  businessStartDate?: string; // ISO date
  joinedDate?: string; // ISO date
  /** Contacts only: the apprentice/IBO who owns this contact. */
  ownerId?: string | null;
  /** Contacts only: A = know well, B = know of, C = yet to know / marketplace. */
  listTier?: ListTier;
  /** Contacts only: hot / warm / cold heat rating. */
  rating?: ContactRating;
  /** Contacts only: how you know them ("Work friend", "Gym", "Coffee shop"). */
  howKnown?: string;
  /** Contacts only: who added them (the owner, or an upline helping them). */
  addedBy?: string;
  /** Customers only: monthly volume, used to rank top-producing customers. */
  monthlyVolume?: number;
  /** Customers only: on Ditto (the monthly product subscription) since this day ("YYYY-MM-DD"). */
  dittoSince?: string;
  notes?: string;
  pipelineStage?: PipelineStage;
  stageHistory?: StageChange[];
  tags?: string[];
  lastUpdatedAt?: string; // ISO
  /** Stable link to a mind-map node (shared roster). */
  losUid?: string;
  /** Contacts: who referred them (src/data/referrals). */
  referredBy?: string | null;
  /** Contacts only: ISO timestamp when archived (hidden from active lists/pipelines; sales preserved). */
  archivedAt?: string | null;
  /** Contacts only: personId of who archived this contact. */
  archivedBy?: string | null;
}

export function isTeamMember(p: Pick<CrmPerson, "bizClass">): boolean {
  return p.bizClass === "apprentice" || p.bizClass === "ibo";
}

export function isContact(p: Pick<CrmPerson, "bizClass">): boolean {
  return !isTeamMember(p);
}

export function isArchived(p: Pick<CrmPerson, "archivedAt">): boolean {
  return Boolean(p.archivedAt);
}

export function isCustomer(p: Pick<CrmPerson, "bizClass">): boolean {
  return p.bizClass === "customer";
}

export function personPath(p: Pick<CrmPerson, "bizClass">): PersonPath {
  return isCustomer(p) ? "customer" : "business";
}

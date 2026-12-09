/**
 * What deleting a person or an event does to the rest of the data (pure
 * functions, no React, no stores; the stores and src/data call these).
 *
 * Deleting a person:
 *  - their direct business downline moves up to the deleted person's sponsor,
 *    so nobody drops out of their upline's view;
 *  - customers they own move to the same sponsor;
 *  - their attendance rows, travel plans and shared-cost memberships (and
 *    sandbox payments) go away; shared costs they organized pass to the sponsor.
 *
 * Deleting an event removes its attendance rows, travel plans, shared costs
 * and the sandbox payments for those costs.
 */
import { isContact, isTeamMember, type CrmPerson } from "@/stores/peopleStore";
import type { Logistics, Payment, SharedCost } from "@/stores/opsStore";
import { contactOwnerId } from "./access";

export interface RosterRemoval {
  people: CrmPerson[];
  removed?: CrmPerson;
  /** Where the downline and contacts went (the removed person's sponsor / nearest team owner). */
  heirId: string | null;
  /** Team members whose sponsor changed. */
  moved: string[];
  /** Contacts whose owner/sponsor changed. */
  reassigned: string[];
}

/** The roster without `id`, with their team downline and contacts moved to their heir. */
export function rosterWithout(people: CrmPerson[], id: string): RosterRemoval {
  const byId = new Map(people.map((p) => [p.id, p]));
  const removed = byId.get(id);
  if (!removed) return { people, heirId: null, moved: [], reassigned: [] };
  let heirId: string | null = null;
  if (isTeamMember(removed)) {
    heirId = removed.sponsorId ?? null;
  } else {
    // Walk contact chain cycle-safely up to nearest team owner.
    const seen = new Set<string>([removed.id]);
    let cur = contactOwnerId(removed);
    while (cur && !seen.has(cur)) {
      seen.add(cur);
      const anc = byId.get(cur);
      if (!anc) break;
      if (isTeamMember(anc)) {
        heirId = anc.id;
        break;
      }
      cur = contactOwnerId(anc);
    }
  }
  const moved: string[] = [];
  const reassigned: string[] = [];
  const out: CrmPerson[] = [];
  for (const p of people) {
    if (p.id === id) continue;
    if (isTeamMember(p) && p.sponsorId === id) {
      moved.push(p.id);
      out.push({ ...p, sponsorId: heirId && p.id !== heirId ? heirId : null });
    } else if (isContact(p) && contactOwnerId(p) === id) {
      reassigned.push(p.id);
      const nextOwner = heirId && p.id !== heirId ? heirId : null;
      out.push({ ...p, ownerId: nextOwner, sponsorId: nextOwner });
    } else {
      out.push(p);
    }
  }
  return { people: out, removed, heirId, moved, reassigned };
}

export interface OpsData {
  logistics: Record<string, Logistics>;
  costs: SharedCost[];
  payments: Record<string, Payment>;
}

const keyParts = (key: string) => {
  const i = key.indexOf(":");
  return [key.slice(0, i), key.slice(i + 1)] as const;
};

/**
 * Ops data without a person: their travel plans, cost memberships, share
 * overrides and payments are dropped; costs they organized pass to `heirId`
 * (left as-is when there is no heir).
 */
export function opsWithoutPerson(ops: OpsData, personId: string, heirId: string | null): OpsData {
  const logistics = Object.fromEntries(
    Object.entries(ops.logistics).filter(([k]) => keyParts(k)[1] !== personId),
  );
  const payments = Object.fromEntries(
    Object.entries(ops.payments).filter(([k]) => keyParts(k)[1] !== personId),
  );
  const costs = ops.costs.map((c) => {
    const overrides = { ...c.overrides };
    delete overrides[personId];
    // The heir only takes over managing the cost; they are not opted in.
    const ownerId = c.ownerId === personId && heirId ? heirId : c.ownerId;
    return { ...c, ownerId, members: c.members.filter((m) => m !== personId), overrides };
  });
  return { logistics, costs, payments };
}

/** Ops data without an event: its travel plans, shared costs and their payments. */
export function opsWithoutEvent(ops: OpsData, eventId: string): OpsData {
  const gone = new Set(ops.costs.filter((c) => c.eventId === eventId).map((c) => c.id));
  return {
    logistics: Object.fromEntries(
      Object.entries(ops.logistics).filter(([k]) => keyParts(k)[0] !== eventId),
    ),
    costs: ops.costs.filter((c) => !gone.has(c.id)),
    payments: Object.fromEntries(
      Object.entries(ops.payments).filter(([k]) => !gone.has(keyParts(k)[0])),
    ),
  };
}

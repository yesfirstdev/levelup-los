import { storageKey } from "@/lib/brand";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { dataStorage, seedOr } from "./storage";
import { logPerson } from "./activityStore";
import { parseDate } from "@/lib/dates";
import { seedPeople, SEED_VERSION } from "@/data/seed";
import { rosterWithout } from "@/data/cascade";
import { syncLosEntries, type LosSyncEntry } from "@/data/losSync";
import {
  isArchived,
  isContact,
  isCustomer,
  isTeamMember,
  personPath,
  type BizClass,
  type CrmPerson,
  type ListTier,
  type PersonPath,
  type PipelineStage,
  type StageChange,
} from "./personClass";

export type { LosSyncEntry };
export {
  isArchived,
  isContact,
  isCustomer,
  isTeamMember,
  personPath,
  type BizClass,
  type CrmPerson,
  type ListTier,
  type PersonPath,
  type PipelineStage,
  type StageChange,
};

interface PeopleState {
  people: CrmPerson[];
  add: (p: Omit<CrmPerson, "id"> & { id?: string }) => CrmPerson;
  update: (id: string, patch: Partial<CrmPerson>) => void;
  /**
   * Remove a person; their direct downline and contacts move to the removed
   * person's sponsor. Returns that sponsor's id (the "heir"), or null.
   */
  remove: (id: string) => string | null;
  getById: (id: string) => CrmPerson | undefined;
  getByLosUid: (uid: string) => CrmPerson | undefined;
  bulkAdd: (people: CrmPerson[]) => void;
  /** Upsert mind-map members into the shared roster (rules in src/data/losSync.ts). */
  syncFromLos: (entries: LosSyncEntry[]) => void;
}

export const DAY = 24 * 60 * 60 * 1000;

function addOneYear(iso: string): Date {
  const d = parseDate(iso);
  return new Date(d.getFullYear() + 1, d.getMonth(), d.getDate());
}

/**
 * An apprentice whose first contract year has elapsed is treated as an IBO.
 */
export function effectiveBizClass(p: CrmPerson, today = new Date()): BizClass {
  if (p.bizClass !== "apprentice" || !p.businessStartDate) return p.bizClass;
  return addOneYear(p.businessStartDate) <= today ? "ibo" : "apprentice";
}

export type ApprenticeAlert = "90d" | "30d" | "due" | null;

/** Warn 90 and 30 days before the apprentice anniversary. */
export function apprenticeAlertLevel(p: CrmPerson, today = new Date()): ApprenticeAlert {
  if (p.bizClass !== "apprentice" || !p.businessStartDate) return null;
  const anniversary = addOneYear(p.businessStartDate);
  const days = Math.ceil((anniversary.getTime() - today.getTime()) / DAY);
  if (days <= 0) return "due";
  if (days <= 30) return "30d";
  if (days <= 90) return "90d";
  return null;
}

export function apprenticeAlertLabel(level: ApprenticeAlert): string {
  switch (level) {
    case "due":
      return "Apprentice year complete — now an IBO";
    case "30d":
      return "Becomes an IBO within 30 days";
    case "90d":
      return "Becomes an IBO within 90 days";
    default:
      return "";
  }
}

export function customersOf(people: CrmPerson[], ownerId: string): CrmPerson[] {
  return people
    .filter(
      (p) => p.bizClass === "customer" && !isArchived(p) && (p.ownerId ?? p.sponsorId) === ownerId,
    )
    .sort((a, b) => (b.monthlyVolume ?? 0) - (a.monthlyVolume ?? 0));
}

export function topCustomers(people: CrmPerson[], ownerId: string, n = 3): CrmPerson[] {
  return customersOf(people, ownerId).slice(0, n);
}

export const bizClassLabel: Record<BizClass, string> = {
  contact: "Contact",
  prospect: "Prospect",
  apprentice: "Apprentice",
  ibo: "IBO",
  customer: "Customer",
};

export const bizClassShort: Record<BizClass, string> = {
  contact: "C",
  prospect: "P",
  apprentice: "A",
  ibo: "IBO",
  customer: "Cust",
};

function defaultStage(bc: BizClass): PipelineStage | undefined {
  if (bc === "customer" || bc === "contact") return undefined;
  return bc === "ibo" ? "ibo" : bc === "apprentice" ? "apprentice" : "prospect";
}

export const usePeopleStore = create<PeopleState>()(
  persist(
    (set, get) => ({
      people: seedOr(seedPeople, []),
      add: (p) => {
        const stage =
          p.bizClass === "customer" || p.bizClass === "contact"
            ? undefined
            : (p.pipelineStage ?? defaultStage(p.bizClass));
        const now = new Date().toISOString();
        const contact = isContact(p);
        const owner = contact ? (p.ownerId ?? p.sponsorId ?? null) : null;
        const archivedAt = contact ? (p.archivedAt ?? null) : null;
        const archivedBy = archivedAt ? (p.archivedBy ?? null) : null;
        const person: CrmPerson = {
          ...p,
          id: p.id ?? crypto.randomUUID(),
          ...(contact
            ? { ownerId: owner, sponsorId: owner, archivedAt, archivedBy }
            : { ownerId: null, archivedAt: null, archivedBy: null }),
          pipelineStage: stage,
          stageHistory: stage ? [{ stage, at: now }] : undefined,
          lastUpdatedAt: now,
        };
        set({ people: [...get().people, person] });
        logPerson("created", person.id, `Added ${person.name} (${bizClassLabel[person.bizClass]})`);
        return person;
      },
      update: (id, patch) => {
        const prev = get().people.find((p) => p.id === id);
        if (!prev) return;
        const now = new Date().toISOString();
        let stageHistory = prev.stageHistory ?? [];
        const buildNext = (p: CrmPerson): CrmPerson => {
          const next: CrmPerson = { ...p, ...patch, stageHistory, lastUpdatedAt: now };
          if (isContact(next)) {
            const owner =
              patch.ownerId !== undefined
                ? patch.ownerId
                : patch.sponsorId !== undefined
                  ? patch.sponsorId
                  : isTeamMember(p)
                    ? (p.sponsorId ?? null)
                    : (next.ownerId ?? next.sponsorId ?? null);
            next.ownerId = owner;
            next.sponsorId = owner;
            if (
              isTeamMember(p) &&
              next.bizClass === "contact" &&
              patch.pipelineStage === undefined
            ) {
              next.pipelineStage = undefined;
            }
            if (!next.archivedAt) {
              next.archivedAt = null;
              next.archivedBy = null;
            }
          } else {
            next.ownerId = null;
            next.archivedAt = null;
            next.archivedBy = null;
          }
          return next;
        };

        if (patch.pipelineStage && patch.pipelineStage !== prev.pipelineStage) {
          stageHistory = [...stageHistory, { stage: patch.pipelineStage, at: now }];
          logPerson("stage_changed", id, `Pipeline → ${patch.pipelineStage}`, {
            from: prev.pipelineStage,
            to: patch.pipelineStage,
          });
        } else {
          const preview = buildNext(prev);
          const wasArchived = isArchived(prev);
          const nowArchived = isArchived(preview);
          if (!wasArchived && nowArchived) {
            logPerson("updated", id, `Archived ${prev.name}`);
          } else if (wasArchived && !nowArchived) {
            logPerson("updated", id, `Restored ${prev.name}`);
          } else {
            const p1 = patch as unknown as Record<string, unknown>;
            const p0 = prev as unknown as Record<string, unknown>;
            const changedKeys = Object.keys(patch).filter((k) => p1[k] !== p0[k]);
            if (changedKeys.length) {
              logPerson("updated", id, `Edited ${changedKeys.join(", ")}`);
            }
          }
        }
        set({
          people: get().people.map((p) => (p.id === id ? buildNext(p) : p)),
        });
      },
      remove: (id) => {
        const r = rosterWithout(get().people, id);
        if (!r.removed) return null;
        set({ people: r.people });
        logPerson("deleted", id, `Removed ${r.removed.name}`);
        const heir = r.heirId ? r.people.find((p) => p.id === r.heirId) : undefined;
        for (const pid of r.moved) {
          logPerson(
            "updated",
            pid,
            heir
              ? `Moved under ${heir.name} (${r.removed.name} was removed)`
              : `Sponsor ${r.removed.name} was removed`,
          );
        }
        return r.heirId;
      },
      getById: (id) => get().people.find((p) => p.id === id),
      getByLosUid: (uid) => get().people.find((p) => p.losUid === uid),
      bulkAdd: (people) => set({ people: [...get().people, ...people] }),
      syncFromLos: (entries) => {
        const { people } = syncLosEntries(get().people, entries);
        if (people !== get().people) set({ people });
      },
    }),
    {
      name: storageKey("people"),
      storage: dataStorage(),
      partialize: (s) => ({ people: s.people }),
      version: SEED_VERSION,
      // Older saved data predates the relative-date seed: start fresh.
      migrate: () => ({ people: seedPeople() }) as unknown as PeopleState,
    },
  ),
);

export function missingRequiredFields(p: CrmPerson): string[] {
  const m: string[] = [];
  if (!p.name?.trim()) m.push("name");
  if (p.bizClass === "customer" || p.bizClass === "contact") {
    if (!p.ownerId && !p.sponsorId) m.push("owner");
    return m;
  }
  if (p.bizClass === "ibo" || p.bizClass === "apprentice") {
    if (!p.iboNumber?.trim()) m.push("iboNumber");
    if (!p.ltdNumber?.trim()) m.push("ltdNumber");
  }
  if (p.bizClass === "apprentice" && !p.businessStartDate) m.push("businessStartDate");
  return m;
}

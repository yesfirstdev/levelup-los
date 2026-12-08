/**
 * Your list and the customer pipeline on the client. In the browser-storage
 * demo the tables persist to localStorage key `<prefix>.customerPipeline`,
 * versioned with the CRM seed (resetDemo and SEED_VERSION bumps re-seed it);
 * with real accounts the store lives in memory only and is filled from the
 * database after sign-in (src/data/remote).
 *
 * Pages never import this: they use the hooks and mutations re-exported from
 * "@/data".
 */
import { storageKey } from "@/lib/brand";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { IS_SUPABASE } from "@/lib/config";
import { SEED_VERSION, seedPeople } from "@/data/seed";
import { dataStorage } from "@/stores/storage";
import { usePeopleStore } from "@/stores/peopleStore";
import { contactOwnerId } from "../access";
import { cardTasks } from "../cardTasks/store";
import { convertLegacyCards, saveConverted } from "../cardTasks/legacy";
import { chainOf, columnsFor } from "../pipeline/rules";
import type { BoardDef, PipelineColumn } from "../pipeline/types";
import { seedCustomerPipeline } from "./seed";
import { CUSTOMER_BOARD, type CustomerPipelineData } from "./types";

export const CUSTOMER_PIPELINE_STORAGE_KEY = storageKey("customerPipeline");
/** Bump when the stored shape changes (resets everyone's demo board). */
const SCHEMA_VERSION = 4; // 2: "New contacts" merged; 3: booked next steps/notes; 4: unified contacts (entries retired)

/** Every table, empty (real accounts start here). */
export function emptyCustomerPipeline(): CustomerPipelineData {
  return { steps: [], hides: [], cards: [], moves: [] };
}

/** Saved cards of the old shape were converted while loading: write them back at once. */
let convertedOnLoad = false;

type LegacyCustomerPipelineData = CustomerPipelineData & {
  entries?: { id: string; ownerId: string }[];
};

/**
 * Strip retired `entries` from legacy persisted state and convert any booked
 * next steps and notes on saved cards into cardTasks/cardNotes.
 */
export function upgradeCustomerPipeline(state: LegacyCustomerPipelineData): CustomerPipelineData {
  const people = usePeopleStore.getState().people;
  const owner = new Map<string, string>();
  for (const e of state.entries ?? []) {
    if (e.id && e.ownerId) owner.set(e.id, e.ownerId);
  }
  for (const p of people) {
    const o = contactOwnerId(p);
    if (o) owner.set(p.id, o);
  }
  const cache = new Map<string, PipelineColumn<string>[]>();
  const columnsOf = (id: string | undefined) => {
    const key = id ?? "";
    let c = cache.get(key);
    if (!c) {
      c = columnsFor(
        id ? chainOf(people, id) : [],
        state.steps ?? [],
        state.hides ?? [],
        CUSTOMER_BOARD as BoardDef<string>,
      );
      cache.set(key, c);
    }
    return c;
  };
  const conv = convertLegacyCards("customer", state.cards ?? [], (c) => c.entryId, {
    ownerOf: (id) => owner.get(id) ?? null,
    labelOf: (id, col) =>
      columnsOf(owner.get(id)).find((c) => c.id === col)?.label ??
      (state.steps ?? []).find((x) => x.id === col)?.label ??
      null,
    existing: cardTasks(),
  });
  saveConverted(conv);
  if (conv.found) convertedOnLoad = true;
  return {
    steps: state.steps ?? [],
    hides: state.hides ?? [],
    cards: conv.cards,
    moves: state.moves ?? [],
  };
}

function fresh(): CustomerPipelineData {
  return IS_SUPABASE ? emptyCustomerPipeline() : seedCustomerPipeline(seedPeople());
}

export const useCustomerPipelineStore = create<CustomerPipelineData>()(
  persist(fresh, {
    name: CUSTOMER_PIPELINE_STORAGE_KEY,
    storage: dataStorage(),
    version: SEED_VERSION * 100 + SCHEMA_VERSION,
    migrate: (saved, version) => {
      if (saved && Math.floor(version / 100) === SEED_VERSION) {
        return upgradeCustomerPipeline(saved as LegacyCustomerPipelineData);
      }
      return fresh();
    },
    merge: (saved, current) =>
      upgradeCustomerPipeline({ ...current, ...(saved as LegacyCustomerPipelineData) }),
  }),
);

// Persist writes only when the state changes: save the converted cards now, so a reload cannot
// convert them a second time.
if (convertedOnLoad) useCustomerPipelineStore.setState((s) => ({ ...s }));

/** Apply an immutable update. */
export function updateCustomerPipeline(
  fn: (s: CustomerPipelineData) => Partial<CustomerPipelineData>,
): void {
  useCustomerPipelineStore.setState((s) => fn(s));
}

/** Non-reactive snapshot (for mutations). */
export const customerPipeline = (): CustomerPipelineData => useCustomerPipelineStore.getState();

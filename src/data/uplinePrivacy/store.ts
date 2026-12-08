/**
 * Upline privacy settings store.
 *
 * In the browser-storage demo this persists to localStorage under
 * `<prefix>.uplinePrivacy` (auto-wiped by `resetDemo()` and SEED_VERSION bumps).
 * With real accounts it lives in memory and hydrates from `public.upline_privacy`
 * via `src/data/remote`.
 */
import { storageKey } from "@/lib/brand";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { SEED_VERSION } from "@/data/seed";
import { dataStorage } from "@/stores/storage";
import type { UplinePrivacyData } from "./types";

export const UPLINE_PRIVACY_STORAGE_KEY = storageKey("uplinePrivacy");
const SCHEMA_VERSION = 1;

export function emptyUplinePrivacy(): UplinePrivacyData {
  return { rows: [] };
}

export const useUplinePrivacyStore = create<UplinePrivacyData>()(
  persist(emptyUplinePrivacy, {
    name: UPLINE_PRIVACY_STORAGE_KEY,
    storage: dataStorage(),
    version: SEED_VERSION * 100 + SCHEMA_VERSION,
    migrate: () => emptyUplinePrivacy() as unknown as UplinePrivacyData,
  }),
);

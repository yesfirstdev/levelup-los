import { useMemo } from "react";
import { useSessionStore } from "@/stores/sessionStore";
import type { UplinePrivacyMap } from "../access";
import { privacyFor, toPrivacyMap } from "./rules";
import { useUplinePrivacyStore } from "./store";
import type { UplinePrivacy } from "./types";

/** Reactive map of `personId -> UplinePrivacy` for every saved row. */
export function useUplinePrivacyMap(): UplinePrivacyMap {
  const rows = useUplinePrivacyStore((s) => s.rows);
  return useMemo(() => toPrivacyMap(rows), [rows]);
}

/** Non-reactive privacy map for mutations and route loaders. */
export function getUplinePrivacyMap(): UplinePrivacyMap {
  return toPrivacyMap(useUplinePrivacyStore.getState().rows);
}

/** The signed-in user's effective upline privacy settings (defaults open when unset). */
export function useMyUplinePrivacy(): UplinePrivacy {
  const personId = useSessionStore((s) => s.user?.personId ?? "");
  const rows = useUplinePrivacyStore((s) => s.rows);
  return useMemo(() => privacyFor(rows, personId), [rows, personId]);
}

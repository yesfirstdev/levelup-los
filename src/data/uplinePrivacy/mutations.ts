import { getViewer } from "../session";
import { privacyFor } from "./rules";
import { useUplinePrivacyStore } from "./store";
import type { UplinePrivacy, UplinePrivacyPatch } from "./types";

/**
 * Update the signed-in user's own upline privacy settings.
 * Refuses unauthenticated callers and candidates (matching `upline_privacy` RLS).
 */
export function setMyUplinePrivacy(patch: UplinePrivacyPatch): UplinePrivacy | null {
  const viewer = getViewer();
  if (!viewer || viewer.role === "candidate") return null;
  const rows = useUplinePrivacyStore.getState().rows;
  const cur = privacyFor(rows, viewer.personId);
  const next: UplinePrivacy = {
    personId: viewer.personId,
    contactsAccess: patch.contactsAccess ?? cur.contactsAccess,
    salesAccess: patch.salesAccess ?? cur.salesAccess,
    recruitingAccess: patch.recruitingAccess ?? cur.recruitingAccess,
    updatedAt: new Date().toISOString(),
  };
  const exists = rows.some((r) => r.personId === viewer.personId);
  useUplinePrivacyStore.setState({
    rows: exists ? rows.map((r) => (r.personId === viewer.personId ? next : r)) : [...rows, next],
  });
  return next;
}

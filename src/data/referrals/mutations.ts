/**
 * Referrals: writes (re-exported from "@/data"). With real accounts the link
 * is a plain `people.referred_by` edit; the database checks that the referrer
 * is someone the writer can see.
 */
import { isContact, usePeopleStore } from "@/stores/peopleStore";
import { logPerson } from "@/stores/activityStore";
import { getViewer } from "../session";
import { canEditContactFor, getUplinePrivacyMap } from "../uplinePrivacy";
import { currentReferralIndex } from "./hooks";
import { referralError, referralWrites, type Ref, type ReferralLinks } from "./rules";

const now = () => new Date().toISOString();

function linksOf(id: string): ReferralLinks {
  const p = usePeopleStore.getState().people.find((x) => x.id === id);
  return { referredBy: p?.referredBy ?? null };
}

function writeLinks(id: string, links: ReferralLinks): void {
  const cur = linksOf(id);
  if (cur.referredBy === links.referredBy) return;
  // A plain edit, logged in words ("Updated who referred them" on the profile).
  usePeopleStore.setState((st) => ({
    people: st.people.map((p) =>
      p.id === id ? { ...p, referredBy: links.referredBy, lastUpdatedAt: now() } : p,
    ),
  }));
  logPerson("updated", id, "Edited who referred them");
}

export type ReferralResult = { ok: true; undo: () => void } | { ok: false; error: string };

/**
 * Record who referred a person/contact (`referrer` null: nobody).
 * Returns an undo.
 */
export function setReferredBy(target: Ref, referrer: Ref | null): ReferralResult {
  const viewer = getViewer();
  if (!viewer || viewer.role === "candidate")
    return { ok: false, error: "Referrals start when you register." };
  const index = currentReferralIndex();
  if (!index.contact(target)) return { ok: false, error: "That person isn't on your team." };
  const people = usePeopleStore.getState().people;
  const targetPerson = people.find((p) => p.id === target.id);
  if (
    targetPerson &&
    isContact(targetPerson) &&
    !canEditContactFor(viewer, targetPerson, getUplinePrivacyMap(), people)
  ) {
    return { ok: false, error: "This contact is view-only." };
  }
  if (referrer) {
    const err = referralError(index, target, referrer);
    if (err) return { ok: false, error: err };
  }
  const rows = index.rows(target).map((ref) => ({ ref, links: linksOf(ref.id) }));
  const writes = referralWrites(rows, referrer);
  const before = writes.map((w) => ({ id: w.ref.id, links: linksOf(w.ref.id) }));
  for (const w of writes) writeLinks(w.ref.id, w.links);
  return {
    ok: true,
    undo: () => {
      for (const b of before) writeLinks(b.id, b.links);
    },
  };
}

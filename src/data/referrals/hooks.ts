/**
 * Referrals: hooks (re-exported from "@/data"). Everything is limited to what
 * the viewer may see: their visible team and contacts. A referrer they can't
 * see isn't shown; archived contacts are excluded from choices and reminders.
 */
import { useMemo } from "react";
import { localDate } from "@/lib/dates";
import {
  effectiveBizClass,
  isArchived,
  isContact,
  usePeopleStore,
  type CrmPerson,
} from "@/stores/peopleStore";
import { contactOwnerId, type UplinePrivacyMap, type Viewer } from "../access";
import { getVisibleIdSet, useVisibleIds } from "../people";
import { useViewer } from "../session";
import { canSeeContactFor, canSeeRecruitingFor, useUplinePrivacyMap } from "../uplinePrivacy";
import { useCustomerPipelineStore } from "../customerPipeline/store";
import { usePipelineStore } from "../pipeline/store";
import type { PipelineCard } from "../pipeline/types";
import { REFERRAL_SOURCE } from "../pipeline/types";
import type { CustomerCard } from "../customerPipeline/types";
import { useDoNotContactIds } from "../customerPipeline/hooks";
import {
  referralIndex,
  referralReminders,
  type Ref,
  type ReferralContact,
  type ReferralIndex,
  type ReferralReminder,
  type ReferralSourceCard,
} from "./rules";

let cache: {
  people: CrmPerson[];
  ids: Set<string>;
  index: ReferralIndex;
} | null = null;

/** The index over what the viewer sees (computed once per change of the table). */
export function buildReferralIndex(people: CrmPerson[], ids: Set<string>): ReferralIndex {
  if (cache?.people === people && cache.ids === ids) return cache.index;
  const index = referralIndex(people.filter((p) => ids.has(p.id)));
  cache = { people, ids, index };
  return index;
}

/** Non-reactive: the index for the signed-in viewer (mutations). */
export function currentReferralIndex(): ReferralIndex {
  const people = usePeopleStore.getState().people;
  return buildReferralIndex(people, getVisibleIdSet());
}

/** Who referred whom, over everyone the viewer sees. */
export function useReferralIndex(): ReferralIndex {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  return useMemo(() => buildReferralIndex(people, ids), [people, ids]);
}

/** Who referred this person/contact (null: nobody the viewer can see). */
export function useReferrerOf(ref: Ref | null): ReferralContact | null {
  const index = useReferralIndex();
  const kind = ref?.kind;
  const id = ref?.id;
  return useMemo(() => (kind && id ? index.referrerOf({ kind, id }) : null), [index, kind, id]);
}

/** The people this contact referred, by name. */
export function useReferrals(ref: Ref | null): ReferralContact[] {
  const index = useReferralIndex();
  const kind = ref?.kind;
  const id = ref?.id;
  return useMemo(() => (kind && id ? index.referralsOf({ kind, id }) : []), [index, kind, id]);
}

/** Active non-archived cards in Referral source on both boards that the viewer sees. */
function sourceCards(
  people: CrmPerson[],
  ids: Set<string>,
  viewer: Viewer,
  privacy: UplinePrivacyMap,
  cards: PipelineCard[],
  customerCards: CustomerCard[],
): ReferralSourceCard[] {
  const byId = new Map(people.map((p) => [p.id, p]));
  const out: ReferralSourceCard[] = [];
  for (const c of cards) {
    if (c.column !== REFERRAL_SOURCE || !ids.has(c.personId)) continue;
    const p = byId.get(c.personId);
    if (!p || !isContact(p) || isArchived(p)) continue;
    if (!canSeeRecruitingFor(viewer, p, privacy, people)) continue;
    const owner = contactOwnerId(p);
    if (!owner) continue;
    out.push({
      board: "recruiting",
      cardId: p.id,
      ref: { kind: "person", id: p.id },
      name: p.name,
      ownerId: owner,
      column: c.column,
      enteredAt: c.enteredAt,
      dropped: !!c.droppedAt,
      personIds: [p.id],
    });
  }
  for (const c of customerCards) {
    if (c.column !== REFERRAL_SOURCE || !ids.has(c.entryId)) continue;
    const p = byId.get(c.entryId);
    if (!p || !isContact(p) || isArchived(p)) continue;
    if (!canSeeContactFor(viewer, p, privacy, people)) continue;
    const owner = contactOwnerId(p);
    if (!owner) continue;
    out.push({
      board: "customer",
      cardId: p.id,
      ref: { kind: "person", id: p.id },
      name: p.name,
      ownerId: owner,
      column: c.column,
      enteredAt: c.enteredAt,
      personIds: [p.id],
    });
  }
  return out;
}

export interface ReferrerChoice extends ReferralContact {
  /** In a Referral source column now (listed first). */
  source: boolean;
  /** Referral sources: their board ("Recruiting", "Customer pipeline"); others: "Contact", "Prospect", "IBO"… */
  hint: string;
}

const STAGE_HINT: Record<string, string> = {
  contact: "Contact",
  prospect: "Prospect",
  customer: "Customer",
  apprentice: "Apprentice",
  ibo: "IBO",
};

/**
 * Who can be picked as "Referred by": active referral sources on both boards
 * first, then every other active person the viewer sees (not the viewer themselves).
 */
export function useReferrerChoices(): ReferrerChoice[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const customerCards = useCustomerPipelineStore((s) => s.cards);
  const cards = usePipelineStore((s) => s.cards);
  const index = useReferralIndex();
  return useMemo(() => {
    if (!viewer) return [];
    const seen = new Set<string>();
    const out: ReferrerChoice[] = [];
    for (const s of sourceCards(people, ids, viewer, privacy, cards, customerCards)) {
      const c = index.contact(s.ref);
      if (!c || seen.has(c.ref.id)) continue;
      seen.add(c.ref.id);
      out.push({
        ...c,
        source: true,
        hint: s.board === "customer" ? "Customer pipeline" : "Recruiting",
      });
    }
    out.sort((a, b) => a.name.localeCompare(b.name));
    const rest: ReferrerChoice[] = [];
    for (const p of people) {
      if (!ids.has(p.id) || p.id === viewer.personId || isArchived(p)) continue;
      const c = index.contact({ kind: "person", id: p.id });
      if (!c || seen.has(c.ref.id)) continue;
      seen.add(c.ref.id);
      rest.push({ ...c, source: false, hint: STAGE_HINT[effectiveBizClass(p)] ?? "" });
    }
    rest.sort((a, b) => a.name.localeCompare(b.name));
    return [...out, ...rest];
  }, [people, ids, viewer, privacy, customerCards, cards, index]);
}

/**
 * Home's "Ask … for names": the viewer's own active referral sources (both boards)
 * with nobody referred after a week in the column; "Do not contact" & archived left out.
 */
export function useReferralReminders(): ReferralReminder[] {
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const customerCards = useCustomerPipelineStore((s) => s.cards);
  const cards = usePipelineStore((s) => s.cards);
  const index = useReferralIndex();
  const skip = useDoNotContactIds();
  const today = localDate();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate") return [];
    return referralReminders(
      sourceCards(people, ids, viewer, privacy, cards, customerCards),
      viewer.personId,
      today,
      (ref) => index.count(ref),
      skip,
    );
  }, [people, ids, viewer, privacy, customerCards, cards, index, skip, today]);
}

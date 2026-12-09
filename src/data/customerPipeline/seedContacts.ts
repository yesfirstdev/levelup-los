/**
 * Shared customer-pipeline contact definitions used by both `src/data/seed.ts`
 * (to populate unified `CrmPerson` contacts in `seedPeople()`) and
 * `src/data/customerPipeline/seed.ts` (to build cards, moves, and followups).
 *
 * Keeping these specs in a small standalone module prevents circular imports.
 */
import type { CrmPerson, ListTier } from "@/stores/peopleStore";
import type { ContactRating } from "../rating";
import { NOT_CONTACTED, NOT_INTERESTED, DO_NOT_CONTACT, NOT_NOW, REFERRAL_SOURCE } from "./types";

export const CUSTOMER_LEADER_ID = "1";

export const CUSTOMER_STEP_IDS = {
  sampled: "cs-sampled",
  meeting2: "cs-pm2",
  sampleBox: "cs-sbox",
} as const;

export type CustomerContactSpec = [
  name: string,
  howKnown: string | null,
  rating: ContactRating | null,
  listTier: ListTier,
  column: string,
  days: number,
  customerId?: string,
  next?: string,
  nextIn?: number,
  note?: string,
  revisitDays?: number,
  revisitNote?: string,
];

const nc = NOT_CONTACTED;
const nn = NOT_NOW;
const ni = NOT_INTERESTED;
const dnc = DO_NOT_CONTACT;
const { sampled, meeting2, sampleBox } = CUSTOMER_STEP_IDS;

/** Base customer-track contacts per owner (`personId`). */
export const CUSTOMER_LISTS: Record<string, CustomerContactSpec[]> = {
  "1": [
    ["Dana Lee", "Work friend", "warm", "B", nc, 20],
    ["Chris Moore", "Neighbor", null, "B", nc, 20],
    ["Alexis Rivera", "College", "warm", "A", nc, 18],
    ["Mia Parker", "Church", "hot", "A", nc, 15],
    ["Owen Hughes", "Gym", null, "B", nc, 15],
    ["Renee Castillo", "Kids' school", null, "B", nc, 12],
    ["Gabe Santos", "Old coworker", "cold", "B", nc, 12],
    ["Lucy Tran", "Book club", "warm", "B", nc, 9],
    ["Marcy Dale", "Cousin", "warm", "A", nc, 9],
    ["Frank Ibarra", "Neighbor", null, "B", nc, 6],
    ["Ivy Chen", "Yoga class", null, "C", nc, 6],
    ["Paul Okafor", "Barber", "cold", "B", nc, 3],
    [
      "Rosa Delmar",
      "Coffee shop",
      null,
      "C",
      "contact",
      2,
      undefined,
      sampled,
      3,
      "Text her first",
    ],
    ["Trent Walsh", "Farmers market", null, "C", "contact", 4],
    ["Nadia Bloom", "Kids' soccer", "warm", "B", "contact", 6],
    ["Ben Fordham", "Gym", null, "B", "contact", 4],
    ["Tia Adams", "Neighbor", null, "A", "contact", 5],
    ["Noah Grant", "Old coworker", null, "B", "contact", 8],
    ["Sasha Reid", "Church", "warm", "A", "contact", 10],
    [
      "Lena Ortega",
      "Tried XS Energy",
      "hot",
      "A",
      sampled,
      3,
      undefined,
      "first_meeting",
      0,
      "Loved the XS Energy",
    ],
    ["Carla Mendez", "Tried the skin care", null, "B", sampled, 6],
    ["Kim Brady", "Skin care chat", null, "B", "first_meeting", 1, undefined, meeting2, -1],
    ["Hal Porter", "Coffee chat", null, "C", "first_meeting", 7],
    ["Jay Holloway", "Wants a water filter", null, "B", meeting2, 6, undefined, "first_sale", 0],
    ["Grace Lin", "Old neighbor", null, "A", "first_sale", 7, "c1", "on_ditto", 6, "Offer Ditto"],
    ["Hannah Boyd", "Kids' school", null, "B", "first_sale", 12, "c3"],
    ["Omar Haddad", "Gym", null, "B", sampleBox, 5, "c4"],
    ["Peter Vargas", "Church", null, "A", "on_ditto", 4, "c2"],
    ["Sam Ruiz", "Gym", null, "C", ni, 15],
    ["Joe Kessler", "Neighbor", null, "B", ni, 30],
    ["Al Chen", "Old coworker", null, "C", dnc, 31],
  ],
  "2": [
    ["Becca Holm", "Pilates", "warm", "B", nc, 14],
    ["Raj Mehta", "College", null, "A", nc, 11],
    ["Tess Arnold", "Neighbor", null, "B", nc, 8],
    ["Elena Ruiz", "Work friend", "hot", "A", nc, 5],
    ["Quinn Avery", "Dog park", null, "C", "contact", 3],
    ["Gina Lowe", "Church", null, "A", "contact", 6],
    [
      "Martin Cole",
      "Old coworker",
      null,
      "B",
      sampled,
      4,
      undefined,
      "first_meeting",
      0,
      "Ask how it went",
    ],
    ["Lori Banks", "Book club", "warm", "B", "first_meeting", 3, undefined, "first_sale", 1],
    ["Wes Carver", "Gym", null, "B", "first_sale", 20, "c6", "on_ditto", -1],
    ["Julia Stern", "Book club", null, "A", "on_ditto", 41, "c5"],
    ["Ned Fry", "Gym", null, "C", ni, 22],
  ],
  "3": [
    ["Carmen Diaz", "Neighbor", "cold", "B", nc, 10],
    ["Hugo Brandt", "Gym", "warm", "B", nc, 7],
    ["Iris Kemp", "Church", null, "A", "contact", 5],
    ["Dana Pratt", "Neighbor", null, "A", "first_sale", 30, "c7"],
  ],
  "4": [
    ["Derrick Lane", "Barbershop", "warm", "B", nc, 9],
    ["Keisha Monroe", "College", "hot", "A", nc, 7],
    ["Tony Banks", "Cousin", null, "A", nc, 4],
    ["Lila Hart", "Coffee shop", null, "C", "contact", 2, undefined, sampled, 2, "Text Fri"],
    ["Andre Mills", "Gym", null, "B", "contact", 6],
    [
      "Fay Gordon",
      "Work friend",
      null,
      "B",
      sampled,
      5,
      undefined,
      "first_meeting",
      0,
      "Follow up on the sample",
    ],
    ["Kofi Mensah", "Cousin", null, "A", "on_ditto", 19, "c8"],
  ],
  "6": [
    ["Rita Moss", "Neighbor", null, "B", nc, 8],
    ["Glen Ward", "Gym", null, "B", "contact", 4],
    ["Opal Reyes", "Church", "warm", "A", "first_meeting", 2],
  ],
  "700": [
    ["Dana Lewis", "Work friend", "warm", "B", nc, 10],
    ["Chris Mora", "Neighbor", null, "B", nc, 10],
    ["Alex Romero", "College", null, "A", nc, 9],
    ["Mia Patel", "Church", "hot", "A", nc, 9],
    ["Jordan Kale", "Gym", null, "B", nc, 8],
    ["Sienna Fox", "Old coworker", null, "B", nc, 8],
    ["Marcus Vale", "Cousin", "warm", "A", nc, 7],
    ["Ruby Ng", "Book club", null, "B", nc, 7],
    ["Eli Shaw", "Neighbor", null, "B", nc, 6],
    ["Nora Quinn", "Kids' school", null, "B", nc, 6],
    ["Pete Lindgren", "Barber", "cold", "C", nc, 5],
    ["Zoe Hart", "Yoga class", "warm", "C", nc, 5],
    ["Rosa Delgadillo", "Coffee shop", null, "C", "contact", 2, undefined, sampled, 3, "Text Fri"],
    ["Benny Cruz", "Farmers market", null, "C", "contact", 3],
    ["Lucia Gomez", "Dog park", null, "C", "contact", 4],
    ["Ben Forde", "Gym", null, "B", "contact", 4],
    ["Tia Andrews", "Neighbor", null, "A", "contact", 5],
    ["Lena Orr", "Tried XS Energy", "hot", "A", sampled, 3, undefined, "first_meeting", 0],
    ["Kim Bray", "Skin care chat", null, "B", "first_meeting", 1, undefined, "first_sale", -1],
    ["Lena Duarte", "Coworker", null, "A", "first_sale", 7, "c11", "on_ditto", 7, "Offer Ditto"],
    ["Sam Rios", "Gym", null, "C", ni, 6],
  ],
};

/** Referral sources, referred contacts, and demo "Not now" revisit contacts appended after CUSTOMER_LISTS. */
export const REFERRAL_CUSTOMER_LISTS: Record<string, CustomerContactSpec[]> = {
  "1": [
    ["Wendy Shaw", "Old neighbor", null, "A", REFERRAL_SOURCE, 12],
    ["Kara Bloom", "Wendy's sister", "warm", "B", nc, 6],
    ["Leo Martin", "Wendy's coworker", null, "C", "contact", 3],
    ["Joy Alvarez", "Nina's cousin", null, "C", nc, 4],
    [
      "Toby Vance",
      "College",
      "warm",
      "A",
      nn,
      50,
      undefined,
      undefined,
      undefined,
      undefined,
      -5,
      "Started new job — follow up in a month",
    ],
    [
      "Nina Cho",
      "Yoga studio",
      "hot",
      "C",
      nn,
      12,
      undefined,
      undefined,
      undefined,
      undefined,
      45,
      "Back after holiday travel",
    ],
  ],
  "4": [
    ["Ray Dunn", "Barbershop", null, "A", REFERRAL_SOURCE, 9],
    [
      "Devon Park",
      "Coworker",
      "warm",
      "B",
      nn,
      35,
      undefined,
      undefined,
      undefined,
      undefined,
      -3,
      "Budget opens up this month",
    ],
  ],
};

export const CUSTOMER_REFERRED_BY: Record<string, string> = {
  "Kara Bloom": "Wendy Shaw",
  "Leo Martin": "Wendy Shaw",
  "Joy Alvarez": "person:570",
};

export const CUSTOMER_ADDED_BY: Record<string, string> = {
  "Alex Romero": "4",
  "Marcy Dale": "2",
};

export interface FlattenedCustomerSpec {
  id: string;
  ownerId: string;
  spec: CustomerContactSpec;
  indexInOwner: number;
  isReferralSection: boolean;
}

/** Stable flattened list of all customer-track contact specs, resolving unified IDs. */
export function flattenedCustomerSpecs(): FlattenedCustomerSpec[] {
  const out: FlattenedCustomerSpec[] = [];
  for (const [ownerId, specs] of Object.entries(CUSTOMER_LISTS)) {
    specs.forEach((spec, i) => {
      const customerId = spec[6];
      const id = customerId ?? `le-${ownerId}-${i + 1}`;
      out.push({ id, ownerId, spec, indexInOwner: i, isReferralSection: false });
    });
  }
  for (const [ownerId, specs] of Object.entries(REFERRAL_CUSTOMER_LISTS)) {
    const start = CUSTOMER_LISTS[ownerId]?.length ?? 0;
    specs.forEach((spec, i) => {
      const customerId = spec[6];
      const idx = start + i;
      const id = customerId ?? `le-${ownerId}-${idx + 1}`;
      out.push({ id, ownerId, spec, indexInOwner: idx, isReferralSection: true });
    });
  }
  return out;
}

/** Lookup unified contact metadata for customers `c1`..`c11` or generate `bizClass: 'contact'` people rows. */
export function buildUnifiedCustomerContacts(
  existingPeople: CrmPerson[],
  agoFn: (days: number) => string,
): { patches: Map<string, Partial<CrmPerson>>; added: CrmPerson[] } {
  const byId = new Map(existingPeople.map((p) => [p.id, p]));
  const flat = flattenedCustomerSpecs();
  const idByOwnerName = new Map<string, string>();
  for (const item of flat) {
    idByOwnerName.set(`${item.ownerId}:${item.spec[0]}`, item.id);
  }
  const patches = new Map<string, Partial<CrmPerson>>();
  const added: CrmPerson[] = [];

  for (const item of flat) {
    if (!byId.has(item.ownerId)) continue;
    const [name, howKnown, rating, listTier, , days, customerId] = item.spec;
    const refSpec = CUSTOMER_REFERRED_BY[name];
    let referredBy: string | null | undefined;
    if (refSpec?.startsWith("person:")) {
      const rid = refSpec.slice("person:".length);
      if (byId.has(rid)) referredBy = rid;
    } else if (refSpec) {
      const rid = idByOwnerName.get(`${item.ownerId}:${refSpec}`);
      if (rid) referredBy = rid;
    }
    const addedBy = CUSTOMER_ADDED_BY[name] ?? item.ownerId;

    if (customerId && byId.has(customerId)) {
      patches.set(customerId, {
        sponsorId: item.ownerId,
        listTier,
        ...(rating ? { rating } : {}),
        ...(howKnown ? { howKnown } : {}),
        addedBy,
        ...(referredBy ? { referredBy } : {}),
      });
    } else if (!byId.has(item.id)) {
      const n = item.indexInOwner;
      added.push({
        id: item.id,
        name,
        bizClass: "contact",
        ownerId: item.ownerId,
        sponsorId: item.ownerId,
        listTier,
        ...(rating ? { rating } : {}),
        ...(howKnown ? { howKnown } : {}),
        phone:
          (item.indexInOwner * 17 + Number(item.ownerId)) % 5 !== 0
            ? `555-01${String(10 + ((n * 7) % 90)).padStart(2, "0")}`
            : undefined,
        addedBy,
        joinedDate: agoFn(days + 2),
        ...(referredBy ? { referredBy } : {}),
      });
    }
  }
  return { patches, added };
}

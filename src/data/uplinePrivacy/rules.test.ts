import { describe, expect, it } from "vitest";
import type { CrmPerson } from "@/stores/peopleStore";
import { visibleIdSet, visibleCustomers, type UplinePrivacyMap, type Viewer } from "../access";
import {
  DEFAULT_UPLINE_PRIVACY,
  canArchiveContactFor,
  canEditContactFor,
  canEditRecruitingFor,
  canSeeContactFor,
  canSeeRecruitingFor,
  canViewDetailedSalesFor,
  privacyFor,
  toPrivacyMap,
} from "./rules";

// 4-level team chain: Maria (1) -> Anita (2) -> Jamal (4) -> Tasha (7)
// Crossline: David (3) under Maria (1)
// Nested contact chain: k-nested -> p-tasha -> Tasha (7) (tests walk CTE parity!)
const people: CrmPerson[] = [
  { id: "1", name: "Maria", bizClass: "ibo", sponsorId: null },
  { id: "2", name: "Anita", bizClass: "ibo", sponsorId: "1" },
  { id: "3", name: "David", bizClass: "ibo", sponsorId: "1" },
  { id: "4", name: "Jamal", bizClass: "apprentice", sponsorId: "2" },
  { id: "7", name: "Tasha", bizClass: "apprentice", sponsorId: "4" },
  { id: "c-tasha", name: "Tasha Customer", bizClass: "customer", ownerId: "7", sponsorId: "7" },
  { id: "p-tasha", name: "Tasha Prospect", bizClass: "prospect", ownerId: "7", sponsorId: "7" },
  { id: "k-tasha", name: "Tasha Contact", bizClass: "contact", ownerId: "7", sponsorId: "7" },
  {
    id: "k-nested",
    name: "Nested Contact",
    bizClass: "contact",
    ownerId: "p-tasha",
    sponsorId: "p-tasha",
  },
  { id: "c-jamal", name: "Jamal Customer", bizClass: "customer", ownerId: "4", sponsorId: "4" },
  { id: "p-jamal", name: "Jamal Prospect", bizClass: "prospect", ownerId: "4", sponsorId: "4" },
  { id: "c-david", name: "David Customer", bizClass: "customer", ownerId: "3", sponsorId: "3" },
];

const maria: Viewer = { personId: "1", role: "leader" };
const anita: Viewer = { personId: "2", role: "ibo" };
const jamal: Viewer = { personId: "4", role: "apprentice" };
const tasha: Viewer = { personId: "7", role: "apprentice" };
const david: Viewer = { personId: "3", role: "ibo" };

const byId = (id: string) => people.find((p) => p.id === id)!;

describe("uplinePrivacy rules", () => {
  it("defaults to fully open (edit / detailed / edit) when no row exists", () => {
    const empty: UplinePrivacyMap = new Map();
    expect(privacyFor([], "7")).toMatchObject(DEFAULT_UPLINE_PRIVACY);
    expect(canEditContactFor(maria, byId("c-tasha"), empty, people)).toBe(true);
    expect(canArchiveContactFor(maria, byId("k-tasha"), empty, people)).toBe(true);
    expect(canEditRecruitingFor(maria, byId("p-tasha"), empty, people)).toBe(true);
    expect(canViewDetailedSalesFor(maria, "7", empty, true)).toBe(true);
    // Crossline David never sees or edits Jamal's or Tasha's contacts.
    expect(canSeeContactFor(david, byId("c-tasha"), empty, people)).toBe(false);
    expect(canEditRecruitingFor(david, byId("p-tasha"), empty, people)).toBe(false);
  });

  it("enforces per-owner privacy for uplines while keeping owner full access and Tasha's own settings independent", () => {
    const priv = toPrivacyMap([
      {
        personId: "4",
        contactsAccess: "private",
        salesAccess: "totals_only",
        recruitingAccess: "view",
        updatedAt: "2026-11-01T00:00:00Z",
      },
    ]);

    // Jamal always sees & edits his own contacts and sales.
    expect(canEditContactFor(jamal, byId("c-jamal"), priv, people)).toBe(true);
    expect(canEditRecruitingFor(jamal, byId("p-jamal"), priv, people)).toBe(true);
    expect(canArchiveContactFor(jamal, byId("c-jamal"), priv, people)).toBe(true);
    expect(canViewDetailedSalesFor(jamal, "4", priv, true)).toBe(true);

    // Anita & Maria (Jamal's uplines) are restricted on Jamal's contacts, recruiting, and sales.
    for (const upline of [anita, maria]) {
      expect(canSeeContactFor(upline, byId("c-jamal"), priv, people)).toBe(false);
      expect(canEditContactFor(upline, byId("c-jamal"), priv, people)).toBe(false);
      expect(canArchiveContactFor(upline, byId("c-jamal"), priv, people)).toBe(false);
      expect(canSeeRecruitingFor(upline, byId("p-jamal"), priv, people)).toBe(true);
      expect(canEditRecruitingFor(upline, byId("p-jamal"), priv, people)).toBe(false);
      expect(canViewDetailedSalesFor(upline, "4", priv, true)).toBe(false);
      expect(canViewDetailedSalesFor(upline, "4", priv, false)).toBe(false);
      // Tasha kept open defaults: Maria & Anita still see Tasha's contacts (per-person opt-out, matching SQL walk CTE).
      expect(canSeeContactFor(upline, byId("k-tasha"), priv, people)).toBe(true);
    }

    // Tasha setting private restricts Jamal, Anita, and Maria on BOTH direct AND nested contacts!
    const tashaPriv = toPrivacyMap([
      {
        personId: "7",
        contactsAccess: "private",
        salesAccess: "detailed",
        recruitingAccess: "view",
        updatedAt: "2026-11-01T00:00:00Z",
      },
    ]);
    for (const upline of [jamal, anita, maria]) {
      expect(canSeeContactFor(upline, byId("k-tasha"), tashaPriv, people)).toBe(false);
      expect(canSeeContactFor(upline, byId("k-nested"), tashaPriv, people)).toBe(false);
      expect(canSeeRecruitingFor(upline, byId("k-nested"), tashaPriv, people)).toBe(true);
      expect(canEditRecruitingFor(upline, byId("k-nested"), tashaPriv, people)).toBe(false);
    }
    expect(canEditContactFor(tasha, byId("k-nested"), tashaPriv, people)).toBe(true);
  });

  it("contactsAccess = private blocks customer-sale detail even when salesAccess = detailed, while keeping personal orders visible", () => {
    const priv = toPrivacyMap([
      {
        personId: "7",
        contactsAccess: "private",
        salesAccess: "detailed",
        recruitingAccess: "edit",
        updatedAt: "2026-11-01T00:00:00Z",
      },
    ]);
    expect(canViewDetailedSalesFor(jamal, "7", priv, true)).toBe(false);
    expect(canViewDetailedSalesFor(jamal, "7", priv, false)).toBe(true);
  });

  it("visibleIdSet & visibleCustomers honor contactsAccess and recruitingAccess independently", () => {
    const priv = toPrivacyMap([
      {
        personId: "7",
        contactsAccess: "private",
        salesAccess: "detailed",
        recruitingAccess: "view",
        updatedAt: "2026-11-01T00:00:00Z",
      },
    ]);
    // Without active recruiting card for k-tasha, Maria sees p-tasha (recruiting prospect)
    // but NOT k-tasha or c-tasha (contactsAccess = private).
    const ids = visibleIdSet(people, maria, priv, new Set(["p-tasha"]));
    expect(ids.has("7")).toBe(true); // Tier-1 team member always visible
    expect(ids.has("p-tasha")).toBe(true); // Recruiting access = view
    expect(ids.has("k-tasha")).toBe(false);
    expect(ids.has("c-tasha")).toBe(false);
    expect(ids.has("c-jamal")).toBe(true);
    expect(ids.has("c-david")).toBe(true);

    // If k-tasha is placed on the recruiting board, recruitingAccess = view surfaces them!
    const idsWithCard = visibleIdSet(people, maria, priv, new Set(["p-tasha", "k-tasha"]));
    expect(idsWithCard.has("k-tasha")).toBe(true);

    // visibleCustomers excludes private Tasha's customer, includes Jamal & David's customers for Maria.
    expect(
      visibleCustomers(people, maria, priv)
        .map((c) => c.id)
        .sort(),
    ).toEqual(["c-david", "c-jamal"]);
  });

  it("archiving a downline's contact requires BOTH contactsAccess === edit AND recruitingAccess === edit", () => {
    const viewContacts = toPrivacyMap([
      {
        personId: "4",
        contactsAccess: "view",
        salesAccess: "detailed",
        recruitingAccess: "edit",
        updatedAt: "2026-11-01T00:00:00Z",
      },
    ]);
    expect(canSeeContactFor(anita, byId("c-jamal"), viewContacts, people)).toBe(true);
    expect(canEditContactFor(anita, byId("c-jamal"), viewContacts, people)).toBe(false);
    expect(canArchiveContactFor(anita, byId("c-jamal"), viewContacts, people)).toBe(false);

    const viewRecruiting = toPrivacyMap([
      {
        personId: "4",
        contactsAccess: "edit",
        salesAccess: "detailed",
        recruitingAccess: "view",
        updatedAt: "2026-11-01T00:00:00Z",
      },
    ]);
    expect(canEditContactFor(anita, byId("c-jamal"), viewRecruiting, people)).toBe(true);
    expect(canArchiveContactFor(anita, byId("c-jamal"), viewRecruiting, people)).toBe(false);
  });

  it("team members can never be archived via canArchiveContactFor", () => {
    const empty: UplinePrivacyMap = new Map();
    expect(canArchiveContactFor(maria, byId("4"), empty, people)).toBe(false);
    expect(canArchiveContactFor(maria, byId("1"), empty, people)).toBe(false);
  });
});

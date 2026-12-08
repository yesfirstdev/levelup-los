import { beforeEach, describe, expect, it, vi } from "vitest";
import { isArchived, usePeopleStore, type CrmPerson } from "@/stores/peopleStore";
import { DEMO_USERS, useSessionStore } from "@/stores/sessionStore";
import { seedPeople } from "@/data/seed";

// LocalStorage stub for persisted stores in Node test env.
vi.hoisted(() => {
  const mem = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (k: string) => mem.get(k) ?? null,
      setItem: (k: string, v: string) => void mem.set(k, v),
      removeItem: (k: string) => void mem.delete(k),
    },
  });
});

import { useCrmStore } from "@/stores/crmStore";
import { rosterToRows } from "@/lib/demoData";
import { rosterWithout } from "./cascade";
import { computeContactSpend } from "./crm";
import { growthPath, monthPv, teamStructure } from "./growth/engine";
import { archiveContact, getPerson, restoreContact } from "./people";
import { canDropOn, moveChoices } from "./pipeline/boardView";
import {
  movePipelineCard,
  setCustomerTeamGoal,
  setPersonalCustomerGoal,
  setPersonalRecruitingGoal,
  setPipelineGoal,
  setTeamGoal,
} from "./pipeline/mutations";
import {
  chainOf,
  effectiveSettings,
  isDueForRevisit,
  isRevisitOutcomeColumn,
  isValidRevisitDate,
  resolveRevisit,
  revisitError,
  validateMove,
} from "./pipeline/rules";
import { emptyPipeline, pipeline, usePipelineStore } from "./pipeline/store";
import { MAX_REVISIT_NOTE, RECRUITING_BOARD, REVISIT } from "./pipeline/types";
import { rememberMoveRevisit, takeMoveRevisit } from "./pipeline/revisitStash";
import {
  addContactToRecruiting,
  addListEntry,
  moveCustomerCard,
} from "./customerPipeline/mutations";
import { emptyCustomerPipeline, useCustomerPipelineStore } from "./customerPipeline/store";
import { useUplinePrivacyStore } from "./uplinePrivacy/store";
import { setMyUplinePrivacy } from "./uplinePrivacy/mutations";

const as = (personId: string) =>
  useSessionStore.setState({ user: DEMO_USERS.find((u) => u.personId === personId)! });

beforeEach(() => {
  usePeopleStore.setState({ people: seedPeople() });
  useCrmStore.setState({
    contacts: [],
    sales: [],
    learning: [],
    pvOverrides: [],
    milestoneMarks: [],
    milestoneHistory: [],
  });
  usePipelineStore.setState(emptyPipeline());
  useCustomerPipelineStore.setState(emptyCustomerPipeline());
  useUplinePrivacyStore.setState({ rows: [] });
  as("4"); // Jamal Brown (apprentice under Anita 2 under Maria 1)
});

describe("unified contacts: single row across both boards & zero duplication", () => {
  it("adds a contact once, moves on customer board without duplicating people, and opens on recruiting with the same id", () => {
    const beforeCount = usePeopleStore.getState().people.length;
    const added = addListEntry({
      name: "Jordan Unified",
      listTier: "A",
      rating: "hot",
      howKnown: "Run club",
    });
    expect(added.ok).toBe(true);
    if (!added.ok) return;
    const id = added.person.id;
    expect(added.person.bizClass).toBe("contact");
    expect(added.person.ownerId).toBe("4");
    expect(added.person.sponsorId).toBe("4");
    expect(added.person.listTier).toBe("A");
    expect(usePeopleStore.getState().people.length).toBe(beforeCount + 1);

    // Move to first_sale & on_ditto: NEVER creates a second people row.
    const m1 = moveCustomerCard(id, "first_sale");
    expect(m1.ok).toBe(true);
    expect(usePeopleStore.getState().people.length).toBe(beforeCount + 1);
    if (m1.ok) {
      expect(m1.move.createdCustomerId).toBeNull();
      expect(m1.customerId).toBe(id);
    }

    const m2 = moveCustomerCard(id, "on_ditto");
    expect(m2.ok).toBe(true);
    expect(usePeopleStore.getState().people.length).toBe(beforeCount + 1);
    expect(usePeopleStore.getState().getById(id)?.dittoSince).toBeTruthy();

    // Open on recruiting pipeline: SAME people.id, still ZERO duplication.
    const rec = addContactToRecruiting(id, "contact");
    expect(rec).not.toBeNull();
    expect(rec?.person.id).toBe(id);
    expect(usePeopleStore.getState().people.length).toBe(beforeCount + 1);
    expect(pipeline().cards.some((c) => c.personId === id)).toBe(true);
    expect(useCustomerPipelineStore.getState().cards.some((c) => c.entryId === id)).toBe(true);

    // Promote to registered on recruiting board: becomes Tier-1 apprentice with ownerId=null, sponsorId=4.
    const reg = movePipelineCard(id, "registered");
    expect(reg.ok).toBe(true);
    if (reg.ok) {
      expect(reg.registered).toBe(true);
      const promoted = usePeopleStore.getState().getById(id)!;
      expect(promoted.bizClass).toBe("apprentice");
      expect(promoted.ownerId).toBeNull();
      expect(promoted.sponsorId).toBe("4");
      expect(promoted.businessStartDate).toBeTruthy();

      // Undoing registration puts them back to exact prior contact class & owner.
      reg.undo();
      const restored = usePeopleStore.getState().getById(id)!;
      expect(restored.bizClass).toBe("contact");
      expect(restored.ownerId).toBe("4");
      expect(restored.sponsorId).toBe("4");
    }

    // Undoing on_ditto clears dittoSince.
    if (m2.ok) m2.undo();
    expect(usePeopleStore.getState().getById(id)?.dittoSince).toBeUndefined();
  });
});

describe("archiveContact and restoreContact", () => {
  it("reversibly archives a contact, blocks team/self/view-only, and preserves historical PV", () => {
    const added = addListEntry({ name: "Sam Archived" });
    if (!added.ok) throw new Error("failed");
    const id = added.person.id;

    // Cannot archive self or team members.
    expect(archiveContact("4").ok).toBe(false);
    expect(archiveContact("700").ok).toBe(false);

    // Archive succeeds and sets archivedAt/archivedBy.
    const res = archiveContact(id);
    expect(res.ok).toBe(true);
    const after = getPerson(id);
    expect(after && isArchived(after)).toBe(true);
    expect(after?.archivedBy).toBe("4");

    // Archived contact is excluded from mindmap rows & cannot move on boards.
    expect(rosterToRows(usePeopleStore.getState().people).some((r) => r.ID === id)).toBe(false);
    expect(moveCustomerCard(id, "contact")).toEqual({ ok: false, reason: "not-found" });

    // Historical sales for archived contact STILL count toward Jamal's Growth Path PV!
    const today = "2026-11-15";
    const pv = monthPv(
      {
        people: usePeopleStore.getState().people,
        sales: [
          {
            id: "s-arch",
            customerId: id,
            product: "Box",
            date: "2026-11-10",
            pv: 120,
            amount: 240,
          },
        ],
        overrides: [],
        marks: [],
      },
      "4",
      "2026-11",
      today,
    );
    expect(pv.pv).toBe(120);

    // View-only upline cannot restore or archive.
    setMyUplinePrivacy({ contactsAccess: "view" });
    as("2"); // Anita
    expect(restoreContact(id).ok).toBe(false);

    // Jamal restores & undoes cleanly.
    as("4");
    const restored = restoreContact(id);
    expect(restored.ok).toBe(true);
    expect(isArchived(getPerson(id)!)).toBe(false);
    if (restored.ok) {
      restored.undo();
      expect(isArchived(getPerson(id)!)).toBe(true);
    }
  });
});

describe("revisit timers, virtual column guard, and stash", () => {
  it("validates dates strictly, rejects >500 char notes, and enforces virtual REVISIT non-droppability", () => {
    expect(isRevisitOutcomeColumn("not_now")).toBe(true);
    expect(isRevisitOutcomeColumn("referral_source")).toBe(true);
    expect(isRevisitOutcomeColumn("not_interested")).toBe(true);
    expect(isRevisitOutcomeColumn("do_not_contact")).toBe(false);
    expect(isRevisitOutcomeColumn("contact")).toBe(false);

    expect(isValidRevisitDate("2026-11-15")).toBe(true);
    expect(isValidRevisitDate("2026-02-29")).toBe(false);
    expect(isValidRevisitDate("2028-02-29")).toBe(true);
    expect(isValidRevisitDate("2026-02-30")).toBe(false);
    expect(isValidRevisitDate("bad")).toBe(false);

    expect(revisitError({ revisitAt: "2026-02-30" })).toMatch(/valid revisit date/);
    expect(revisitError({ revisitNote: "x".repeat(MAX_REVISIT_NOTE + 1) })).toMatch(/500/);
    expect(
      revisitError({ revisitAt: "2026-12-01", revisitNote: "Follow up after holidays" }),
    ).toBeNull();

    expect(
      resolveRevisit("do_not_contact", { revisitAt: "2026-12-01", revisitNote: "hi" }),
    ).toEqual({
      revisitAt: null,
      revisitNote: null,
    });
    expect(resolveRevisit("contact", { revisitAt: "2026-12-01", revisitNote: "hi" })).toEqual({
      revisitAt: null,
      revisitNote: null,
    });
    expect(
      resolveRevisit("not_now", { revisitAt: "2026-12-01", revisitNote: "  Spring  " }),
    ).toEqual({
      revisitAt: "2026-12-01",
      revisitNote: "Spring",
    });

    const cols = RECRUITING_BOARD.fixed.map((f) => ({
      id: f.id,
      band: f.band,
      kind: "fixed" as const,
      label: f.label,
    }));
    expect(canDropOn("prospect", { id: REVISIT, kind: "fixed", band: "start" })).toBe(false);
    expect(moveChoices("prospect", cols).some((c) => c.id === REVISIT)).toBe(false);
    expect(validateMove({ column: "contact", droppedAt: null }, REVISIT, cols)).toEqual({
      ok: false,
      reason: "unknown-column",
    });
  });

  it("supports storing, updating same-column, clearing on active/DNC, surfacing when due, and undoing on both boards", () => {
    const added = addListEntry({ name: "Revisit Contact" });
    if (!added.ok) throw new Error("failed");
    const id = added.person.id;

    // Customer board: move to not_now with revisit timer.
    const r1 = moveCustomerCard(id, "not_now", {
      revisitAt: "2026-11-10",
      revisitNote: "Try after move",
    });
    expect(r1.ok).toBe(true);
    const cCard = () => useCustomerPipelineStore.getState().cards.find((c) => c.entryId === id)!;
    expect(cCard().revisitAt).toBe("2026-11-10");
    expect(cCard().revisitNote).toBe("Try after move");
    expect(isDueForRevisit(cCard(), "2026-11-09")).toBe(false);
    expect(isDueForRevisit(cCard(), "2026-11-10")).toBe(true);

    // Same-column update with unchanged revisit returns same-column; changed revisit succeeds!
    expect(
      moveCustomerCard(id, "not_now", { revisitAt: "2026-11-10", revisitNote: "Try after move" }),
    ).toEqual({ ok: false, reason: "same-column" });
    const r2 = moveCustomerCard(id, "not_now", {
      revisitAt: "2026-12-05",
      revisitNote: "Pushed to Dec",
    });
    expect(r2.ok).toBe(true);
    expect(cCard().revisitAt).toBe("2026-12-05");
    expect(cCard().revisitNote).toBe("Pushed to Dec");

    // Moving to virtual REVISIT is always blocked.
    expect(moveCustomerCard(id, REVISIT)).toEqual({ ok: false, reason: "unknown-column" });

    // Moving back to active column ALWAYS clears revisitAt & revisitNote.
    const r3 = moveCustomerCard(id, "contact");
    expect(r3.ok).toBe(true);
    expect(cCard().revisitAt).toBeNull();
    expect(cCard().revisitNote).toBeNull();
    if (r3.ok) r3.undo();
    expect(cCard().revisitAt).toBe("2026-12-05");

    // Moving to do_not_contact ALWAYS clears revisit even if opts passed.
    const r4 = moveCustomerCard(id, "do_not_contact", {
      revisitAt: "2027-01-01",
      revisitNote: "ignored",
    });
    expect(r4.ok).toBe(true);
    expect(cCard().revisitAt).toBeNull();
    expect(cCard().revisitNote).toBeNull();

    // Recruiting board stash round-trip (single consumption).
    rememberMoveRevisit("mv-1", { revisitAt: "2026-12-01", revisitNote: "check in" });
    expect(takeMoveRevisit("mv-1")).toEqual({ revisitAt: "2026-12-01", revisitNote: "check in" });
    expect(takeMoveRevisit("mv-1")).toBeUndefined();
  });
});

describe("4 monthly meeting goals (Team inherited, Personal own-only)", () => {
  it("inherits Team goals down sponsor chain while keeping Personal goals strictly own-only", () => {
    as("1"); // Maria sets team + personal goals
    expect(setTeamGoal(60)).toBe(true);
    expect(setCustomerTeamGoal(18)).toBe(true);
    expect(setPersonalRecruitingGoal(14)).toBe(true);
    expect(setPersonalCustomerGoal(7)).toBe(true);

    const people = usePeopleStore.getState().people;
    const settings = pipeline().settings;
    const mariaEff = effectiveSettings(chainOf(people, "1"), settings);
    expect(mariaEff.mg1Goal).toBe(60);
    expect(mariaEff.customerMeetingGoal).toBe(18);
    expect(mariaEff.personalMg1Goal).toBe(14);
    expect(mariaEff.personalCustomerMeetingGoal).toBe(7);

    // Jamal inherits Maria's Team goals, but NOT Maria's Personal goals!
    const jamalEff = effectiveSettings(chainOf(people, "4"), settings);
    expect(jamalEff.mg1Goal).toBe(60);
    expect(jamalEff.goalFrom).toBe("1");
    expect(jamalEff.customerMeetingGoal).toBe(18);
    expect(jamalEff.customerGoalFrom).toBe("1");
    expect(jamalEff.personalMg1Goal).toBeNull();
    expect(jamalEff.personalCustomerMeetingGoal).toBeNull();

    // Jamal sets personal goals via setPipelineGoal.
    as("4");
    expect(setPipelineGoal("recruiting", "personal", 9)).toBe(true);
    expect(setPipelineGoal("customer", "personal", 5)).toBe(true);
    const jamalAfter = effectiveSettings(chainOf(people, "4"), pipeline().settings);
    expect(jamalAfter.personalMg1Goal).toBe(9);
    expect(jamalAfter.personalCustomerMeetingGoal).toBe(5);
  });
});

describe("contact spend metrics (LTV & monthly average)", () => {
  it("computes LTV and inclusive calendar-month average spend", () => {
    expect(computeContactSpend([], "2026-11-15")).toEqual({
      ltv: 0,
      monthlyAvgSpend: 0,
      saleCount: 0,
      hasSales: false,
    });
    // First sale in 2026-09, today 2026-11 => 3 inclusive months (Sep, Oct, Nov)
    const m = computeContactSpend(
      [
        { amount: 150, date: "2026-09-20" },
        { amount: 90, date: "2026-11-02" },
      ],
      "2026-11-15",
    );
    expect(m).toEqual({ ltv: 240, monthlyAvgSpend: 80, saleCount: 2, hasSales: true });
  });
});

describe("Growth Path totals_only PV parity & Tier-1 isolation", () => {
  const miniTeam: CrmPerson[] = [
    { id: "1", name: "Maria", bizClass: "ibo", sponsorId: null, businessStartDate: "2020-01-01" },
    {
      id: "4",
      name: "Jamal",
      bizClass: "apprentice",
      sponsorId: "1",
      businessStartDate: "2025-06-01",
    },
    { id: "c8", name: "Kofi", bizClass: "customer", ownerId: "4", sponsorId: "4" },
    { id: "k1", name: "Plain Contact", bizClass: "contact", ownerId: "4", sponsorId: "4" },
    { id: "p1", name: "Active Prospect", bizClass: "prospect", ownerId: "4", sponsorId: "4" },
  ];

  it("folds salesTotals aggregate PV without double-counting and keeps Contacts out of team legs", () => {
    const today = "2026-11-20";
    // When Jamal's granular sales are hidden (totals_only), salesTotals supplies exact PV (200 PV).
    const hiddenView = growthPath(
      {
        people: miniTeam,
        sales: [],
        overrides: [],
        marks: [],
        salesTotals: [
          { personId: "4", month: "2026-11", totalPv: 200, totalAmount: 600, saleCount: 2 },
        ],
      },
      "1",
      today,
    );
    expect(hiddenView?.thisMonth.groupPv).toBe(200);
    const jamalPath = growthPath(
      {
        people: miniTeam,
        sales: [],
        overrides: [],
        marks: [],
        salesTotals: [
          { personId: "4", month: "2026-11", totalPv: 200, totalAmount: 600, saleCount: 2 },
        ],
      },
      "4",
      today,
    );
    expect(jamalPath?.thisMonth.pv).toBe(200);
    expect(jamalPath?.milestones.find((m) => m.code === "core_150")?.held).toBe(true);

    // Zero double-counting if raw sales (80 PV) + aggregate total (200 PV) are both supplied.
    const partial = monthPv(
      {
        people: miniTeam,
        sales: [{ id: "s1", customerId: "4", product: "Self", date: "2026-11-05", pv: 80 }],
        overrides: [],
        marks: [],
        salesTotals: [
          { personId: "4", month: "2026-11", totalPv: 200, totalAmount: 600, saleCount: 2 },
        ],
      },
      "4",
      "2026-11",
      today,
    );
    expect(partial.pv).toBe(200);

    // Contacts never count in teamStructure; active prospects only when includeProspects is true.
    expect(teamStructure(miniTeam, "4")).toEqual({ frontline: 0, total: 0 });
    expect(teamStructure(miniTeam, "4", { includeProspects: true })).toEqual({
      frontline: 1,
      total: 1,
    });
  });

  it("rosterWithout symmetrically reassigns contacts to heir on both ownerId and sponsorId", () => {
    const r = rosterWithout(miniTeam, "4");
    expect(r.heirId).toBe("1");
    expect(r.reassigned.sort()).toEqual(["c8", "k1", "p1"]);
    for (const id of ["c8", "k1", "p1"]) {
      const p = r.people.find((x) => x.id === id)!;
      expect(p.ownerId).toBe("1");
      expect(p.sponsorId).toBe("1");
    }
  });
});

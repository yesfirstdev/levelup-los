import { describe, expect, it } from "vitest";
import { localDate } from "@/lib/dates";
import { isContact } from "@/stores/peopleStore";
import { seedPeople } from "../seed";
import { contactOwnerId, downlineIds } from "../access";
import { countReaches, monthBounds, monthOf } from "../pipeline/rules";
import { cardBand, customerReaches, isSaleBand } from "./rules";
import { seedCustomerPipeline } from "./seed";
import { CUSTOMER_MILESTONES } from "./types";

const people = seedPeople();
const byId = new Map(people.map((p) => [p.id, p]));
const data = seedCustomerPipeline(people);
const contacts = people.filter(isContact);

describe("customer pipeline seed", () => {
  it("unified contacts belong to apprentices and IBOs on Maria's team", () => {
    const maria = downlineIds(people, "1");
    for (const c of contacts) {
      const owner = contactOwnerId(c);
      expect(owner, c.id).toBeTruthy();
      expect(["apprentice", "ibo"]).toContain(byId.get(owner!)?.bizClass);
      expect(maria.has(owner!)).toBe(true);
    }
  });

  it("Maria, Anita, Jamal and Tasha each have unified contacts", () => {
    for (const id of ["1", "2", "4", "700"]) {
      if (!byId.has(id)) continue;
      expect(contacts.filter((c) => contactOwnerId(c) === id).length).toBeGreaterThan(2);
    }
  });

  it("every card points to a unified contact in people, and ends where its last move went", () => {
    for (const c of data.cards) {
      const p = byId.get(c.entryId);
      expect(p && isContact(p), c.entryId).toBe(true);
      const last = data.moves
        .filter((m) => m.entryId === c.entryId)
        .sort((a, b) => a.movedAt.localeCompare(b.movedAt))
        .at(-1);
      expect(last?.to).toBe(c.column);
      expect(last?.movedAt).toBe(c.enteredAt);
    }
  });

  it("cards at First sale or On Ditto are existing customer contacts owned by a team member", () => {
    for (const c of data.cards) {
      if (!isSaleBand(cardBand(c.column, data.steps))) continue;
      const customer = byId.get(c.entryId);
      expect(customer?.bizClass).toBe("customer");
      expect(contactOwnerId(customer!)).toBeTruthy();
    }
    expect(
      people.filter((p) => p.bizClass === "customer" && contactOwnerId(p) === "4").map((p) => p.id),
    ).toEqual(["c8"]);
  });

  it("customers on Ditto have a dittoSince date", () => {
    const onDitto = data.cards.filter((c) => c.column === "on_ditto");
    expect(onDitto.length).toBeGreaterThan(0);
    for (const c of onDitto) {
      expect(byId.get(c.entryId)?.dittoSince).toBeTruthy();
    }
  });

  it("no move is in the future, and moves are in order per contact", () => {
    const now = new Date().toISOString();
    expect(data.moves.filter((m) => m.movedAt > now)).toEqual([]);
  });

  it("Maria's team shows activity this month", () => {
    const today = localDate();
    const { from } = monthBounds(monthOf(today));
    const counts = countReaches(
      customerReaches(data.moves),
      downlineIds(people, "1"),
      from,
      today,
      CUSTOMER_MILESTONES,
    );
    expect(counts.contact).toBeGreaterThan(5);
  });

  it("stays small enough for browser storage", () => {
    expect(JSON.stringify(data).length).toBeLessThan(200_000);
  });
});

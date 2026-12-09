import { describe, expect, it } from "vitest";
import {
  NAV_SECTIONS,
  activeCategory,
  appPath,
  itemActive,
  type NavItem,
  type NavLocation,
} from "./nav";

const item = (label: string): NavItem => {
  const found = NAV_SECTIONS.flatMap((s) => s.items).find((i) => i.label === label);
  if (!found) throw new Error(label);
  return found;
};
const at = (pathname: string, extra: Partial<NavLocation> = {}): NavLocation => ({
  pathname,
  me: "1",
  ...extra,
});

describe("itemActive", () => {
  it("your own profile is My path, unfiltered list & other profiles are People, and cust=customers is Customers", () => {
    expect(itemActive(item("My path"), at("/people/1"))).toBe(true);
    expect(itemActive(item("People"), at("/people/1"))).toBe(false);
    expect(itemActive(item("People"), at("/people/4"))).toBe(true);
    expect(itemActive(item("People"), at("/people"))).toBe(true);
    expect(itemActive(item("Customers"), at("/people"))).toBe(false);
    expect(itemActive(item("Customers"), at("/people", { cust: "customers" }))).toBe(true);
    expect(itemActive(item("People"), at("/people", { cust: "customers" }))).toBe(false);
    expect(itemActive(item("My path"), at("/people/12"))).toBe(false);
  });

  it("Customer pipeline and Recruiting pipeline match their respective boards on /pipeline", () => {
    expect(itemActive(item("Customer pipeline"), at("/pipeline", { board: "customer" }))).toBe(
      true,
    );
    expect(itemActive(item("Recruiting pipeline"), at("/pipeline", { board: "customer" }))).toBe(
      false,
    );
    expect(itemActive(item("Recruiting pipeline"), at("/pipeline", { board: "recruiting" }))).toBe(
      true,
    );
    expect(itemActive(item("Customer pipeline"), at("/pipeline", { board: "recruiting" }))).toBe(
      false,
    );
    expect(itemActive(item("Recruiting pipeline"), at("/pipeline"))).toBe(true);
    expect(
      itemActive(item("Customer pipeline"), at("/pipeline", { defaultBoard: "customer" })),
    ).toBe(true);
  });

  it("nav sections keep Personal, Customers, My team, and Events with locked My team reminder", () => {
    expect(NAV_SECTIONS.map((s) => s.label).filter(Boolean)).toEqual([
      "Personal",
      "Customers",
      "My team",
      "Events",
      "More",
    ]);
    const personal = NAV_SECTIONS.find((s) => s.label === "Personal")!.items.map((i) => i.label);
    const customers = NAV_SECTIONS.find((s) => s.label === "Customers")!.items.map((i) => i.label);
    const team = NAV_SECTIONS.find((s) => s.label === "My team")!.items;
    expect(personal).toContain("People");
    expect(customers).toEqual(["Customer pipeline", "Customers"]);
    expect(team.map((i) => i.label)).toEqual(["Recruiting pipeline", "Team map"]);
    expect(team.every((i) => i.showWhenLocked)).toBe(true);
  });

  it("Home is exact; other items cover their sub-pages", () => {
    expect(itemActive(item("Home"), at("/"))).toBe(true);
    expect(itemActive(item("Home"), at("/events"))).toBe(false);
    expect(itemActive(item("Events"), at("/events/42"))).toBe(true);
    expect(itemActive(item("Library"), at("/library/item/7"))).toBe(true);
  });
});

describe("activeCategory", () => {
  it("maps pages to Personal, Customers, My team, and Events", () => {
    expect(activeCategory(at("/learning"))).toBe("growth");
    expect(activeCategory(at("/people"))).toBe("growth");
    expect(activeCategory(at("/people/1"))).toBe("growth");
    expect(activeCategory(at("/people/4"))).toBe("growth");
    expect(activeCategory(at("/people", { cust: "customers" }))).toBe("customers");
    expect(activeCategory(at("/pipeline", { board: "customer" }))).toBe("customers");
    expect(activeCategory(at("/pipeline", { board: "recruiting" }))).toBe("team");
    expect(activeCategory(at("/pipeline"))).toBe("team");
    expect(activeCategory(at("/mindmap"))).toBe("team");
    expect(activeCategory(at("/wallet"))).toBe("events");
    expect(activeCategory(at("/events/42"))).toBe("events");
  });

  it("Home, Chats, the Inbox and More's pages are in none", () => {
    for (const p of ["/", "/chats", "/inbox", "/reports", "/settings/team", "/campaigns"])
      expect(activeCategory(at(p))).toBeNull();
  });
});

describe("appPath", () => {
  it("strips the deploy base", () => {
    expect(appPath("/crm/pipeline", "/crm/")).toBe("/pipeline");
    expect(appPath("/pipeline", "/")).toBe("/pipeline");
    expect(appPath("/crm-x/a", "/crm/")).toBe("/crm-x/a");
  });
});

import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CrmPerson } from "@/data";
import type { Filters } from "./model";

const saved: { name: string; csv: string }[] = [];
vi.mock("@/lib/csvExport", async (orig) => ({
  ...(await orig<typeof import("@/lib/csvExport")>()),
  downloadCsv: (name: string, csv: string) => void saved.push({ name, csv }),
}));
vi.mock("sonner", () => ({ toast: Object.assign(vi.fn(), { success: vi.fn() }) }));

import { exportRowsCsv } from "./exportCsv";
import {
  DEFAULT_FILTERS,
  filterRows,
  tagPlan,
  tagsInUse,
  tagSuggestions,
  tagsOf,
  type PersonRow,
} from "./model";

const P = (id: string, extra: Partial<CrmPerson> = {}) =>
  ({ id, name: id, bizClass: "ibo", ...extra }) as CrmPerson;
const row = (p: CrmPerson, extra: Partial<PersonRow> = {}): PersonRow =>
  ({
    person: p,
    segment: "team",
    archived: false,
    stage: p.bizClass,
    type: null,
    listTier: null,
    rating: null,
    spend: { ltv: 0, monthlyAvgSpend: 0, saleCount: 0, hasSales: false },
    customerStatus: { key: "not_contacted", label: "Not contacted yet", onDitto: false },
    recruitingStatus: { key: "registered", label: "IBO", inPipeline: false, isPrivate: false },
    canEdit: true,
    canArchive: false,
    referralSource: false,
    isSelf: false,
    attention: new Set(),
    contact: {},
    showRate: { attended: 0, eligible: 0, pct: 0 },
    missing: [],
    ...extra,
  }) as unknown as PersonRow;

const maria = P("maria", { tags: ["Needs encouragement", "Referral source"], location: "Austin" });
const anita = P("anita", { tags: ["Needs encouragement"] });
const mine = row(maria, { isSelf: true, referralSource: true });
const hers = row(anita);
const rows = [mine, hers];
const f = (q: string): Filters => ({ ...DEFAULT_FILTERS, q });

describe("People list: nobody sees their own tags", () => {
  it("your own row has no tags and no derived Referral source", () => {
    expect(tagsOf(mine)).toEqual([]);
    expect(tagsOf(hers)).toEqual(["Needs encouragement"]);
    expect(tagsOf(row(P("x"), { isSelf: true, referralSource: true }))).toEqual([]);
    expect(tagsOf(row(P("y"), { referralSource: true }))).toEqual(["Referral source"]);
  });

  it("search by a tag never matches your own row, and still matches others", () => {
    const found = (q: string) => filterRows(rows, "team", f(q)).map((r) => r.person.id);
    expect(found("needs")).toEqual(["anita"]);
    expect(found("referral source")).toEqual([]);
    expect(found("austin")).toEqual(["maria"]);
  });

  it("bulk tagging skips you, in the existing skipped-rows wording", () => {
    const plan = tagPlan(rows, "Gym");
    expect(plan.apply.map((r) => r.person.id)).toEqual(["anita"]);
    expect(plan.skipped.map((s) => [s.row.person.id, s.reason])).toEqual([["maria", "that's you"]]);
  });

  it("the bulk tag suggestions never offer a tag only you carry", () => {
    const team = [P("maria", { tags: ["Mentor"] }), P("anita", { tags: ["Fall weekend"] })];
    expect(tagsInUse(team, "maria")).toEqual(["Fall weekend"]);
    expect(tagsInUse(team, "anita")).toEqual(["Mentor"]);
    expect(tagSuggestions(team, "maria")).toEqual(["Referral source", "Fall weekend"]);
  });

  it("the CSV leaves your own Tags cell empty and writes no derived Referral source", () => {
    saved.length = 0;
    exportRowsCsv(rows, "team");
    const [head, ...lines] = saved[0].csv.trim().split(/\r?\n/);
    const col = head.split(",").indexOf("Tags");
    expect(lines.map((l) => l.split(",")[col].replaceAll('"', ""))).toEqual([
      "",
      "Needs encouragement",
    ]);
  });
});

beforeEach(() => void (saved.length = 0));

import { describe, expect, it } from "vitest";
import { hasReferralSourceTag, type BizClass, type CrmPerson, type PersonType } from "@/data";
import { listParam, parseListParam, toggleInList } from "@/lib/searchList";
import {
  DEFAULT_FILTERS,
  activeFilterCount,
  attentionCounts,
  baseFilter,
  cleanTag,
  deletePlan,
  filterRows,
  filtersFromSearch,
  fmtUsd,
  searchFromFilters,
  selectedShown,
  shownSelection,
  skippedNote,
  sponsorChangePlan,
  sponsorChoices,
  stageChangePlan,
  stageCounts,
  stageKeyOf,
  stagePatch,
  stageWordOf,
  tagPlan,
  tagsInUse,
  tagsOf,
  tagSuggestions,
  sortRows,
  toggleAllShown,
  toggleAttention,
  toggleSelected,
  uplineIdsOf,
  validatePeopleSearch,
  type AttentionReason,
  type Filters,
  type PersonRow,
} from "./model";

const P = (id: string, bizClass: BizClass, up: string | null, extra: Partial<CrmPerson> = {}) =>
  ({
    id,
    name: id[0].toUpperCase() + id.slice(1),
    bizClass,
    ...(bizClass === "customer" || bizClass === "contact" ? { ownerId: up } : { sponsorId: up }),
    ...extra,
  }) as CrmPerson;

const people: CrmPerson[] = [
  P("maria", "ibo", null, { location: "Austin, TX" }),
  P("anita", "ibo", "maria", { location: "Austin, TX", tags: ["Leader"] }),
  P("jamal", "apprentice", "anita", { location: "Dallas, TX", businessStartDate: "2026-05-01" }),
  P("carlos", "prospect", "jamal", {
    tags: ["leader", "Fall weekend"],
    listTier: "A",
    rating: "hot",
    ownerId: "jamal",
  }),
  P("lena", "apprentice", "maria", { location: "Dallas, TX" }),
  P("pat", "prospect", "maria", { listTier: "B", rating: "warm", ownerId: "maria" }),
  P("cy", "customer", "maria", { listTier: "A", rating: "cold" }),
];

const TYPES: Record<string, PersonType> = { carlos: "prospect", pat: "contact" };

const row = (
  p: CrmPerson,
  attention: AttentionReason[] = [],
  extra: Partial<PersonRow> = {},
): PersonRow => {
  const isTeam = p.bizClass === "apprentice" || p.bizClass === "ibo";
  return {
    person: p,
    segment: isTeam ? "team" : "contacts",
    archived: !!p.archivedAt,
    stage: p.bizClass,
    type: p.bizClass === "prospect" ? (TYPES[p.id] ?? "contact") : null,
    listTier: p.listTier ?? null,
    rating: p.rating ?? null,
    spend: {
      ltv: p.bizClass === "customer" ? 131 : 0,
      monthlyAvgSpend: p.bizClass === "customer" ? 65.5 : 0,
      saleCount: p.bizClass === "customer" ? 2 : 0,
      hasSales: p.bizClass === "customer",
    },
    customerStatus:
      p.bizClass === "customer"
        ? { key: "first_sale", label: "First sale", onDitto: false }
        : { key: "not_contacted", label: "Not contacted yet", onDitto: false },
    recruitingStatus:
      p.bizClass === "prospect"
        ? { key: "first_meeting", label: "First meeting (MG1)", inPipeline: true, isPrivate: false }
        : { key: "not_in_pipeline", label: "Not in pipeline", inPipeline: false, isPrivate: false },
    canEdit: true,
    canArchive: !isTeam && p.id !== "maria",
    referralSource: hasReferralSourceTag(p.tags),
    isSelf: p.id === "maria",
    attention: new Set(attention),
    contact: { days: null, tone: "bad", overdue: true, limit: 14 },
    showRate: { attended: 0, eligible: 0, pct: 0 },
    followUpOverdue: false,
    alert: null,
    missing: [],
    ...extra,
  } as unknown as PersonRow;
};

const ATTN: Record<string, AttentionReason[]> = {
  jamal: ["contact"],
  carlos: ["missing"],
  lena: ["contact", "followup"],
};
const rows = people.map((p) => row(p, ATTN[p.id]));
const byId = (id: string) => rows.find((r) => r.person.id === id)!;
const ids = (rs: PersonRow[]) => rs.map((r) => r.person.id).sort();
const f = (patch: Partial<Filters>): Filters => ({ ...DEFAULT_FILTERS, ...patch });

describe("list search params", () => {
  it("reads and writes comma lists, keeping only known values in order", () => {
    expect(parseListParam("ibo,apprentice,nope", ["prospect", "apprentice", "ibo"])).toEqual([
      "apprentice",
      "ibo",
    ]);
    expect(parseListParam(["ibo", "ibo"], ["apprentice", "ibo"])).toEqual(["ibo"]);
    expect(parseListParam("", ["ibo"])).toBeUndefined();
    expect(listParam([])).toBeUndefined();
    expect(listParam(["apprentice", "ibo"])).toBe("apprentice,ibo");
    expect(toggleInList(["ibo"], "apprentice", ["prospect", "apprentice", "ibo"])).toEqual([
      "apprentice",
      "ibo",
    ]);
    expect(toggleInList(["apprentice", "ibo"], "ibo", ["apprentice", "ibo"])).toEqual([
      "apprentice",
    ]);
  });

  it("validates /people search and round-trips filters", () => {
    const s = validatePeopleSearch({
      stage: "ibo,apprentice,customer",
      attn: "followup,contact",
      loc: ["Austin, TX", "Austin, TX"],
      sort: "bogus",
      seg: "team",
    });
    expect(s).toEqual({
      seg: "team",
      scope: undefined,
      q: undefined,
      tier: undefined,
      rating: undefined,
      cust: undefined,
      rec: undefined,
      ltv: undefined,
      monthly: undefined,
      stage: "apprentice,ibo",
      attn: "contact,followup",
      loc: ["Austin, TX"],
      archived: undefined,
      sort: undefined,
    });
    const { segment, filters } = filtersFromSearch(s);
    expect(segment).toBe("team");
    expect(filters).toEqual({
      ...DEFAULT_FILTERS,
      stages: ["apprentice", "ibo"],
      attention: ["contact", "followup"],
      locations: ["Austin, TX"],
    });
    expect(searchFromFilters(segment, filters)).toEqual({
      seg: "team",
      scope: undefined,
      q: undefined,
      tier: undefined,
      rating: undefined,
      cust: undefined,
      rec: undefined,
      ltv: undefined,
      monthly: undefined,
      stage: "apprentice,ibo",
      attn: "contact,followup",
      loc: ["Austin, TX"],
      archived: undefined,
      sort: undefined,
    });
    expect(Object.values(searchFromFilters("contacts", DEFAULT_FILTERS)).filter(Boolean)).toEqual(
      [],
    );
    expect(validatePeopleSearch({ monthly: "100" }).monthly).toBe("100");
    expect(activeFilterCount(f({ minMonthly: 100 }), "contacts")).toBe(1);
  });

  it("normalizes malformed query params safely to contacts defaults", () => {
    const clean = validatePeopleSearch({
      seg: "invalid_seg",
      scope: "everyone",
      tier: "Z,99",
      rating: "boiling",
      stage: "bogus",
      sort: "nonexistent",
      archived: "maybe",
      ltv: "NaN",
      minLtv: "-999",
      monthly: "NaN",
      minMonthly: "-999",
      empty: "",
    });
    expect(clean).toEqual({
      seg: undefined,
      scope: undefined,
      q: undefined,
      tier: undefined,
      rating: undefined,
      cust: undefined,
      rec: undefined,
      ltv: undefined,
      monthly: undefined,
      stage: undefined,
      attn: undefined,
      loc: undefined,
      archived: undefined,
      sort: undefined,
    });
    const { segment, filters } = filtersFromSearch(clean);
    expect(segment).toBe("contacts");
    expect(filters).toEqual(DEFAULT_FILTERS);
  });

  it("round-trips personal contacts scope (?scope=mine) and drops it on team segment", () => {
    const clean = validatePeopleSearch({ scope: "mine" });
    expect(clean.scope).toBe("mine");
    const parsed = filtersFromSearch(clean);
    expect(parsed.filters.scope).toBe("mine");
    expect(searchFromFilters("contacts", parsed.filters).scope).toBe("mine");
    expect(filtersFromSearch({ seg: "team", scope: "mine" }).filters.scope).toBe("team");
  });

  it("drops team stages on contacts and a sort the segment doesn't have", () => {
    const { segment, filters } = filtersFromSearch({
      seg: "contacts",
      stage: "ibo",
      sort: "showRate",
    });
    expect(segment).toBe("contacts");
    expect(filters.stages).toEqual([]);
    expect(filters.sort).toBe("name");
  });

  it("'any reason' wins over specific reasons", () => {
    expect(filtersFromSearch({ attn: "any,contact" }).filters.attention).toEqual(["any"]);
  });
});

describe("filters", () => {
  it("separates Team (IBOs & Apprentices) and Contacts cleanly", () => {
    expect(ids(filterRows(rows, "team", f({})))).toEqual(["anita", "jamal", "lena", "maria"]);
    expect(ids(filterRows(rows, "team", f({ stages: ["apprentice"] })))).toEqual(["jamal", "lena"]);
    expect(ids(filterRows(rows, "contacts", f({})))).toEqual(["carlos", "cy", "pat"]);
  });

  it("filters contacts to only your own when scope is mine", () => {
    const scoped = rows.map((r) => ({
      ...r,
      isMine: r.person.id === "carlos" || r.person.id === "cy",
    }));
    expect(ids(filterRows(scoped, "contacts", f({ scope: "team" })))).toEqual([
      "carlos",
      "cy",
      "pat",
    ]);
    expect(ids(filterRows(scoped, "contacts", f({ scope: "mine" })))).toEqual(["carlos", "cy"]);
  });

  it("filters contacts by tier, heat, customer status, recruiting status, LTV and archived", () => {
    expect(ids(filterRows(rows, "contacts", f({ tiers: ["A"], ratings: ["hot"] })))).toEqual([
      "carlos",
    ]);
    expect(ids(filterRows(rows, "contacts", f({ customerStatus: "active_customer" })))).toEqual([
      "cy",
    ]);
    expect(ids(filterRows(rows, "contacts", f({ recruitingStatus: "in_pipeline" })))).toEqual([
      "carlos",
      "pat",
    ]);
    expect(ids(filterRows(rows, "contacts", f({ minLtv: 50 })))).toEqual(["cy"]);
    expect(
      ids(
        filterRows(
          rows.map((r) =>
            r.person.id === "cy" ? { ...r, spend: { ...r.spend, monthlyAvgSpend: 65.5 } } : r,
          ),
          "contacts",
          f({ minMonthly: 50 }),
        ),
      ),
    ).toEqual(["cy"]);
    expect(
      ids(
        filterRows(
          rows.map((r) =>
            r.person.id === "cy" ? { ...r, spend: { ...r.spend, monthlyAvgSpend: 45 } } : r,
          ),
          "contacts",
          f({ minMonthly: 50 }),
        ),
      ),
    ).toEqual([]);

    const archivedContact = row(
      P("arch", "contact", "maria", { archivedAt: "2026-11-01T00:00:00Z" }),
    );
    const withArchived = [...rows, archivedContact];
    expect(ids(filterRows(withArchived, "contacts", f({ archived: false })))).toEqual([
      "carlos",
      "cy",
      "pat",
    ]);
    expect(ids(filterRows(withArchived, "contacts", f({ archived: true })))).toEqual(["arch"]);
  });

  it("customers preset includes customer-pipeline contacts, buyers, and Ditto subscribers sorted by highest monthly spend", () => {
    const mk = (id: string, extra?: Parameters<typeof P>[3]) =>
      row(P(id, "contact", "maria", extra));
    const pipelineLead = {
      ...mk("lead"),
      customerStatus: { key: "in_progress" as const, label: "Contact", onDitto: false },
      spend: { ltv: 0, monthlyAvgSpend: 0, saleCount: 0, hasSales: false },
    };
    const buyer = {
      ...mk("buyer"),
      customerStatus: {
        key: "not_contacted" as const,
        label: "Not contacted yet",
        onDitto: false,
      },
      spend: { ltv: 180, monthlyAvgSpend: 60, saleCount: 2, hasSales: true },
    };
    const subscriber = {
      ...mk("sub", { dittoSince: "2026-01-01" }),
      customerStatus: {
        key: "not_contacted" as const,
        label: "Not contacted yet",
        onDitto: true,
      },
      spend: { ltv: 400, monthlyAvgSpend: 120, saleCount: 4, hasSales: true },
    };
    const untouched = {
      ...mk("cold"),
      customerStatus: {
        key: "not_contacted" as const,
        label: "Not contacted yet",
        onDitto: false,
      },
      spend: { ltv: 0, monthlyAvgSpend: 0, saleCount: 0, hasSales: false },
    };
    expect(
      filterRows(
        [pipelineLead, buyer, subscriber, untouched],
        "contacts",
        f({ customerStatus: "customers", sort: "monthlyAvg" }),
      ).map((r) => r.person.id),
    ).toEqual(["sub", "buyer", "lead"]);
  });

  it("matches any of several attention reasons, or any reason", () => {
    expect(ids(filterRows(rows, "team", f({ attention: ["missing", "followup"] })))).toEqual([
      "lena",
    ]);
    expect(ids(filterRows(rows, "team", f({ attention: ["any"] })))).toEqual(["jamal", "lena"]);
  });

  it("shows several locations together", () => {
    expect(ids(filterRows(rows, "team", f({ locations: ["Dallas, TX", "Austin, TX"] })))).toEqual([
      "anita",
      "jamal",
      "lena",
      "maria",
    ]);
  });

  it("combines team filters (stage AND attention AND location)", () => {
    expect(
      ids(
        filterRows(
          rows,
          "team",
          f({ stages: ["apprentice"], attention: ["contact"], locations: ["Dallas, TX"] }),
        ),
      ),
    ).toEqual(["jamal", "lena"]);
  });

  it("counts chips from every other filter", () => {
    const base = baseFilter(rows, "team", f({ attention: ["contact"] }));
    expect(stageCounts(base)).toEqual({
      all: 2,
      contact: 0,
      prospect: 0,
      filtered: 0,
      apprentice: 2,
      ibo: 0,
    });
    const c = attentionCounts(rows, "team", f({ stages: ["apprentice"] }));
    expect(c.any).toBe(2);
    expect(c.contact).toBe(2);
    expect(c.missing).toBe(0);
  });

  it("toggles attention reasons", () => {
    expect(toggleAttention([], "any")).toEqual(["any"]);
    expect(toggleAttention(["any"], "any")).toEqual([]);
    expect(toggleAttention(["any"], "missing")).toEqual(["missing"]);
    expect(toggleAttention(["missing"], "contact")).toEqual(["contact", "missing"]);
    expect(toggleAttention(["contact", "missing"], "contact")).toEqual(["missing"]);
  });

  it("counts active filters once per group", () => {
    expect(
      activeFilterCount(
        f({ stages: ["ibo", "apprentice"], attention: ["contact"], locations: ["A", "B"] }),
        "team",
      ),
    ).toBe(3);
    expect(
      activeFilterCount(
        f({ tiers: ["A"], ratings: ["hot"], minLtv: 50, customerStatus: "active_customer" }),
        "contacts",
      ),
    ).toBe(4);
  });
});

describe("selection & formatting", () => {
  const shown = filterRows(rows, "team", f({ stages: ["apprentice", "ibo"] }));

  it("never selects yourself with select all, and only touches what's shown", () => {
    const sel = toggleAllShown(new Set(["pat"]), shown);
    expect([...sel].sort()).toEqual(["anita", "jamal", "lena", "pat"]);
    expect(shownSelection(sel, shown)).toBe("all");
    expect(ids(selectedShown(sel, shown))).toEqual(["anita", "jamal", "lena"]);
    expect([...toggleAllShown(sel, shown)]).toEqual(["pat"]);
  });

  it("reports some / none", () => {
    expect(shownSelection(new Set(), shown)).toBe("none");
    expect(shownSelection(toggleSelected(new Set(), "jamal"), shown)).toBe("some");
    expect(toggleSelected(new Set(["jamal"]), "jamal").size).toBe(0);
  });

  it("formats USD cleanly without NaN", () => {
    expect(fmtUsd(0)).toBe("$0");
    expect(fmtUsd(131)).toBe("$131");
    expect(fmtUsd(65.5)).toBe("$65.50");
    expect(fmtUsd(Number.NaN)).toBe("$0");
  });
});

describe("bulk actions", () => {
  it("change stage skips yourself, customers, the same stage and prospects-to-be with a team", () => {
    const p = stageChangePlan(
      ["maria", "anita", "jamal", "carlos", "lena", "cy"].map(byId),
      "prospect",
      people,
    );
    expect(ids(p.apply)).toEqual(["lena"]);
    const reasons = Object.fromEntries(p.skipped.map((s) => [s.row.person.id, s.reason]));
    expect(reasons).toEqual({
      maria: "that's you",
      anita: "has people under them",
      jamal: "has people under them",
      carlos: "already a prospect",
      cy: "a customer",
    });
    expect(skippedNote(p)).toBe(
      "5 skipped (that's you, has people under them, already a prospect, a customer)",
    );
    expect(ids(stageChangePlan([byId("lena"), byId("anita")], "ibo", people).apply)).toEqual([
      "lena",
    ]);
  });

  it("a new apprentice starts today unless a start date is set", () => {
    expect(stagePatch(byId("carlos").person, "apprentice", "2026-10-16")).toEqual({
      bizClass: "apprentice",
      pipelineStage: "apprentice",
      businessStartDate: "2026-10-16",
    });
    expect(stagePatch(byId("jamal").person, "ibo", "2026-10-16")).toEqual({
      bizClass: "ibo",
      pipelineStage: "ibo",
    });
  });

  it("sponsor choices leave out the selected people and their downlines", () => {
    expect(sponsorChoices(people, ["anita"]).map((p) => p.id)).toEqual(["lena", "maria"]);
    expect(sponsorChoices(people, ["jamal", "lena"]).map((p) => p.id)).toEqual(["anita", "maria"]);
  });

  it("change sponsor never moves someone under their own downline", () => {
    const p = sponsorChangePlan([byId("anita"), byId("lena"), byId("pat")], "jamal", people);
    expect(ids(p.apply)).toEqual(["lena", "pat"]);
    expect(p.skipped.map((s) => s.reason)).toEqual(["would be under their own team"]);
    expect(sponsorChangePlan([byId("lena")], "maria", people).skipped[0].reason).toBe(
      "already under them",
    );
  });

  it("tags skip people who already have them, any capitalisation", () => {
    expect(cleanTag("  Fall   weekend ")).toBe("Fall weekend");
    const p = tagPlan([byId("anita"), byId("carlos"), byId("lena")], "LEADER");
    expect(ids(p.apply)).toEqual(["lena"]);
    expect(tagsInUse(people, "maria")).toEqual(["Leader", "Fall weekend"]);
  });

  it("delete never touches yourself or anyone above you", () => {
    const up = uplineIdsOf(people, "jamal");
    expect([...up].sort()).toEqual(["anita", "maria"]);
    const p = deletePlan([byId("anita"), byId("carlos"), byId("cy")], up);
    expect(ids(p.apply)).toEqual(["carlos", "cy"]);
    expect(p.skipped[0].reason).toBe("above you");
  });
});

describe("person types in the list", () => {
  const T = (id: string, type: PersonType, extra: Partial<PersonRow> = {}) =>
    row(P(id, "prospect", "maria"), [], { type, segment: "contacts", ...extra });
  const contact = T("cora", "contact");
  const met = T("mel", "prospect");
  const out = T("fred", "filtered", { referralSource: true });
  const tagged = row(P("tess", "ibo", "maria", { tags: [" referral SOURCE "] }));
  const derivedCustomer = row(P("cy2", "customer", "maria"), [], { referralSource: true });
  const all = [byId("maria"), byId("lena"), contact, met, out, tagged, derivedCustomer];

  it("a prospect-class row shows its type word, everyone else their stage", () => {
    expect(stageWordOf(contact)).toBe("Contact");
    expect(stageWordOf(met)).toBe("Prospect");
    expect(stageWordOf(out)).toBe("Filtered");
    expect(stageWordOf(byId("lena"))).toBe("Apprentice");
    expect(stageWordOf(byId("maria"))).toBe("IBO");
  });

  it("the stage filter filters team members cleanly", () => {
    expect(ids(filterRows(all, "team", f({ stages: ["apprentice", "ibo"] })))).toEqual([
      "lena",
      "maria",
      "tess",
    ]);
    expect(stageKeyOf(byId("cy"))).toBe("customer");
    expect(stageCounts(baseFilter(all, "team", f({})))).toEqual({
      all: 3,
      contact: 0,
      prospect: 0,
      filtered: 0,
      apprentice: 1,
      ibo: 2,
    });
  });

  it("sorting by stage and LTV keeps predictable order", () => {
    const order = sortRows([out, derivedCustomer, contact, byId("lena"), met, tagged], "stage");
    expect(order.map((r) => r.person.id)).toEqual(["tess", "lena", "mel", "cora", "fred", "cy2"]);
  });

  it("the badge and the search find the tag, hand-set or derived, in any spelling", () => {
    expect(all.filter((r) => r.referralSource).map((r) => r.person.id)).toEqual([
      "fred",
      "tess",
      "cy2",
    ]);
    const found = (q: string, seg: "contacts" | "team" = "contacts") =>
      ids(filterRows(all, seg, f({ q })));
    expect(found("referral source", "team")).toEqual(["tess"]);
    expect(found("referral source", "contacts")).toEqual(["cy2", "fred"]);
    expect(found("mel")).toEqual(["mel"]);
  });

  it("tags to show or export add a derived Referral source once", () => {
    expect(tagsOf(out)).toEqual(["Referral source"]);
    expect(tagsOf(tagged)).toEqual([" referral SOURCE "]);
    expect(tagsOf(byId("carlos"))).toEqual(["leader", "Fall weekend"]);
    expect(
      tagsOf(row(P("x", "prospect", "maria", { tags: ["Gym"] }), [], { referralSource: true })),
    ).toEqual(["Gym", "Referral source"]);
  });

  it("the bulk tag field always offers Referral source first, without doubling it", () => {
    expect(tagSuggestions(people, "maria")).toEqual(["Referral source", "Leader", "Fall weekend"]);
    const withIt = [...people, P("z", "ibo", "maria", { tags: ["referral source", "Leader"] })];
    expect(tagSuggestions(withIt, "maria")).toEqual(["Referral source", "Leader", "Fall weekend"]);
    expect(tagSuggestions(people, "maria", 2)).toEqual(["Referral source", "Leader"]);
  });
});

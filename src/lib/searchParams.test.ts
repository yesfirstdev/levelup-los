import { describe, expect, it } from "vitest";
import { parseFlatSearch, stringifyFlatSearch } from "./searchParams";

describe("flat search param serialization", () => {
  it("round-trips numeric string IDs without JSON quotes", () => {
    const serialized = stringifyFlatSearch({ board: "customer", person: "4" });
    expect(serialized).toBe("?board=customer&person=4");
    expect(serialized).not.toContain("%22");
    expect(parseFlatSearch(serialized)).toEqual({
      board: "customer",
      person: "4",
    });
  });

  it("handles boolean and numeric string params cleanly", () => {
    const peopleUrl = stringifyFlatSearch({ archived: "1", ltv: "100" });
    expect(peopleUrl).toBe("?archived=1&ltv=100");
    expect(parseFlatSearch(peopleUrl)).toEqual({ archived: "1", ltv: "100" });

    const editUrl = stringifyFlatSearch({ edit: true });
    expect(editUrl).toBe("?edit=true");
    expect(parseFlatSearch(editUrl)).toEqual({ edit: "true" });
  });

  it("round-trips multi-value array params via repeated keys", () => {
    const serialized = stringifyFlatSearch({ loc: ["Austin, TX", "Dallas, TX"] });
    expect(serialized).toBe("?loc=Austin%2C+TX&loc=Dallas%2C+TX");
    expect(parseFlatSearch(serialized)).toEqual({
      loc: ["Austin, TX", "Dallas, TX"],
    });
  });

  it("strips undefined and null values and handles empty strings", () => {
    expect(stringifyFlatSearch({ board: undefined, person: null })).toBe("");
    expect(parseFlatSearch("")).toEqual({});
    expect(parseFlatSearch("?")).toEqual({});
  });
});

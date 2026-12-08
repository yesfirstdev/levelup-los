import { describe, expect, it } from "vitest";
import { MIN_SAMPLE, type PipelineColumn } from "@/data";
import {
  computeColumnConversions,
  conversionGlowStyle,
  conversionOutlineTone,
  conversionSeverity,
  formatConversionRate,
  rankHotspots,
} from "./stepConversions";

describe("formatConversionRate", () => {
  it("returns en-dash when denominator is zero or below MIN_SAMPLE", () => {
    expect(formatConversionRate(0, 0)).toEqual({ rate: null, display: "–" });
    expect(formatConversionRate(MIN_SAMPLE - 1, 5)).toEqual({
      rate: null,
      display: "–",
    });
  });

  it("computes rounded integer percentage once sample reaches MIN_SAMPLE", () => {
    expect(formatConversionRate(MIN_SAMPLE, 5)).toEqual({
      rate: 50,
      display: "50%",
    });
    expect(formatConversionRate(12, 4)).toEqual({
      rate: 33,
      display: "33%",
    });
  });
});

describe("conversionOutlineTone", () => {
  it("returns ideal (no outline) at or above ideal target", () => {
    expect(conversionOutlineTone(50, 50)).toBe("ideal");
    expect(conversionOutlineTone(65, 50)).toBe("ideal");
  });

  it("returns warn (yellow -> warm red) when below ideal but above half ideal", () => {
    expect(conversionOutlineTone(40, 50)).toBe("warn");
    expect(conversionOutlineTone(26, 50)).toBe("warn");
  });

  it("returns bad (red) at or below half the ideal target", () => {
    expect(conversionOutlineTone(25, 50)).toBe("bad");
    expect(conversionOutlineTone(10, 50)).toBe("bad");
    expect(conversionOutlineTone(0, 50)).toBe("bad");
  });

  it("returns none when rate or ideal target is missing", () => {
    expect(conversionOutlineTone(null, 50)).toBe("none");
    expect(conversionOutlineTone(40, null)).toBe("none");
    expect(conversionOutlineTone(40, 0)).toBe("none");
  });
});

describe("conversionSeverity & conversionGlowStyle", () => {
  it("ramps smoothly from 0 at ideal to 1 at half ideal", () => {
    expect(conversionSeverity(40, 40)).toBe(0);
    expect(conversionSeverity(55, 40)).toBe(0);
    expect(conversionSeverity(36, 40)).toBe(0.2);
    expect(conversionSeverity(30, 40)).toBe(0.5);
    expect(conversionSeverity(24, 40)).toBe(0.8);
    expect(conversionSeverity(20, 40)).toBe(1);
    expect(conversionSeverity(5, 40)).toBe(1);
    expect(conversionSeverity(null, 40)).toBe(0);
  });

  it("produces undefined glow style at 0 and monotonic CSS custom properties above 0", () => {
    expect(conversionGlowStyle(0)).toBeUndefined();
    const mild = conversionGlowStyle(0.2) as Record<string, string>;
    const full = conversionGlowStyle(1) as Record<string, string>;
    expect(mild["--conv-red"]).toBe("16%");
    expect(full["--conv-red"]).toBe("100%");
    expect(parseInt(full["--conv-glow-pct"], 10)).toBeGreaterThan(
      parseInt(mild["--conv-glow-pct"], 10),
    );
  });
});

describe("computeColumnConversions", () => {
  const cols: PipelineColumn<string>[] = [
    { id: "not_contacted", band: "start", kind: "fixed", label: "Not contacted yet" },
    { id: "contact", band: "contact", kind: "milestone", label: "Contact" },
    { id: "first_meeting", band: "first_meeting", kind: "milestone", label: "First meeting" },
    { id: "step-book", band: "first_meeting", kind: "step", label: "Book" },
    { id: "first_plan", band: "first_plan", kind: "milestone", label: "First plan" },
    { id: "not_now", band: "out", kind: "fixed", label: "Not now" },
  ];

  it("computes previous-column conversion rates even below MIN_SAMPLE (e.g. 2/5 = 40%) and grades against ideal", () => {
    const map = computeColumnConversions(
      cols,
      {
        contact: 5,
        first_meeting: 2,
        "step-book": 2,
        first_plan: 0,
      },
      { first_meeting: 50, first_plan: 50 },
    );

    expect(map.has("not_contacted")).toBe(false);
    expect(map.has("contact")).toBe(false);
    expect(map.has("not_now")).toBe(false);

    // 2 of 5 -> 40% against 50% ideal => warn (severity 0.4)
    expect(map.get("first_meeting")).toMatchObject({
      fromColumnId: "contact",
      fromCount: 5,
      toCount: 2,
      rate: 40,
      display: "40%",
      ideal: 50,
      tone: "warn",
      severity: 0.4,
    });

    // 2 of 2 -> 100% against sqrt(0.50)=71% hop ideal => "ideal" (no glow)
    expect(map.get("step-book")).toMatchObject({
      fromColumnId: "first_meeting",
      rate: 100,
      display: "100%",
      ideal: 71,
      tone: "ideal",
      severity: 0,
    });

    // 0 of 2 -> 0% against 71% hop ideal => red ("bad", severity 1)
    expect(map.get("first_plan")).toMatchObject({
      fromColumnId: "step-book",
      rate: 0,
      display: "0%",
      ideal: 71,
      tone: "bad",
      severity: 1,
    });
  });

  it("applies custom per-step target overrides when provided", () => {
    const map = computeColumnConversions(
      cols,
      { contact: 10, first_meeting: 8, "step-book": 4, first_plan: 2 },
      { first_meeting: 50, first_plan: 50 },
      { "step-book": 50 },
    );
    // 4/8 = 50% vs overridden ideal 50% -> ideal (no glow), instead of default 71% -> warn
    expect(map.get("step-book")).toMatchObject({
      rate: 50,
      ideal: 50,
      tone: "ideal",
      severity: 0,
    });
  });

  it("ranks hotspots worst to best and deduplicates direct milestone-to-milestone hops", () => {
    const colMap = computeColumnConversions(
      cols,
      { contact: 20, first_meeting: 12, "step-book": 9, first_plan: 2 },
      { first_meeting: 50, first_plan: 50 },
    );
    const ranked = rankHotspots(
      [
        {
          key: "contact->first_meeting",
          fromKey: "contact",
          toKey: "first_meeting",
          fromLabel: "Contact",
          toLabel: "First meeting",
          fromCount: 20,
          toCount: 12,
          rate: 60,
          display: "60%",
          ideal: 50,
          tone: "ideal",
          severity: 0,
        },
        {
          key: "first_meeting->first_plan",
          fromKey: "first_meeting",
          toKey: "first_plan",
          fromLabel: "First meeting",
          toLabel: "First plan",
          fromCount: 12,
          toCount: 2,
          rate: 17,
          display: "17%",
          ideal: 50,
          tone: "bad",
          severity: 1,
        },
      ],
      colMap,
    );
    // Direct hop contact->first_meeting is deduplicated (kept once as milestone).
    expect(ranked.filter((r) => r.fromId === "contact" && r.toId === "first_meeting")).toHaveLength(
      1,
    );
    // Worst first: step-book -> first_plan (22% vs 71%, gap 49, sev 1) -> first_meeting -> first_plan (17% vs 50%, gap 33, sev 1) -> healthy ones last.
    expect(ranked.map((r) => r.id)).toEqual([
      "column:first_plan",
      "milestone:first_meeting->first_plan",
      "column:step-book",
      "milestone:contact->first_meeting",
    ]);
  });
});

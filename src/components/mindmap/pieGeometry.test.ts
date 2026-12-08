import { describe, expect, it } from "vitest";
import { PIE_HALF, PIE_SIZE, annularSectorPath, clampPieCenter } from "./pieGeometry";

describe("clampPieCenter", () => {
  it("clamps top-left and bottom-right edge nodes inside 375x812 mobile viewport", () => {
    const topLeft = clampPieCenter(10, 10, 375, 720, 375, 812);
    expect(topLeft.cx - PIE_HALF).toBeGreaterThanOrEqual(0);
    expect(topLeft.cy - PIE_HALF).toBeGreaterThanOrEqual(0);

    const bottomRight = clampPieCenter(370, 710, 375, 720, 375, 812);
    expect(bottomRight.cx + PIE_HALF).toBeLessThanOrEqual(375);
    expect(bottomRight.cy + PIE_HALF).toBeLessThanOrEqual(720);
  });

  it("preserves center anchor when already safely inside viewport", () => {
    const res = clampPieCenter(600, 400, 1440, 820, 1440, 900);
    expect(res).toEqual({ cx: 600, cy: 400 });
  });

  it("builds valid SVG annular wedge path", () => {
    const d = annularSectorPath(PIE_HALF, PIE_HALF, 30, 102, -147, -33);
    expect(d).toMatch(/^M /);
    expect(d).toContain(`A 102 102`);
    expect(d).toContain(`A 30 30`);
    expect(d.endsWith("Z")).toBe(true);
    expect(PIE_SIZE).toBe(216);
  });
});

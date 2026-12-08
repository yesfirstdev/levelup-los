export const PIE_SIZE = 216;
export const PIE_HALF = PIE_SIZE / 2;
export const PIE_R_OUTER = 102;
export const PIE_R_INNER = 30;
export const PIE_LABEL_RADIUS = 67;
export const PIE_CLAMP_PAD = PIE_HALF + 10;

export function polarPoint(cx: number, cy: number, r: number, deg: number) {
  const rad = (deg * Math.PI) / 180;
  return {
    x: cx + r * Math.cos(rad),
    y: cy + r * Math.sin(rad),
  };
}

export function annularSectorPath(
  cx: number,
  cy: number,
  rInner: number,
  rOuter: number,
  startDeg: number,
  endDeg: number,
): string {
  const p1 = polarPoint(cx, cy, rOuter, startDeg);
  const p2 = polarPoint(cx, cy, rOuter, endDeg);
  const p3 = polarPoint(cx, cy, rInner, endDeg);
  const p4 = polarPoint(cx, cy, rInner, startDeg);
  const large = endDeg - startDeg > 180 ? 1 : 0;
  return [
    `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)}`,
    `A ${rOuter} ${rOuter} 0 ${large} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`,
    `L ${p3.x.toFixed(2)} ${p3.y.toFixed(2)}`,
    `A ${rInner} ${rInner} 0 ${large} 0 ${p4.x.toFixed(2)} ${p4.y.toFixed(2)}`,
    "Z",
  ].join(" ");
}

function clamp(v: number, lo: number, hi: number): number {
  if (hi <= lo) return (lo + hi) / 2;
  return Math.min(Math.max(v, lo), hi);
}

/** Clamps the screen-space center of the radial menu inside container + viewport bounds. */
export function clampPieCenter(
  anchorX: number,
  anchorY: number,
  containerWidth: number,
  containerHeight: number,
  viewportWidth?: number,
  viewportHeight?: number,
): { cx: number; cy: number } {
  const maxWidth =
    viewportWidth != null
      ? Math.min(containerWidth || viewportWidth, viewportWidth)
      : containerWidth || PIE_SIZE;
  const maxHeight =
    viewportHeight != null
      ? Math.min(containerHeight || viewportHeight, viewportHeight)
      : containerHeight || PIE_SIZE;

  const cx = clamp(anchorX, PIE_CLAMP_PAD, Math.max(PIE_CLAMP_PAD, maxWidth - PIE_CLAMP_PAD));
  const cy = clamp(anchorY, PIE_CLAMP_PAD, Math.max(PIE_CLAMP_PAD, maxHeight - PIE_CLAMP_PAD));
  return { cx, cy };
}

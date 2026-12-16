// The view maths for components/PanZoom.tsx, kept apart so it can be tested
// without a browser.

export const MIN_SCALE = 1;
export const MAX_SCALE = 8;

export interface View { scale: number; x: number; y: number }
export const IDENTITY: View = { scale: 1, x: 0, y: 0 };

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

/** The view after zooming by `factor` around the point (px, py) of the box. */
export function zoomAt(view: View, factor: number, px: number, py: number): View {
  const scale = clamp(view.scale * factor, MIN_SCALE, MAX_SCALE);
  if (scale === MIN_SCALE) return IDENTITY;
  const k = scale / view.scale;
  return { scale, x: px - (px - view.x) * k, y: py - (py - view.y) * k };
}

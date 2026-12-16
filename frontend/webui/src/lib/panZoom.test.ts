import { describe, expect, it } from 'vitest';
import { IDENTITY, MAX_SCALE, zoomAt } from './panZoom';

describe('zoomAt', () => {
  it('keeps the point under the cursor in place', () => {
    const v = zoomAt(IDENTITY, 2, 100, 50);
    // The content point (100, 50) maps back to the same screen point.
    expect(100 * v.scale + v.x).toBeCloseTo(100);
    expect(50 * v.scale + v.y).toBeCloseTo(50);
  });

  it('stops at the largest scale', () => {
    let v = IDENTITY;
    for (let i = 0; i < 20; i++) v = zoomAt(v, 2, 0, 0);
    expect(v.scale).toBe(MAX_SCALE);
  });

  it('goes back to the whole figure at 1x', () => {
    const v = zoomAt(zoomAt(IDENTITY, 3, 40, 40), 0.1, 10, 10);
    expect(v).toEqual(IDENTITY);
  });
});

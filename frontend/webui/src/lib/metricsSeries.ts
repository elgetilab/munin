/**
 * Prometheus range-query helpers for the admin Metrics tab.
 *
 * Lives here rather than beside the component that uses it because a
 * module that exports both a component and a plain function breaks React
 * Fast Refresh (react-refresh/only-export-components). They are pure
 * functions with their own tests, so a lib module is where they belong.
 */

import type { PromSeries } from './api';


/** One choice in the time-range picker. Each range is cut into slots of
 * `slotSeconds`, and every chart shows one value per slot: a count of what
 * happened in it, or a latency over it. 12 to 30 slots keeps bars readable. */
export interface TimeRange {
  label: string;
  /** PromQL duration of the whole range, for ranking over it (`$RANGE`). */
  range: string;
  /** PromQL duration of one slot (`$SLOT`), also the query step. */
  slot: string;
  slotSeconds: number;
  /** Number of slots shown. */
  slots: number;
  /** How a slot reads in a chart's unit, e.g. "per 15 min". */
  slotLabel: string;
}

export const TIME_RANGES: TimeRange[] = [
  { label: '1h', range: '1h', slot: '5m', slotSeconds: 300, slots: 12, slotLabel: 'per 5 min' },
  { label: '6h', range: '6h', slot: '15m', slotSeconds: 900, slots: 24, slotLabel: 'per 15 min' },
  { label: '24h', range: '24h', slot: '1h', slotSeconds: 3600, slots: 24, slotLabel: 'per hour' },
  { label: '7d', range: '7d', slot: '6h', slotSeconds: 21600, slots: 28, slotLabel: 'per 6 hours' },
  { label: '30d', range: '30d', slot: '1d', slotSeconds: 86400, slots: 30, slotLabel: 'per day' },
];

export interface QueryWindow {
  /** Unix seconds of the first and last evaluation, `slotSeconds` apart. */
  start: number;
  end: number;
  step: number;
}

/** The query window for a range: `slots` evaluations, the last at the end of
 * the slot that contains `now`. Prometheus evaluates `increase(m[$SLOT])` at
 * time t over (t - slot, t], so each point is the slot that ends at t, and the
 * last one is the slot still in progress.
 *
 * Slots end on local clock boundaries (a full 6 hours, local midnight) so a
 * daily bar is a calendar day where the admin is, not a UTC day. */
export function queryWindow(range: TimeRange, now: Date): QueryWindow {
  const step = range.slotSeconds;
  let end: number;
  if (step >= 3600) {
    const d = new Date(now);
    d.setMinutes(0, 0, 0);
    const hours = step / 3600;
    if (hours >= 24) {
      d.setHours(24);
    } else {
      d.setHours(Math.floor(d.getHours() / hours) * hours + hours);
    }
    end = Math.round(d.getTime() / 1000);
  } else {
    end = (Math.floor(now.getTime() / 1000 / step) + 1) * step;
  }
  return { start: end - (range.slots - 1) * step, end, step };
}

const pad = (n: number) => String(n).padStart(2, '0');
const hhmm = (d: Date) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
const monthDay = (d: Date) => d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
const weekday = (d: Date) => d.toLocaleDateString('en-US', { weekday: 'short' });

/** Axis tick for the slot that starts at `startTs`: the time of day for
 * ranges up to a day, weekday and hour for a week, the date for a month. */
export function formatSlotTick(startTs: number, slotSeconds: number): string {
  const d = new Date(startTs * 1000);
  if (slotSeconds >= 86400) return monthDay(d);
  if (slotSeconds >= 21600) return `${weekday(d)} ${hhmm(d)}`;
  return hhmm(d);
}

/** Tooltip heading for the slot that starts at `startTs`, with its date. */
export function formatSlotTitle(startTs: number, slotSeconds: number): string {
  const d = new Date(startTs * 1000);
  if (slotSeconds >= 86400) return `${weekday(d)}, ${monthDay(d)}`;
  const e = new Date((startTs + slotSeconds) * 1000);
  return `${monthDay(d)}, ${hhmm(d)} to ${hhmm(e)}`;
}

/** Flatten Prometheus matrix series into recharts-friendly rows.
 *
 * Prometheus returns one series per label combination, each with its
 * own list of timestamps. recharts wants rows where every series'
 * value at a given timestamp is a column. Rows are the union of the
 * `timestamps` given (every slot of the window, so a slot with no data
 * still takes its place on the axis) and those in the data. Missing
 * values are `null` (recharts skips them rather than zeroing).
 *
 * Each row's `time` is `formatTime(ts)` and `_ts` the timestamp itself. */
export function seriesToRows(
  series: PromSeries[],
  seriesLabel: string,
  timestamps: number[] = [],
  formatTime: (ts: number) => string = ts =>
    new Date(ts * 1000).toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false }),
): { rows: Array<Record<string, number | string | null>>; names: string[] } {
  const seriesNames: string[] = [];
  const tsBuckets = new Map<number, Record<string, number | null>>();
  for (const ts of timestamps) tsBuckets.set(ts, {});
  for (const s of series) {
    const name = s.metric[seriesLabel] || JSON.stringify(s.metric);
    if (!seriesNames.includes(name)) seriesNames.push(name);
    for (const [ts, valStr] of s.values) {
      const val = Number.parseFloat(valStr);
      const row = tsBuckets.get(ts) ?? {};
      row[name] = Number.isFinite(val) ? val : null;
      tsBuckets.set(ts, row);
    }
  }
  const sortedTs = Array.from(tsBuckets.keys()).sort((a, b) => a - b);
  const rows: Array<Record<string, number | string | null>> = sortedTs.map(ts => {
    const row: Record<string, number | string | null> = { time: formatTime(ts), _ts: ts };
    for (const name of seriesNames) {
      row[name] = tsBuckets.get(ts)?.[name] ?? null;
    }
    return row;
  });
  return { rows, names: seriesNames };
}

/** True when no series has a non-zero value anywhere: nothing happened, or
 * (for a latency) there were no calls to measure. */
export function isAllEmpty(rows: Array<Record<string, number | string | null>>, names: string[]): boolean {
  return rows.every(r => names.every(n => r[n] === null || r[n] === 0));
}

/**
 * A count or rate for a chart axis or tooltip. Small values keep two significant
 * figures, because a small lab's 0.004 calls/s is real traffic and must not read
 * as 0.00.
 */
export function formatMetricValue(v: number): string {
  if (v >= 1_000_000) return `${Number((v / 1_000_000).toPrecision(3))}M`;
  if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
  if (v >= 100) return v.toFixed(0);
  return String(Number(v.toPrecision(2)));
}

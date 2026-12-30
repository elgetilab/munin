import { useState, useEffect, useCallback, useMemo } from 'react';
import {
  LineChart, Line, BarChart, Bar, XAxis, YAxis, Tooltip,
  ResponsiveContainer, Legend, CartesianGrid,
} from 'recharts';
import { metricsQueryRange } from '../../lib/api';
import type { PromSeries } from '../../lib/api';
import {
  TIME_RANGES, formatMetricValue, formatSlotTick, formatSlotTitle,
  isAllEmpty, queryWindow, seriesToRows,
} from '../../lib/metricsSeries';
import type { QueryWindow, TimeRange } from '../../lib/metricsSeries';
import { ErrorNotice } from '../ui/ErrorNotice';
import { seriesColor } from '../../lib/chartPalette';


/**
 * MetricsTab -- in-house dashboard over the retrieval service's
 * Prometheus instance (P1 #12 + Bug 2026-06-02). Each panel issues a
 * range query through the admin-gated proxy on retrieval and renders
 * via recharts. PromQL strings live here in the same file as the
 * panel that consumes them so schema changes (renaming a label,
 * adding a purpose) move atomically with the dashboard.
 *
 * The selected range is cut into slots (12 to 30 of them, see
 * TIME_RANGES), and the count panels show how many events fell in each
 * slot as stacked bars. Per-second rates read as 0.004 at a lab's
 * traffic, so counts it is.
 */


const AUTO_REFRESH_MS = 30_000;

// Series colours come from --chart-1 to --chart-12 (src/styles/charts.css), and
// the chart's frame from the theme tokens, so a theme switch recolours the charts
// with no re-render. Recharts writes these strings into SVG attributes and inline
// styles, where var() resolves.
const GRID = 'var(--color-border)';
const AXIS = 'var(--color-text-secondary)';
const TOOLTIP_STYLE = {
  background: 'var(--color-bg-secondary)',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  fontSize: 12,
};
const TOOLTIP_LABEL_STYLE = { color: 'var(--color-text-primary)' };
// A long legend scrolls inside this height instead of squeezing the plot.
const LEGEND_STYLE = { fontSize: 11, maxHeight: 44, overflowY: 'auto' as const };

// ── Panel definitions ──────────────────────────────────────────────────────

interface PanelDef {
  id: string;
  title: string;
  description?: string;
  // PromQL. `$SLOT` is replaced by the slot length of the selected range
  // (5m, 15m, 1h, 6h, 1d) and `$RANGE` by the whole range (1h ... 30d).
  query: string;
  // Which label on the returned series becomes the legend / series
  // name. Empty string means "use all labels concat'd" (rare).
  seriesLabel: string;
  // 'count': events per slot, stacked bars. 'seconds': a latency, lines.
  // 'share': a part of a whole from 0 to 1, lines.
  kind: 'count' | 'seconds' | 'share';
  // What a count counts, shown as e.g. "calls per hour".
  unit?: string;
  // Shown when every value is zero or missing: nothing happened. For a share
  // only when every value is missing, because 0 % is a result.
  emptyText: string;
}

// The hosted fallback has its own cache, so it is left out.
const PROMPT_CACHE = (labels: string) =>
  `increase(munin_prompt_cache_tokens_total{${labels}model!~"claude.*"}[$SLOT])`;

const PANELS: PanelDef[] = [
  {
    id: 'vllm-calls',
    title: 'vLLM calls by purpose',
    description: 'vLLM calls in each time slot, broken down by call site.',
    query: 'sum by (purpose) (increase(munin_vllm_request_total[$SLOT]))',
    seriesLabel: 'purpose',
    kind: 'count',
    unit: 'calls',
    emptyText: 'No vLLM calls in this window.',
  },
  {
    id: 'vllm-outcomes',
    title: 'vLLM outcomes',
    description: 'Successful calls vs calls that failed after retries.',
    query: 'sum by (outcome) (increase(munin_vllm_request_total[$SLOT]))',
    seriesLabel: 'outcome',
    kind: 'count',
    unit: 'calls',
    emptyText: 'No vLLM calls in this window.',
  },
  {
    id: 'vllm-p95',
    title: 'vLLM latency p95 by purpose',
    description: 'p95 wall time of a successful vLLM call (retries not included). Gaps are slots with no calls.',
    query: 'histogram_quantile(0.95, sum by (purpose, le) (rate(munin_vllm_request_duration_seconds_bucket[$SLOT])))',
    seriesLabel: 'purpose',
    kind: 'seconds',
    emptyText: 'No vLLM calls in this window.',
  },
  {
    id: 'vllm-tokens',
    title: 'Tokens',
    description: 'Tokens billed across all call sites: prompt (read) and completion (written).',
    query: 'sum by (kind) (increase(munin_vllm_tokens_total[$SLOT]))',
    seriesLabel: 'kind',
    kind: 'count',
    unit: 'tokens',
    emptyText: 'No tokens billed in this window.',
  },
  {
    id: 'prompt-cache-share',
    title: 'Prompt read from the cache',
    description: 'Share of the prompt vLLM did not have to read again: the first call of a chat turn, its later calls, the wrap-up, and /v1 (api).',
    query: `sum by (call) (${PROMPT_CACHE('call!="other",state="cached",')}) / sum by (call) (${PROMPT_CACHE('call!="other",state!="unknown",')})`,
    seriesLabel: 'call',
    kind: 'share',
    emptyText: 'No cache figures in this window.',
  },
  {
    id: 'prompt-cache-tokens',
    title: 'Prompt tokens by cache state',
    description: 'cached: from the cache. uncached: read again. unknown: the server did not say.',
    query: `sum by (state) (${PROMPT_CACHE('')})`,
    seriesLabel: 'state',
    kind: 'count',
    unit: 'tokens',
    emptyText: 'No prompts in this window.',
  },
  {
    id: 'chat-turns',
    title: 'Chat turns by terminal_reason',
    description: 'How turns end: done, cancelled, max_turns, stream_error.',
    query: 'sum by (terminal_reason) (increase(munin_chat_turns_total[$SLOT]))',
    seriesLabel: 'terminal_reason',
    kind: 'count',
    unit: 'turns',
    emptyText: 'No chat turns in this window.',
  },
  {
    id: 'mcp-tool-calls',
    title: 'MCP tool calls (top 8)',
    description: 'MCP tool dispatches for the 8 busiest tools over the whole range.',
    // Ranked once over the range (`@ end()`), not per slot: topk at each
    // step picks a different set and the legend grows to every tool.
    query: 'sum by (name) (increase(munin_mcp_tool_total[$SLOT])) and on (name) topk(8, sum by (name) (increase(munin_mcp_tool_total[$RANGE] @ end())))',
    seriesLabel: 'name',
    kind: 'count',
    unit: 'calls',
    emptyText: 'No tool calls in this window.',
  },
  {
    id: 'mcp-tool-errors',
    title: 'MCP tool errors',
    description: 'MCP dispatches that returned an error, by tool.',
    query: 'sum by (name) (increase(munin_mcp_tool_total{outcome="error"}[$SLOT]))',
    seriesLabel: 'name',
    kind: 'count',
    unit: 'errors',
    emptyText: 'No tool errors in this window.',
  },
  {
    id: 'phantom-urls',
    title: 'Phantom URLs',
    description: 'Hallucinated artifact / paper URLs caught by the post-turn audit.',
    query: 'sum by (kind) (increase(munin_phantom_url_total[$SLOT]))',
    seriesLabel: 'kind',
    kind: 'count',
    unit: 'URLs',
    emptyText: 'None caught in this window.',
  },
];


// ── Components ─────────────────────────────────────────────────────────────

export function MetricsTab() {
  const [rangeIdx, setRangeIdx] = useState(1); // default 6h
  const [autoRefresh, setAutoRefresh] = useState(true);
  // One window per refresh, shared by every panel, so all charts have the
  // same slots on their x axes. A new window object is what makes the
  // panels query again.
  const [win, setWin] = useState<QueryWindow>(() => queryWindow(TIME_RANGES[1], new Date()));
  const range = TIME_RANGES[rangeIdx];
  const refresh = useCallback(() => setWin(queryWindow(range, new Date())), [range]);
  const selectRange = (i: number) => {
    setRangeIdx(i);
    setWin(queryWindow(TIME_RANGES[i], new Date()));
  };

  // Each panel's latest error, or null. When every panel fails the same way
  // (Prometheus is down), one banner replaces a copy of the message in each. The
  // panels stay mounted but draw nothing, so they keep querying and come back.
  const [panelErrors, setPanelErrors] = useState<Record<string, string | null>>({});
  const reportPanel = useCallback((id: string, err: string | null) => {
    setPanelErrors(prev => (prev[id] === err ? prev : { ...prev, [id]: err }));
  }, []);
  const firstError = panelErrors[PANELS[0].id];
  const sharedError = firstError && PANELS.every(p => panelErrors[p.id] === firstError) ? firstError : null;

  useEffect(() => {
    if (!autoRefresh) return;
    const id = setInterval(refresh, AUTO_REFRESH_MS);
    return () => clearInterval(id);
  }, [autoRefresh, refresh]);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div role="group" aria-label="Time range" className="flex items-center gap-1">
          {TIME_RANGES.map((r, i) => (
            <button
              key={r.label}
              onClick={() => selectRange(i)}
              aria-pressed={i === rangeIdx}
              className={`px-2 py-1 text-xs rounded-md cursor-pointer transition-colors ${
                i === rangeIdx
                  ? 'bg-bg-tertiary text-text-primary'
                  : 'text-text-secondary hover:bg-bg-tertiary hover:text-text-primary'
              }`}
            >
              {r.label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-3 text-xs text-text-secondary">
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={e => setAutoRefresh(e.target.checked)}
              className="cursor-pointer"
            />
            <span>Auto-refresh ({AUTO_REFRESH_MS / 1000}s)</span>
          </label>
          <button
            onClick={refresh}
            className="px-2 py-1 rounded-md text-text-secondary hover:bg-bg-tertiary hover:text-text-primary cursor-pointer"
            title="Refresh now"
          >
            Refresh
          </button>
        </div>
      </div>

      {sharedError && (
        <ErrorNotice
          message={`All charts failed to load: ${sharedError}`}
          onRetry={refresh}
        />
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {PANELS.map(panel => (
          <Panel
            key={panel.id}
            def={panel}
            range={range}
            win={win}
            collapsed={!!sharedError}
            onResult={reportPanel}
          />
        ))}
      </div>
    </div>
  );
}


// What a panel last loaded, and for which range. Data from another range is
// not drawn: switching ranges shows "Loading..." until the new data is in,
// while an auto-refresh of the same range swaps the numbers in place.
interface Loaded {
  rangeLabel: string;
  series: PromSeries[];
  err: string | null;
}

function Panel({
  def, range, win, collapsed, onResult,
}: {
  def: PanelDef;
  range: TimeRange;
  win: QueryWindow;
  collapsed: boolean;
  onResult: (id: string, err: string | null) => void;
}) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  useEffect(() => {
    // A response for a window that has since been replaced (the admin
    // switched range while a slow 30d query was out) is dropped.
    let cancelled = false;
    (async () => {
      let series: PromSeries[] = [];
      let err: string | null = null;
      try {
        const query = def.query.replaceAll('$SLOT', range.slot).replaceAll('$RANGE', range.range);
        const resp = await metricsQueryRange(
          query, new Date(win.start * 1000), new Date(win.end * 1000), win.step,
        );
        if (resp.status !== 'success') {
          throw new Error(resp.error || 'query failed');
        }
        series = resp.data.result;
      } catch (e) {
        err = e instanceof Error ? e.message : 'fetch failed';
      }
      if (cancelled) return;
      setLoaded({ rangeLabel: range.label, series, err });
      onResult(def.id, err);
    })();
    return () => { cancelled = true; };
  }, [def.id, def.query, range, win, onResult]);

  const current = loaded && loaded.rangeLabel === range.label ? loaded : null;

  const { rows, names } = useMemo(() => {
    const step = win.step;
    const slots: number[] = [];
    for (let ts = win.start; ts <= win.end; ts += step) slots.push(ts);
    // A point at t covers the slot (t - step, t], so it is labelled by the
    // slot's start.
    return seriesToRows(current?.series ?? [], def.seriesLabel, slots, ts => formatSlotTick(ts - step, step));
  }, [current, def.seriesLabel, win]);

  if (collapsed) return null;

  const unit = def.unit ? `${def.unit} ${range.slotLabel}` : undefined;

  return (
    <div className="bg-bg-secondary border border-border rounded-lg p-3">
      <div className="mb-2">
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="text-sm font-medium text-text-primary">{def.title}</h3>
          {unit && <span className="text-[11px] text-text-tertiary whitespace-nowrap">{unit}</span>}
        </div>
        {def.description && (
          <p className="text-xs text-text-secondary mt-0.5">{def.description}</p>
        )}
      </div>
      <div className="h-56">
        {!current ? (
          <div className="h-full flex items-center justify-center text-text-secondary text-xs">
            Loading...
          </div>
        ) : current.err ? (
          <div className="h-full flex items-center justify-center text-error text-xs px-2 text-center">
            {current.err}
          </div>
        ) : (def.kind === 'share' ? names.every(n => rows.every(r => r[n] === null)) : isAllEmpty(rows, names)) ? (
          // Prometheus returns no series for a counter that never moved in
          // the window (no tool errors, say), so empty means "none", not
          // "broken".
          <div className="h-full flex items-center justify-center text-text-secondary text-xs">
            {def.emptyText}
          </div>
        ) : (
          <ChartFor def={def} rows={rows} names={names} slotSeconds={win.step} />
        )}
      </div>
    </div>
  );
}


function formatSeconds(v: number): string {
  return v >= 1 ? `${v.toFixed(1)}s` : `${(v * 1000).toFixed(0)}ms`;
}

// increase() extrapolates to the slot edges, so a slot with 3 calls can read
// 2.96. Whole numbers are what was meant; fractions under 1 stay visible.
function formatCount(v: number): string {
  return formatMetricValue(v < 1 ? v : Math.round(v));
}

const formatShare = (v: number) => `${Math.round(v * 100)}%`;

const FORMATTERS = { count: formatCount, seconds: formatSeconds, share: formatShare };

function ChartFor({
  def, rows, names, slotSeconds,
}: {
  def: PanelDef;
  rows: Array<Record<string, number | string | null>>;
  names: string[];
  slotSeconds: number;
}) {
  const yFormatter = FORMATTERS[def.kind];

  const tooltipFormatter = (v: unknown) => {
    const value = yFormatter(typeof v === 'number' ? v : Number.parseFloat(String(v)));
    return def.unit ? `${value} ${def.unit}` : value;
  };
  // The tooltip names the slot in full, with its date.
  const tooltipLabel = (_: unknown, payload: ReadonlyArray<{ payload?: { _ts?: number } }>) => {
    const ts = payload?.[0]?.payload?._ts;
    return typeof ts === 'number' ? formatSlotTitle(ts - slotSeconds, slotSeconds) : '';
  };

  const xAxis = (
    <XAxis
      dataKey="time"
      stroke={AXIS}
      fontSize={10}
      tickLine={false}
      axisLine={false}
      interval="preserveStartEnd"
      minTickGap={12}
    />
  );
  const yAxis = (
    <YAxis
      stroke={AXIS}
      fontSize={10}
      tickFormatter={yFormatter}
      tickLine={false}
      axisLine={false}
      width={45}
      allowDecimals={def.kind !== 'count'}
      domain={def.kind === 'share' ? [0, 1] : undefined}
    />
  );

  if (def.kind === 'count') {
    return (
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} margin={{ top: 5, right: 5, left: -10, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke={GRID} vertical={false} />
          {xAxis}
          {yAxis}
          <Tooltip
            contentStyle={TOOLTIP_STYLE}
            labelStyle={TOOLTIP_LABEL_STYLE}
            formatter={tooltipFormatter}
            labelFormatter={tooltipLabel}
            cursor={{ fill: 'var(--color-bg-tertiary)' }}
          />
          <Legend wrapperStyle={LEGEND_STYLE} />
          {names.map((name, i) => (
            <Bar key={name} dataKey={name} stackId="slot" fill={seriesColor(i)} isAnimationActive={false} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    );
  }

  return (
    <ResponsiveContainer width="100%" height="100%">
      <LineChart data={rows} margin={{ top: 5, right: 5, left: -10, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={GRID} vertical={false} />
        {xAxis}
        {yAxis}
        <Tooltip
          contentStyle={TOOLTIP_STYLE}
          labelStyle={TOOLTIP_LABEL_STYLE}
          formatter={tooltipFormatter}
          labelFormatter={tooltipLabel}
        />
        <Legend wrapperStyle={LEGEND_STYLE} />
        {names.map((name, i) => (
          <Line
            key={name}
            // Straight segments: a curve would draw latencies between
            // slots that were never measured.
            type="linear"
            dataKey={name}
            stroke={seriesColor(i)}
            // Dots, so a slot with calls on both sides empty still shows.
            dot={{ r: 2, fill: seriesColor(i), strokeWidth: 0 }}
            strokeWidth={2}
            connectNulls={false}
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}

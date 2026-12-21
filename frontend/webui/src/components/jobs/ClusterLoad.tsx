// "Cluster load" on the Compute list: per node, the CPUs and memory SLURM has
// handed out and what the GPUs hold, plus how many jobs run and wait. Read
// every 30 s while the page is visible, at once when it comes back. When the
// first read fails (an older backend, the broker down) it shows nothing and
// keeps trying quietly: the page works without it. Once a snapshot shows, a
// single failed read keeps it (no layout jump on a blip); it goes only after
// STALE_AFTER_FAILURES failed reads in a row.

import { useEffect, useRef, useState } from 'react';
import { fetchClusterLoad } from '../../lib/jobsApi';
import { formatGb, meterTone, nodeUnavailable } from '../../lib/jobsFormat';
import type { ClusterLoad, ClusterNode } from '../../lib/jobsTypes';
import { usePolling } from './jobsHooks';
import { CARD } from './jobsUi';

export const CLUSTER_POLL_MS = 30_000;
export const STALE_AFTER_FAILURES = 3;

function percent(used: number, total: number): number {
  if (!(total > 0)) return 0;
  return Math.min(100, Math.max(0, Math.round((used / total) * 100)));
}

function isSnapshot(v: unknown): v is ClusterLoad {
  return !!v && typeof v === 'object' && Array.isArray((v as ClusterLoad).nodes);
}

function hhmm(iso: string): string | null {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return null;
  return new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
}

export function ClusterLoadCard() {
  const [load, setLoad] = useState<ClusterLoad | null>(null);
  const failures = useRef(0);
  const mounted = useRef(true);

  const read = () => {
    const failed = () => {
      if (!mounted.current) return;
      failures.current += 1;
      if (failures.current >= STALE_AFTER_FAILURES) setLoad(null);
    };
    fetchClusterLoad()
      .then(l => {
        if (!mounted.current) return;
        if (!isSnapshot(l)) { failed(); return; }
        failures.current = 0;
        setLoad(l);
      })
      .catch(failed);
  };

  useEffect(() => {
    mounted.current = true;
    read();
    return () => { mounted.current = false; };
  }, []);

  usePolling(read, CLUSTER_POLL_MS);

  if (!load || load.nodes.length === 0) return null;

  const nodes = [...load.nodes].sort((a, b) => Number(b.compute) - Number(a.compute));
  const updated = hhmm(load.updated_at);

  return (
    <section aria-labelledby="cluster-load-title" className={`${CARD} px-4 py-3`}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h3 id="cluster-load-title" className="text-sm font-semibold text-text-primary">Cluster load</h3>
        <p className="text-xs text-text-secondary">
          {load.jobs_running} running, {load.jobs_pending} waiting on the cluster
          {updated && <span className="whitespace-nowrap"> · updated {updated}</span>}
        </p>
      </div>
      <ul className="mt-2 divide-y divide-border">
        {nodes.map(node => <NodeRow key={node.name} node={node} />)}
      </ul>
    </section>
  );
}

function NodeRow({ node }: { node: ClusterNode }) {
  const gpus = node.gpus;
  const gpuUsed = gpus?.reduce((s, g) => s + g.mem_used_mb, 0) ?? 0;
  const gpuTotal = gpus?.reduce((s, g) => s + g.mem_total_mb, 0) ?? 0;
  const gpusInUse = `${node.gpus_alloc} of ${node.gpus_total}`;
  const off = nodeUnavailable(node.state);

  return (
    <li className="py-2.5 first:pt-1.5 last:pb-1">
      <div className="flex flex-wrap items-baseline gap-x-2 mb-1.5">
        <span className="text-sm font-medium text-text-primary">{node.name}</span>
        {off && (
          <span className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium whitespace-nowrap ${off.tone}`}>
            {off.label}
          </span>
        )}
        {node.compute && <span className="text-xs text-text-secondary">Compute jobs run here</span>}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-x-5 gap-y-2">
        <Meter
          dim={!!off}
          node={node.name}
          label="CPUs"
          used={node.cpus_alloc}
          total={node.cpus_total}
          value={`${node.cpus_alloc} / ${node.cpus_total} cores`}
        />
        <Meter
          dim={!!off}
          node={node.name}
          label="Memory"
          used={node.mem_alloc_mb}
          total={node.mem_total_mb}
          value={`${formatGb(node.mem_alloc_mb)} / ${formatGb(node.mem_total_mb)} GB`}
        />
        {node.gpus_total > 0 && (gpus && gpus.length > 0 && gpuTotal > 0 ? (
          <Meter
            dim={!!off}
            node={node.name}
            label="GPU memory"
            used={gpuUsed}
            total={gpuTotal}
            value={`${formatGb(gpuUsed)} / ${formatGb(gpuTotal)} GB`}
            note={`${gpusInUse} GPUs in use`}
          />
        ) : (
          <div className="text-xs">
            <span className="text-text-secondary">GPUs</span>
            <span className="block text-text-primary tabular-nums mt-0.5">{gpusInUse} in use</span>
          </div>
        ))}
      </div>
    </li>
  );
}

function Meter({ node, label, used, total, value, note, dim }: {
  node: string; label: string; used: number; total: number; value: string; note?: string;
  /** The node takes no jobs: fade the bar, so an empty one does not read as free. */
  dim?: boolean;
}) {
  const pct = percent(used, total);
  return (
    <div className="min-w-0 text-xs">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-text-secondary">{label}</span>
        <span className="text-text-primary tabular-nums whitespace-nowrap">{value}</span>
      </div>
      <div
        role="meter"
        aria-label={`${label} on ${node}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-valuetext={`${pct}% (${value})`}
        className={`mt-1 h-1.5 w-full rounded-full bg-bg-tertiary overflow-hidden${dim ? ' opacity-50' : ''}`}
      >
        <div className={`h-full rounded-full transition-all ${meterTone(pct)}`} style={{ width: `${pct}%` }} />
      </div>
      {note && <p className="mt-1 text-text-secondary">{note}</p>}
    </div>
  );
}

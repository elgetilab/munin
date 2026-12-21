// An ended job's files: results, log and inputs, each to download, the lot as
// a zip, and small text, CSV and image files to look at in place.

import { useEffect, useState } from 'react';
import { apiFetch } from '../../lib/api';
import { fetchJobFiles, jobFileUrl, jobZipUrl } from '../../lib/jobsApi';
import { CSV_ROWS, formatBytes, parseCsv, previewKind } from '../../lib/jobsFormat';
import type { PreviewKind } from '../../lib/jobsFormat';
import type { JobFile, JobFileList } from '../../lib/jobsTypes';
import { ErrorNotice } from '../ui/ErrorNotice';
import { CARD, SECONDARY } from './jobsUi';

const AREAS: { prefix: string; title: string }[] = [
  { prefix: 'work/', title: 'Results' },
  { prefix: 'out/', title: 'Log and exit code' },
  { prefix: 'in/', title: 'Inputs' },
];

export function JobFiles({ jobId }: { jobId: string }) {
  const [list, setList] = useState<JobFileList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [open, setOpen] = useState<JobFile | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchJobFiles(jobId)
      .then(l => { if (!cancelled) { setList(l); setError(null); } })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Could not list the files.'); });
    return () => { cancelled = true; };
  }, [jobId, attempt]);

  return (
    <section aria-labelledby={`files-${jobId}`} className={`${CARD} p-4`}>
      <div className="flex flex-wrap items-center gap-2 mb-3">
        <h3 id={`files-${jobId}`} className="text-sm font-semibold text-text-primary flex-1">Files</h3>
        <a href={jobZipUrl(jobId, 'results')} download className={`${SECONDARY} text-xs`}>Download results (zip)</a>
        <a href={jobZipUrl(jobId, 'all')} download className={`${SECONDARY} text-xs`}>Everything (zip)</a>
      </div>
      {error && <ErrorNotice message={error} onRetry={() => setAttempt(a => a + 1)} />}
      {!list && !error && <p className="text-sm text-text-secondary">Loading the files...</p>}
      {list && (
        <div className="space-y-4">
          {list.truncated && <p className="text-xs text-text-secondary">Only the first {list.files.length} files are listed. The zip has them all.</p>}
          {AREAS.map(area => {
            const files = list.files.filter(f => f.path.startsWith(area.prefix));
            if (area.prefix === 'work/' && files.length === 0) {
              return (
                <div key={area.prefix}>
                  <h4 className="text-xs font-medium text-text-secondary mb-1">{area.title}</h4>
                  <p className="text-sm text-text-secondary">The job wrote nothing to /work.</p>
                </div>
              );
            }
            if (files.length === 0) return null;
            return (
              <div key={area.prefix}>
                <h4 className="text-xs font-medium text-text-secondary mb-1">{area.title}</h4>
                <ul aria-label={area.title} className="divide-y divide-border border border-border rounded-lg">
                  {files.map(f => {
                    const kind = previewKind(f);
                    const rel = f.path.slice(area.prefix.length);
                    return (
                      <li key={f.path}>
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm">
                          <span className="flex-1 min-w-0 truncate font-mono text-xs text-text-primary">{rel}</span>
                          <span className="text-xs text-text-secondary tabular-nums">{formatBytes(f.size)}</span>
                          {kind && (
                            <button
                              type="button"
                              onClick={() => setOpen(open?.path === f.path ? null : f)}
                              aria-expanded={open?.path === f.path}
                              aria-label={`${open?.path === f.path ? 'Hide' : 'Show'} ${rel}`}
                              className="text-xs text-accent hover:underline cursor-pointer"
                            >{open?.path === f.path ? 'Hide' : 'Show'}</button>
                          )}
                          <a href={jobFileUrl(jobId, f.path)} download aria-label={`Download ${rel}`} className="text-xs text-accent hover:underline">Download</a>
                        </div>
                        {open?.path === f.path && kind && <Preview jobId={jobId} file={f} kind={kind} />}
                      </li>
                    );
                  })}
                </ul>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

function Preview({ jobId, file, kind }: { jobId: string; file: JobFile; kind: PreviewKind }) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (kind === 'image') return;
    let cancelled = false;
    apiFetch(jobFileUrl(jobId, file.path, true), { credentials: 'include' })
      .then(async res => {
        if (!res.ok) throw new Error(`Could not open the file (${res.status}).`);
        const body = await res.text();
        if (!cancelled) setText(body);
      })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Could not open the file.'); });
    return () => { cancelled = true; };
  }, [jobId, file.path, kind]);

  const shell = 'border-t border-border bg-bg-primary px-3 py-3';
  if (kind === 'image') {
    return (
      <div className={shell}>
        <img src={jobFileUrl(jobId, file.path, true)} alt={file.path.split('/').pop() ?? ''} className="max-w-full max-h-96 mx-auto" />
      </div>
    );
  }
  if (error) return <div className={shell}><ErrorNotice message={error} /></div>;
  if (text === null) return <div className={`${shell} text-sm text-text-secondary`}>Loading...</div>;
  if (kind === 'csv') {
    const rows = parseCsv(text, file.path.toLowerCase().endsWith('.tsv'));
    const [head, ...body] = rows;
    return (
      <div className={`${shell} overflow-auto max-h-96`}>
        <table className="text-xs border-collapse">
          {head && (
            <thead>
              <tr>{head.map((c, i) => <th key={i} className="px-2 py-1 border border-border text-left font-medium text-text-primary bg-bg-secondary">{c}</th>)}</tr>
            </thead>
          )}
          <tbody>
            {body.map((r, i) => (
              <tr key={i}>{r.map((c, j) => <td key={j} className="px-2 py-1 border border-border text-text-primary tabular-nums">{c}</td>)}</tr>
            ))}
          </tbody>
        </table>
        {rows.length >= CSV_ROWS && <p className="text-xs text-text-secondary mt-2">The first {CSV_ROWS} rows. Download the file for the rest.</p>}
      </div>
    );
  }
  return (
    <pre className={`${shell} max-h-96 overflow-auto text-xs font-mono text-text-primary whitespace-pre-wrap break-words`}>{text}</pre>
  );
}

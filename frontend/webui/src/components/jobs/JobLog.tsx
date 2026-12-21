// The live log: the tail first, then what was added since, every 3 s, until the
// job has ended and the whole log is read (eof). Rests while the page is hidden.

import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { fetchJobLog, jobFileUrl } from '../../lib/jobsApi';
import { formatBytes } from '../../lib/jobsFormat';
import { ErrorNotice } from '../ui/ErrorNotice';
import { usePolling } from './jobsHooks';
import { CARD } from './jobsUi';

export const LOG_POLL_MS = 3000;
// What the page keeps of a long log; the full log is a download.
const KEEP_CHARS = 512 * 1024;

export function JobLog({ jobId, ended, downloadable }: {
  jobId: string;
  /** The job has ended: polling stops at eof. */
  ended: boolean;
  /** The log file can be downloaded (an ended job). */
  downloadable: boolean;
}) {
  const [text, setText] = useState('');
  const [next, setNext] = useState<number | null>(null);
  const [size, setSize] = useState(0);
  const [eof, setEof] = useState(false);
  const [cut, setCut] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const busy = useRef(false);
  const box = useRef<HTMLPreElement>(null);
  const stick = useRef(true);

  // The tail, once (and again on Retry).
  useEffect(() => {
    let cancelled = false;
    busy.current = true;
    fetchJobLog(jobId)
      .then(chunk => {
        if (cancelled) return;
        setText(chunk.text);
        setCut(chunk.from > 0);
        setNext(chunk.next);
        setSize(chunk.size);
        setEof(chunk.eof);
        setError(null);
      })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Could not read the log.'); })
      .finally(() => { busy.current = false; });
    return () => { cancelled = true; };
  }, [jobId, attempt]);

  const more = async () => {
    if (busy.current || next === null || eof) return;
    busy.current = true;
    try {
      const chunk = await fetchJobLog(jobId, next);
      setNext(chunk.next);
      setSize(chunk.size);
      setEof(chunk.eof);
      setError(null);
      if (chunk.text) {
        setText(t => {
          const joined = t + chunk.text;
          if (joined.length <= KEEP_CHARS) return joined;
          setCut(true);
          return joined.slice(joined.length - KEEP_CHARS);
        });
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not read the log.');
    } finally {
      busy.current = false;
    }
  };

  // While the job runs, and once more after it ended, until the log is read.
  usePolling(() => { void more(); }, next !== null && !eof && !error ? LOG_POLL_MS : null);
  // An ended job is read to its end at once rather than one poll later.
  useEffect(() => {
    if (ended && next !== null && !eof && !error) void more();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ended]);

  useLayoutEffect(() => {
    if (stick.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [text]);

  return (
    <section aria-labelledby={`log-${jobId}`} className={`${CARD} p-4`}>
      <div className="flex flex-wrap items-center gap-3 mb-2">
        <h3 id={`log-${jobId}`} className="text-sm font-semibold text-text-primary flex-1">Log</h3>
        <span className="text-xs text-text-secondary">
          {formatBytes(size)}{!ended ? ' · updates every few seconds' : ''}
        </span>
        {downloadable && size > 0 && (
          <a href={jobFileUrl(jobId, 'out/log.txt')} download className="text-xs text-accent hover:underline">Download log</a>
        )}
      </div>
      {cut && <p className="text-xs text-text-secondary mb-1">Only the end of the log is shown.</p>}
      {error && <ErrorNotice message={error} onRetry={() => { setError(null); if (next === null) setAttempt(a => a + 1); }} className="mb-2" />}
      <pre
        ref={box}
        role="log"
        aria-label="Job log"
        tabIndex={0}
        onScroll={e => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        }}
        className="max-h-96 min-h-24 overflow-auto rounded-lg bg-bg-primary border border-border p-3 text-xs leading-relaxed font-mono text-text-primary whitespace-pre-wrap break-words"
      >
        {text || (next === null && !error ? 'Loading the log...' : 'Nothing in the log yet.')}
      </pre>
    </section>
  );
}

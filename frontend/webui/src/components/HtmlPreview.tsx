import { useEffect, useMemo, useRef, useState } from 'react';
import {
  buildHtmlPreviewDocument,
  describeBlocked,
  findLibraries,
  loadLibraries,
  openableLink,
  parsePreviewMessage,
  previewLinkAddress,
  versionNotes,
  type PreviewLibrary,
} from '../lib/htmlPreview';

interface HtmlPreviewProps {
  html: string;
  title: string;
  className?: string;
}

// What the page could not do, shown under the frame so a blank or broken
// preview says why (plan 1.1).
interface Problems {
  blocked: string[];
  errors: string[];
}

const NO_PROBLEMS: Problems = { blocked: [], errors: [] };

/** A model-written web page, running in a sandboxed frame with no network. */
export function HtmlPreview({ html, title, className = '' }: HtmlPreviewProps) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  const uses = useMemo(() => findLibraries(html), [html]);
  const wanted = useMemo(() => [...new Set(uses.map(u => u.library))].sort() as PreviewLibrary[], [uses]);
  const wantedKey = wanted.join(',');
  const [libs, setLibs] = useState<{ key: string; code: Partial<Record<PreviewLibrary, string>> } | null>(null);
  const [libError, setLibError] = useState<string | null>(null);
  // Problems and the pending link belong to one document; a new one starts clean.
  const [report, setReport] = useState<{ doc: string; problems: Problems; link: string | null; navigated: boolean } | null>(null);
  const [run, setRun] = useState(0);

  useEffect(() => {
    if (!wantedKey) return;
    let cancelled = false;
    loadLibraries(wantedKey.split(',') as PreviewLibrary[])
      .then(code => { if (!cancelled) { setLibs({ key: wantedKey, code }); setLibError(null); } })
      .catch(() => { if (!cancelled) setLibError('Could not load the chart library for this page.'); });
    return () => { cancelled = true; };
  }, [wantedKey]);

  const ready = !wantedKey || libs?.key === wantedKey;
  const doc = useMemo(
    () => (ready ? buildHtmlPreviewDocument(html, libs?.key === wantedKey ? libs.code : {}) : null),
    [ready, html, libs, wantedKey],
  );
  const current = report && report.doc === doc ? report : null;
  const problems = current?.problems ?? NO_PROBLEMS;
  const pendingLink = current?.link ?? null;

  useEffect(() => {
    if (!doc) return;
    const update = (change: (r: { problems: Problems; link: string | null; navigated: boolean }) => Partial<{ problems: Problems; link: string | null; navigated: boolean }>) => {
      setReport(prev => {
        const base = prev && prev.doc === doc ? prev : { doc, problems: NO_PROBLEMS, link: null, navigated: false };
        return { ...base, ...change(base) };
      });
    };
    const onMessage = (event: MessageEvent) => {
      // Only this frame's own window counts. Its origin is opaque, so there is
      // no origin to compare.
      if (event.source !== frameRef.current?.contentWindow) return;
      const msg = parsePreviewMessage(event.data);
      if (!msg) return;
      if (msg.type === 'blocked') {
        const what = describeBlocked(msg.url);
        update(r => r.problems.blocked.includes(what) || r.problems.blocked.length >= 5 ? {} : { problems: { ...r.problems, blocked: [...r.problems.blocked, what] } });
      } else if (msg.type === 'error') {
        update(r => r.problems.errors.length >= 5 ? {} : { problems: { ...r.problems, errors: [...r.problems.errors, msg.message] } });
      } else {
        update(() => ({ link: previewLinkAddress(msg) }));
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [doc]);

  // A srcdoc frame loads once. A second load means the page sent its own frame
  // somewhere else (location.href = ...), which the sandbox cannot stop: put
  // the page back and say so.
  const loads = useRef(0);
  const onLoad = () => {
    loads.current += 1;
    if (loads.current > 1 && doc) {
      setReport(prev => ({ ...(prev && prev.doc === doc ? prev : { doc, problems: NO_PROBLEMS, link: null }), navigated: true }));
      loads.current = 0;
      setRun(n => n + 1);
    }
  };

  const notes = [
    ...versionNotes(uses),
    ...problems.blocked.map(b => `Blocked ${b}: previews have no network`),
  ];
  const linkTarget = pendingLink ? openableLink(pendingLink) : null;

  return (
    <div data-testid="html-preview" className={`flex flex-col min-h-0 ${className}`}>
      {libError ? (
        <div role="alert" className="text-sm text-error py-4">{libError}</div>
      ) : !doc ? (
        <div role="status" aria-busy="true" className="flex-1 min-h-[16rem] flex items-center justify-center text-xs text-text-secondary">
          Loading {wanted.map(l => (l === 'plotly' ? 'Plotly' : 'Chart.js')).join(' and ')}...
        </div>
      ) : (
        <iframe
          key={`${run}`}
          ref={frameRef}
          data-testid="html-preview-frame"
          title={title}
          srcDoc={doc}
          sandbox="allow-scripts"
          referrerPolicy="no-referrer"
          onLoad={onLoad}
          className="flex-1 w-full min-h-[24rem] border-0 rounded bg-white"
        />
      )}
      <div aria-live="polite" className="empty:hidden mt-2 space-y-1">
        {current?.navigated && (
          <p className="text-[11px] text-text-secondary">This page tried to open another address inside the preview, so it was reloaded.</p>
        )}
        {notes.map(n => <p key={n} className="text-[11px] text-text-secondary wrap-anywhere">{n}</p>)}
        {problems.errors.length > 0 && (
          <p className="text-[11px] text-text-secondary wrap-anywhere" title={problems.errors.join('\n')}>
            {problems.errors.length === 1 ? '1 script error' : `${problems.errors.length} script errors`}: {problems.errors[0]}
          </p>
        )}
        {pendingLink && (
          <div data-testid="preview-link" className="flex flex-wrap items-center gap-2 rounded border border-border bg-bg-tertiary px-3 py-2 text-xs">
            {linkTarget ? (
              <>
                <span className="text-text-secondary">Open</span>
                <span className="min-w-0 flex-1 text-text-primary wrap-anywhere">{linkTarget}</span>
                <button
                  type="button"
                  onClick={() => {
                    window.open(linkTarget, '_blank', 'noopener,noreferrer');
                    setReport(r => (r ? { ...r, link: null } : r));
                  }}
                  className="px-2 py-1 bg-accent text-bg-primary rounded font-medium hover:bg-accent-hover cursor-pointer"
                >
                  Open in new tab
                </button>
              </>
            ) : (
              <span className="min-w-0 flex-1 text-text-secondary">This link cannot be opened from a preview.</span>
            )}
            <button
              type="button"
              onClick={() => setReport(r => (r ? { ...r, link: null } : r))}
              className="px-2 py-1 text-text-secondary hover:text-text-primary cursor-pointer"
            >
              {linkTarget ? 'Cancel' : 'Dismiss'}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

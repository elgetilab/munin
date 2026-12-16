import { useEffect } from 'react';
import { useUiStore } from '../stores/uiStore';
import { mayOpenArtifact } from '../lib/artifactDraft';

// Below xl the artifact panel covers the chat, so it does not open by itself
// while the model is still writing. This bar says a document or page is ready
// instead (plan Phase 3 item 6). It sits in the column above the composer,
// never over it, and goes away after a while or when the user scrolls.

export const NOTICE_MS = 8000;

export function PreviewReadyNotice() {
  const notice = useUiStore(s => s.previewNotice);
  const setNotice = useUiStore(s => s.setPreviewNotice);
  const panelOpen = useUiStore(s => s.artifactPanelOpen);

  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(null), NOTICE_MS);
    // The user's own scrolling only: the transcript scrolls itself while a
    // reply streams, which must not take the bar away.
    const dismiss = () => setNotice(null);
    window.addEventListener('wheel', dismiss, { passive: true, capture: true });
    window.addEventListener('touchmove', dismiss, { passive: true, capture: true });
    return () => {
      clearTimeout(timer);
      window.removeEventListener('wheel', dismiss, { capture: true });
      window.removeEventListener('touchmove', dismiss, { capture: true });
    };
  }, [notice, setNotice]);

  if (!notice || panelOpen) return null;

  const open = () => {
    if (!mayOpenArtifact(notice.id)) return;
    const ui = useUiStore.getState();
    ui.setKnowledgePanelOpen(false);
    ui.setSelectedArtifactId(notice.id);
    ui.setArtifactPanelOpen(true);
    setNotice(null);
  };

  return (
    <div className="px-3 md:px-4 pb-2 xl:hidden">
      <div
        role="status"
        data-testid="preview-ready"
        className="mx-auto max-w-3xl flex items-center gap-2 rounded-lg border border-border bg-bg-secondary px-3 py-1.5 shadow-sm"
      >
        <span className="min-w-0 flex-1 text-sm text-text-primary truncate">
          <span className="text-text-secondary">Preview ready: </span>{notice.title}
        </span>
        <button
          type="button"
          onClick={open}
          className="shrink-0 min-h-11 px-3 text-sm font-medium text-accent hover:text-accent-hover cursor-pointer"
        >
          Open
        </button>
        <button
          type="button"
          aria-label="Dismiss"
          onClick={() => setNotice(null)}
          className="shrink-0 w-11 h-11 -mr-2 flex items-center justify-center text-text-secondary hover:text-text-primary cursor-pointer"
        >
          <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18" /></svg>
        </button>
      </div>
    </div>
  );
}

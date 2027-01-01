import { useMemo, useRef, useState } from 'react';
import type { CSSProperties, MouseEvent, ReactNode } from 'react';
import type { TagCatalog, TagChip } from '../lib/types';
import { isModifiedClick } from '../lib/nav';
import { appUrl, pushUrl } from '../lib/base';
import { useUiStore } from '../stores/uiStore';
import { useHistoryLayer } from '../hooks/useHistoryLayer';
import { useBelowMd, useBelowXl, useModal } from '../hooks/useModal';
import { useDragToDismiss } from '../hooks/useDragToDismiss';
import type { DragRelease } from '../hooks/useDragToDismiss';
import { CloseIcon } from './ui/icons';
import { SCRIM } from './ui/themeClasses';
import { PRODUCT } from '../lib/product';

interface KnowledgePanelProps {
  catalog: TagCatalog;
  activeTags: TagChip[];
  onTagsChange: (tags: TagChip[]) => void;
  // P2 #26 commit 2: onClose dropped; pulled from uiStore directly.
}

// Topics are a long list. Above this many, a filter beats paging through them.
const TOPIC_FILTER_THRESHOLD = 20;

// On a phone the panel is a bottom sheet: it opens at about 60% of the screen,
// drags up to full height and drags down to close (D1, 2026-12-22).
const SHEET_HALF = '60dvh';
const SHEET_FULL = 'calc(100dvh - env(safe-area-inset-top) - 1rem)';
// How far past its resting height a drag must go to change it, and how far a
// drag down from half height closes the sheet (a share of its height).
const SHEET_SNAP_PX = 60;
const SHEET_CLOSE_SHARE = 0.3;

/** Height and offset of the phone sheet, at rest (drag 0) or under a finger. */
function sheetStyle(full: boolean, drag: number, dragging: boolean): CSSProperties {
  const base = full ? SHEET_FULL : SHEET_HALF;
  // Up grows it to full height; down shrinks it to half, then slides it away.
  return {
    height: `max(${SHEET_HALF}, min(${SHEET_FULL}, calc(${base} - ${drag}px)))`,
    transform: drag > 0 ? `translateY(max(0px, calc(${drag}px - (${base} - ${SHEET_HALF}))))` : undefined,
    transition: dragging ? 'none' : undefined,
  };
}

function Section({ title, defaultOpen, empty, children }: { title: string; defaultOpen?: boolean; empty?: string; children: ReactNode }) {
  const [open, setOpen] = useState(defaultOpen ?? false);
  // Nothing to open: say so on the row instead of expanding to nothing.
  if (empty) {
    return (
      <div className="border-b border-border last:border-b-0 flex items-center justify-between px-4 py-3 text-sm">
        <span className="font-medium text-text-primary">{title}</span>
        <span className="text-xs text-text-secondary">{empty}</span>
      </div>
    );
  }
  return (
    <div className="border-b border-border last:border-b-0">
      <button
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="w-full flex items-center justify-between px-4 py-3 text-sm font-medium text-text-primary hover:bg-bg-tertiary transition-colors cursor-pointer"
      >
        {title}
        <svg
          aria-hidden="true"
          width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"
          className={`transition-transform ${open ? 'rotate-180' : ''}`}
        >
          <polyline points="6 9 12 15 18 9" />
        </svg>
      </button>
      {open && <div className="px-4 pb-3">{children}</div>}
    </div>
  );
}

function TagRow({ label, count, active, activeClass, title, onToggle }: {
  label: string;
  count: number;
  active: boolean;
  activeClass: string;
  title?: string;
  onToggle: () => void;
}) {
  // An active row stays usable, so a filter on an emptied tag can still be removed.
  const disabled = count === 0 && !active;
  return (
    <button
      aria-pressed={active}
      disabled={disabled}
      onClick={onToggle}
      title={disabled ? 'No papers uploaded yet' : title}
      className={`flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs text-left transition-colors ${
        active ? `${activeClass} cursor-pointer` :
        disabled ? 'text-text-secondary/50 cursor-not-allowed' :
        'text-text-secondary hover:bg-bg-tertiary hover:text-text-primary cursor-pointer'
      }`}
    >
      {active && (
        <svg aria-hidden="true" data-testid="tag-check" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" className="flex-shrink-0">
          <polyline points="20 6 9 17 4 12" />
        </svg>
      )}
      <span className="flex-1 truncate">{label}</span>
      <span className="text-[10px] tabular-nums">{count.toLocaleString()}</span>
    </button>
  );
}

export function KnowledgePanel({ catalog, activeTags, onTagsChange }: KnowledgePanelProps) {
  const setKnowledgePanelOpen = useUiStore(s => s.setKnowledgePanelOpen);
  const setShowKnowledgePage = useUiStore(s => s.setShowKnowledgePage);
  const onClose = () => setKnowledgePanelOpen(false);
  const [topicLimit, setTopicLimit] = useState(10);
  const [topicQuery, setTopicQuery] = useState('');
  const activeKeys = new Set(activeTags.map(t => `${t.kind}:${t.value}`));

  const closeRef = useRef<HTMLButtonElement>(null);
  // A full-screen overlay below xl, so modal there; a plain side column from xl up.
  const belowXl = useBelowXl();
  const modal = useModal({ onClose, active: belowXl, initialFocusRef: closeRef });
  // Below xl it covers the chat, so Back closes it rather than leaving the chat.
  useHistoryLayer(belowXl, onClose);

  // Below md: a bottom sheet with a grab handle, over a dimmed chat.
  const sheet = useBelowMd();
  const [full, setFull] = useState(false);
  const halfPx = () => window.innerHeight * 0.6;
  const drag = useDragToDismiss({
    axis: 'y',
    direction: 1,
    enabled: sheet,
    onDismiss: onClose,
    // From full height the drag first passes half height on its way down.
    threshold: () => (full ? window.innerHeight * 0.4 : 0) + halfPx() * SHEET_CLOSE_SHARE,
    onRelease: ({ distance, velocity }: DragRelease) => {
      if (!full && (distance <= -SHEET_SNAP_PX || velocity <= -0.5)) setFull(true);
      else if (full && distance >= SHEET_SNAP_PX) setFull(false);
    },
  });

  const toggleTag = (kind: TagChip['kind'], value: string) => {
    const key = `${kind}:${value}`;
    if (activeKeys.has(key)) {
      onTagsChange(activeTags.filter(t => `${t.kind}:${t.value}` !== key));
    } else {
      onTagsChange([...activeTags, { kind, value }]);
    }
  };

  const tagName = (tag: TagChip): string => {
    if (tag.kind === 'group') return catalog.groups.find(g => g.slug === tag.value)?.display_name ?? tag.value;
    if (tag.kind === 'contributor') return catalog.contributors.find(c => c.username === tag.value)?.display_name ?? tag.value;
    return catalog.topics.find(t => t.slug === tag.value)?.label ?? tag.value;
  };

  const query = topicQuery.trim().toLowerCase();
  const shownTopics = useMemo(
    () => (query ? catalog.topics.filter(t => t.label.toLowerCase().includes(query)) : catalog.topics.slice(0, topicLimit)),
    [catalog.topics, query, topicLimit],
  );

  const nothingUploaded = ![...catalog.groups, ...catalog.contributors, ...catalog.topics].some(item => item.paper_count > 0);

  const openKnowledgePage = (e: MouseEvent) => {
    if (isModifiedClick(e)) return;
    e.preventDefault();
    onClose();
    setShowKnowledgePage(true);
    pushUrl(null, '/knowledge');
  };

  return (
    <>
    {sheet && (
      <div
        data-testid="knowledge-backdrop"
        aria-hidden="true"
        className={`fixed inset-0 z-40 ${SCRIM}`}
        onClick={onClose}
      />
    )}
    <div
      {...modal.panelProps}
      data-testid="knowledge-panel"
      data-sheet={sheet ? (full ? 'full' : 'half') : undefined}
      style={sheet ? sheetStyle(full, drag.offset, drag.dragging) : undefined}
      className="fixed inset-0 z-40 w-full flex flex-col bg-bg-secondary max-xl:pt-[env(safe-area-inset-top)] max-xl:pb-[env(safe-area-inset-bottom)] max-xl:pl-[env(safe-area-inset-left)] max-xl:pr-[env(safe-area-inset-right)] max-md:top-auto max-md:pt-0 max-md:rounded-t-2xl max-md:shadow-2xl max-md:motion-safe:animate-sheet-up max-md:motion-safe:transition-[height,transform] max-md:duration-200 max-md:ease-out xl:static xl:z-auto xl:w-72 xl:flex-shrink-0 xl:border-l xl:border-border xl:h-full"
    >
      {/* Header. On a phone the grab handle and the header drag the sheet. */}
      <div {...(sheet ? drag.bind : {})} data-testid="knowledge-drag" className="flex-shrink-0 border-b border-border max-md:touch-none max-md:select-none">
      {sheet && (
        <div aria-hidden="true" className="flex justify-center pt-2 pb-1">
          <span className="block w-10 h-1.5 rounded-full bg-text-secondary/40" />
        </div>
      )}
      <div className="flex items-center justify-between px-4 py-3">
        <h3 id={modal.titleId} className="text-sm font-semibold text-text-primary">Search scope</h3>
        <button
          ref={closeRef}
          aria-label="Close knowledge panel"
          onClick={onClose}
          className="p-2 -m-2 text-text-secondary hover:text-text-primary cursor-pointer max-md:min-w-11 max-md:min-h-11 max-md:flex max-md:items-center max-md:justify-center"
        >
          <CloseIcon />
        </button>
      </div>
      </div>

      {nothingUploaded ? (
        <div className="flex-1 px-4 py-8 text-center text-sm text-text-secondary">Nothing uploaded yet</div>
      ) : (
        <>
          <div className="px-4 py-3 border-b border-border text-xs text-text-secondary">
            <p>Pick groups, people or topics to limit what {PRODUCT} searches when you send a message. Numbers are paper counts.</p>
            <a href={appUrl('/knowledge')} onClick={openKnowledgePage} className="inline-block mt-1.5 text-accent hover:underline">
              Browse all papers
            </a>
          </div>

          {/* Scrollable content */}
          <div className="flex-1 overflow-y-auto">
            {/* Research Groups */}
            <Section title={catalog.groups.length > 0 ? `Research Groups (${catalog.groups.length})` : 'Research Groups'} empty={catalog.groups.length === 0 ? 'None yet' : undefined} defaultOpen={true}>
              <div className="flex flex-col gap-1">
                {catalog.groups.map(g => (
                  <TagRow
                    key={g.slug}
                    label={g.display_name}
                    count={g.paper_count}
                    active={activeKeys.has(`group:${g.slug}`)}
                    activeClass="bg-bg-tertiary text-text-primary"
                    onToggle={() => toggleTag('group', g.slug)}
                  />
                ))}
              </div>
            </Section>

            {/* Contributors */}
            <Section title={catalog.contributors.length > 0 ? `Contributors (${catalog.contributors.length})` : 'Contributors'} empty={catalog.contributors.length === 0 ? 'None yet' : undefined}>
              <div className="flex flex-col gap-1">
                {catalog.contributors.map(c => (
                  <TagRow
                    key={c.username}
                    label={c.display_name}
                    count={c.paper_count}
                    active={activeKeys.has(`contributor:${c.username}`)}
                    activeClass="bg-success/15 text-success"
                    onToggle={() => toggleTag('contributor', c.username)}
                  />
                ))}
              </div>
            </Section>

            {/* Topics */}
            <Section title={catalog.topics.length > 0 ? `Topics (${catalog.topics.length})` : 'Topics'} empty={catalog.topics.length === 0 ? 'None yet' : undefined}>
              <div className="flex flex-col gap-1">
                {catalog.topics.length > TOPIC_FILTER_THRESHOLD && (
                  <input
                    type="text"
                    aria-label="Filter topics"
                    value={topicQuery}
                    onChange={e => setTopicQuery(e.target.value)}
                    placeholder="Filter topics..."
                    className="mb-1 px-2.5 py-1.5 bg-bg-tertiary border border-border rounded-lg text-xs text-text-primary placeholder:text-text-secondary outline-none focus:border-text-secondary"
                  />
                )}
                {shownTopics.map(t => (
                  <TagRow
                    key={t.slug}
                    label={t.label}
                    count={t.paper_count}
                    active={activeKeys.has(`topic:${t.slug}`)}
                    activeClass="bg-warning/15 text-warning"
                    onToggle={() => toggleTag('topic', t.slug)}
                  />
                ))}
                {query && shownTopics.length === 0 && (
                  <p className="px-2.5 py-1.5 text-xs text-text-secondary">No topics match "{topicQuery.trim()}"</p>
                )}
                {!query && topicLimit < catalog.topics.length && (
                  <button
                    onClick={() => setTopicLimit(l => l + 20)}
                    className="px-2.5 py-1.5 text-xs text-accent hover:text-accent-hover cursor-pointer text-left"
                  >
                    Show more ({catalog.topics.length - topicLimit} remaining)
                  </button>
                )}
              </div>
            </Section>
          </div>
        </>
      )}

      {/* Active filters summary */}
      {activeTags.length > 0 && (
        <div className="px-4 py-3 border-t border-border">
          <div className="flex items-center justify-between mb-2">
            <span className="text-[10px] uppercase tracking-wider text-text-secondary font-medium">Active filters</span>
            <button
              onClick={() => onTagsChange([])}
              className="text-[10px] text-accent hover:text-accent-hover cursor-pointer"
            >
              Clear all
            </button>
          </div>
          <div className="flex flex-wrap gap-1">
            {activeTags.map((tag, i) => {
              const name = tagName(tag);
              return (
                <span
                  key={`${tag.kind}:${tag.value}`}
                  className={`inline-flex items-center gap-1 pl-2 rounded text-[10px] font-medium ${
                    tag.kind === 'group' ? 'bg-bg-tertiary text-text-primary' :
                    tag.kind === 'contributor' ? 'bg-success/15 text-success' :
                    'bg-warning/15 text-warning'
                  }`}
                >
                  {name}
                  <button
                    aria-label={`Remove filter ${name}`}
                    onClick={() => onTagsChange(activeTags.filter((_, j) => j !== i))}
                    className="inline-flex items-center justify-center w-6 h-6 opacity-60 hover:opacity-100 cursor-pointer"
                  >
                    <CloseIcon size={10} />
                  </button>
                </span>
              );
            })}
          </div>
        </div>
      )}

      {/* The overlay covers the chat, so it needs an obvious way back to it. */}
      <div className="xl:hidden px-4 py-3 border-t border-border">
        <button
          onClick={onClose}
          className="w-full px-3 py-2 bg-accent text-bg-primary rounded-lg text-sm font-medium hover:bg-accent-hover transition-colors cursor-pointer"
        >
          Done
        </button>
      </div>
    </div>
    </>
  );
}

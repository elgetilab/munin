import { useEffect, useState } from 'react';
import type { ToolCall } from '../lib/types';
import { fetchArtifact } from '../lib/api';
import { storedUrl } from '../lib/base';
import { mayOpenArtifact } from '../lib/artifactDraft';
import {
  artifactRefsFromToolCalls,
  formatBytes,
  getContentTypeIcon,
  getContentTypeLabel,
  isEmbeddedInText,
  isInlinePreview,
  isWidget,
  parseProteinSpec,
  svgDataUrl,
  type ArtifactRef,
  type ProteinSpec,
} from '../lib/artifactDisplay';
import { useUiStore } from '../stores/uiStore';
import { ProteinViewer } from './ProteinViewer';
import { PrimerDesignViewer } from './PrimerDesignViewer';
import { parsePrimerDesignSpec, type PrimerDesignSpec } from '../lib/primerDesign';
import { findLibraries, LIBRARY_LABELS } from '../lib/htmlPreview';

interface InlineArtifactsProps {
  toolCalls: ToolCall[] | null | undefined;
  // The message text, so an image the model already embedded is not shown twice.
  content?: string;
  conversationId?: string | null;
}

export function InlineArtifacts({ toolCalls, content = '', conversationId }: InlineArtifactsProps) {
  const refs = artifactRefsFromToolCalls(toolCalls).filter(ref => !isEmbeddedInText(ref, content));
  if (refs.length === 0) return null;
  return (
    <div data-testid="inline-artifacts" className="space-y-2">
      {refs.map(ref => {
        if (isWidget(ref)) return <ArtifactWidget key={ref.id} artifact={ref} conversationId={conversationId} />;
        if (isInlinePreview(ref)) return <ArtifactPreview key={ref.id} artifact={ref} conversationId={conversationId} />;
        if (ref.content_type === 'text/html' && ref.source === 'model_written') {
          return <HtmlCard key={ref.id} artifact={ref} conversationId={conversationId} />;
        }
        return <ArtifactCard key={ref.id} artifact={ref} />;
      })}
    </div>
  );
}

// The panel does not show while the knowledge panel is open.
function useOpenArtifact(id: string) {
  const setSelectedArtifactId = useUiStore(s => s.setSelectedArtifactId);
  const setArtifactPanelOpen = useUiStore(s => s.setArtifactPanelOpen);
  const setKnowledgePanelOpen = useUiStore(s => s.setKnowledgePanelOpen);
  return () => {
    if (!mayOpenArtifact(id)) return;
    setKnowledgePanelOpen(false);
    setSelectedArtifactId(id);
    setArtifactPanelOpen(true);
  };
}

function ArtifactCard({ artifact, note }: { artifact: ArtifactRef; note?: string }) {
  const open = useOpenArtifact(artifact.id);
  const details = [
    getContentTypeLabel(artifact.content_type),
    artifact.version && artifact.version > 1 ? `v${artifact.version}` : null,
    artifact.size_bytes ? formatBytes(artifact.size_bytes) : null,
    note,
  ].filter(Boolean).join(' · ');
  return (
    <button
      type="button"
      data-testid="artifact-card"
      onClick={open}
      className="w-full max-w-md flex items-center gap-3 px-3 py-2.5 text-left rounded-lg bg-bg-secondary border border-border hover:border-accent transition-colors cursor-pointer"
    >
      <span className="text-lg shrink-0" aria-hidden="true">{getContentTypeIcon(artifact.content_type)}</span>
      <span className="min-w-0 flex-1">
        <span className="block text-sm text-text-primary truncate">{artifact.title}</span>
        <span className="block text-[11px] text-text-secondary">{details}</span>
      </span>
    </button>
  );
}

// A web page the model wrote. Nothing runs in the transcript: a game or an
// animation in every old message would cost CPU and battery. The card says what
// it is and opens the page in the panel (plan 1.2 and Phase 3 item 6).
function HtmlCard({ artifact, conversationId }: { artifact: ArtifactRef; conversationId?: string | null }) {
  const open = useOpenArtifact(artifact.id);
  const [info, setInfo] = useState<{ key: string; bytes: number; libraries: string[] } | null>(null);
  const { id, version } = artifact;
  const key = `${id}:${version ?? ''}`;
  useEffect(() => {
    if (!conversationId) return;
    let cancelled = false;
    fetchArtifact(conversationId, id, version)
      .then(full => {
        if (cancelled) return;
        const libraries = [...new Set(findLibraries(full.content).map(u => LIBRARY_LABELS[u.library]))];
        setInfo({ key, bytes: new Blob([full.content]).size, libraries });
      })
      .catch(() => { /* the card still opens the panel */ });
    return () => { cancelled = true; };
  }, [conversationId, id, version, key]);
  const current = info && info.key === key ? info : null;
  const details = [
    'Web page',
    version && version > 1 ? `v${version}` : null,
    current ? formatBytes(current.bytes) : null,
    current && current.libraries.length ? `uses ${current.libraries.join(' and ')}` : null,
  ].filter(Boolean).join(' · ');
  return (
    <button
      type="button"
      data-testid="html-card"
      onClick={open}
      aria-label={`Run ${artifact.title}`}
      className="w-full max-w-md flex items-center gap-3 px-3 py-3 text-left rounded-lg bg-bg-secondary border border-border hover:border-accent transition-colors cursor-pointer"
    >
      <span aria-hidden="true" className="shrink-0 w-9 h-9 rounded-md bg-accent/15 text-accent flex items-center justify-center">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-sm text-text-primary truncate">{artifact.title}</span>
        <span className="block text-[11px] text-text-secondary">{details}</span>
      </span>
      <span className="shrink-0 text-xs text-accent">Tap to run</span>
    </button>
  );
}

// One content type carries every widget, so the stored spec says which one it
// is: a protein spec names its widget, a primer design its kind.
type WidgetSpec =
  | { widget: 'protein'; spec: ProteinSpec }
  | { widget: 'primer_design'; spec: PrimerDesignSpec };

function parseWidgetSpec(content: string): WidgetSpec | null {
  const primer = parsePrimerDesignSpec(content);
  if (primer) return { widget: 'primer_design', spec: primer };
  const protein = parseProteinSpec(content);
  return protein ? { widget: 'protein', spec: protein } : null;
}

function ArtifactWidget({ artifact, conversationId }: { artifact: ArtifactRef; conversationId?: string | null }) {
  const open = useOpenArtifact(artifact.id);
  const [widget, setWidget] = useState<WidgetSpec | null>(null);
  const [failed, setFailed] = useState(false);
  const { id, version } = artifact;

  useEffect(() => {
    if (!conversationId) return;
    let cancelled = false;
    fetchArtifact(conversationId, id, version)
      .then(full => {
        if (cancelled) return;
        const parsed = parseWidgetSpec(full.content);
        if (parsed) setWidget(parsed);
        else setFailed(true);
      })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [conversationId, id, version]);

  if (failed) return <ArtifactCard artifact={artifact} note="preview unavailable" />;
  if (!widget || !conversationId) return <PreviewLoading />;
  // The primer widget needs nothing from the host but its spec, which is
  // already here, so it draws in the page rather than in a sandboxed frame.
  if (widget.widget === 'primer_design') {
    return <PrimerDesignViewer spec={widget.spec} title={artifact.title} />;
  }
  return (
    <ProteinViewer
      spec={widget.spec}
      title={artifact.title}
      conversationId={conversationId}
      artifactId={id}
      version={version}
      onExpand={open}
    />
  );
}

function ArtifactPreview({ artifact, conversationId }: { artifact: ArtifactRef; conversationId?: string | null }) {
  const open = useOpenArtifact(artifact.id);
  const [source, setSource] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const { id, external_url: url, version } = artifact;

  // A model-written SVG is stored as text, so it has no URL to point an <img> at.
  useEffect(() => {
    if (url || !conversationId) return;
    let cancelled = false;
    fetchArtifact(conversationId, id, version)
      .then(full => { if (!cancelled) setSource(full.content); })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [url, conversationId, id, version]);

  const src = url ? storedUrl(url) : (source !== null ? svgDataUrl(source) : null);
  // The message outlives the sandbox's copy of the file, which is gone after a
  // reset and, on a lite host, after a restart.
  if (failed) return <ArtifactCard artifact={artifact} note="preview unavailable" />;
  if (!src) return <PreviewLoading />;
  return (
    <button
      type="button"
      data-testid="artifact-preview"
      onClick={open}
      title={`Open ${artifact.title}`}
      aria-label={`Open ${artifact.title}`}
      className="block max-w-full rounded-lg overflow-hidden border border-border hover:border-accent transition-colors cursor-pointer bg-bg-secondary text-left"
    >
      <img
        src={src}
        alt={artifact.title}
        loading="lazy"
        onError={() => setFailed(true)}
        className="block max-w-full max-h-96 object-contain bg-white"
      />
      {/* w-0 min-w-full: a long name truncates to the image's width rather than widening it. */}
      <span data-testid="artifact-preview-caption" className="flex items-center gap-3 w-0 min-w-full px-3 py-1.5 border-t border-border">
        <span className="min-w-0 flex-1 text-[11px] text-text-secondary truncate">{artifact.title}</span>
        <span className="shrink-0 text-[11px] text-accent">Open</span>
      </span>
    </button>
  );
}

function PreviewLoading() {
  return (
    <div
      data-testid="artifact-preview-loading"
      role="status"
      aria-busy="true"
      className="h-32 max-w-md flex items-center justify-center rounded-lg bg-bg-secondary border border-border text-xs text-text-secondary"
    >
      Loading preview...
    </div>
  );
}

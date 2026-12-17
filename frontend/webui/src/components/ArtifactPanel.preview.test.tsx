import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { ArtifactPanel } from './ArtifactPanel';
import { useUiStore, _resetUiStoreForTests } from '../stores/uiStore';
import type { ArtifactSummary } from '../lib/types';

// Live HTML preview, Preview/Source, pan and zoom, full screen, and Back on a
// phone (docs/agent-track/ARTIFACT-PREVIEW-PLAN.md, Phases 1 and 3).

const NOW = new Date().toISOString();
const base = { latest_version: 1, word_count: 10, byte_size: 40, created_at: NOW, updated_at: NOW };
const PAGE: ArtifactSummary = { ...base, id: 'h1', title: 'Pong', content_type: 'text/html', source: 'model_written' };
const TEMPLATE: ArtifactSummary = {
  ...base, id: 'h2', title: 'list.html', content_type: 'text/html', source: 'sandbox_generated',
  external_url: '/api/artifacts/c1/s-list',
};
const NOTE: ArtifactSummary = { ...base, id: 'm1', title: 'Notes', content_type: 'text/markdown', source: 'model_written' };
const FIGURE: ArtifactSummary = { ...base, id: 'g1', title: 'Pathway', content_type: 'image/svg+xml', source: 'model_written' };

const BODIES: Record<string, string> = {
  h1: '<!DOCTYPE html><html><body><canvas id="game"></canvas><script>start()</script></body></html>',
  m1: '# Heading\n\nSome text.',
  g1: '<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"/></svg>',
  h2: '[Sandbox-generated file: list.html (text/html, 60 bytes). The actual bytes live in the sandbox container; fetch them via GET /api/artifacts/c1/s-list.]',
};
const ALL = [PAGE, TEMPLATE, NOTE, FIGURE];

function stubWidth(width: number) {
  vi.stubGlobal('matchMedia', (query: string) => {
    const below = /width < (\d+(?:\.\d+)?)rem/.exec(query);
    return { matches: below ? width < Number(below[1]) * 16 : false, media: query, addEventListener: () => {}, removeEventListener: () => {} };
  });
}

function open(id: string) {
  render(<ArtifactPanel artifacts={ALL} conversationId="c1" />);
  act(() => useUiStore.setState({ artifactPanelOpen: true, selectedArtifactId: id }));
}

beforeEach(() => {
  _resetUiStoreForTests();
  stubWidth(1440);
  server.use(
    http.get('/api/chats/:cid/artifacts/:aid', ({ params }) => {
      const a = ALL.find(x => x.id === params.aid)!;
      return HttpResponse.json({ ...a, version: 1, content: BODIES[a.id] });
    }),
    http.get('/api/artifacts/c1/s-list', () => new HttpResponse('{% extends "base.html" %}<h1>{{ title }}</h1>', { headers: { 'Content-Type': 'text/html' } })),
  );
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('HTML artifacts', () => {
  it('run as a page by default', async () => {
    open('h1');
    const frame = await screen.findByTestId('html-preview-frame');
    expect(frame.getAttribute('srcdoc')).toContain('start()');
    expect(screen.getByRole('tab', { name: 'Preview' })).toHaveAttribute('aria-selected', 'true');
  });

  it('show their source on Source, and the choice is remembered for HTML', async () => {
    open('h1');
    await screen.findByTestId('html-preview-frame');
    await userEvent.click(screen.getByRole('tab', { name: 'Source' }));
    expect(await screen.findByTestId('artifact-source')).toHaveTextContent('start()');
    expect(screen.queryByTestId('html-preview-frame')).not.toBeInTheDocument();
    expect(useUiStore.getState().artifactViews['text/html']).toBe('source');
  });

  it('from the sandbox start on Source, read from their URL', async () => {
    useUiStore.setState({ artifactViews: { 'text/html': 'preview' } });
    open('h2');
    expect(await screen.findByTestId('artifact-source')).toHaveTextContent('{% extends "base.html" %}');
    await userEvent.click(screen.getByRole('tab', { name: 'Preview' }));
    expect((await screen.findByTestId('html-preview-frame')).getAttribute('srcdoc')).toContain('{{ title }}');
    // A template's look is not a preference for pages the model writes.
    expect(useUiStore.getState().artifactViews['text/html']).toBe('preview');
  });

  it('offer no Save as PDF, which would print an empty frame', async () => {
    open('h1');
    await screen.findByTestId('html-preview-frame');
    expect(screen.queryByRole('button', { name: 'Save as PDF' })).not.toBeInTheDocument();
  });
});

describe('Preview and Source', () => {
  it('shows Markdown source', async () => {
    open('m1');
    await screen.findByRole('heading', { name: 'Heading' });
    await userEvent.click(screen.getByRole('tab', { name: 'Source' }));
    expect(await screen.findByTestId('artifact-source')).toHaveTextContent('# Heading');
  });

  it('shows SVG source, and zoom controls on the drawing', async () => {
    open('g1');
    const zoom = await screen.findByTestId('pan-zoom');
    await userEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
    expect(zoom.dataset.scale).toBe('1.50');
    await userEvent.click(screen.getByRole('button', { name: 'Reset zoom' }));
    expect(zoom.dataset.scale).toBe('1.00');
    await userEvent.click(screen.getByRole('tab', { name: 'Source' }));
    expect(await screen.findByTestId('artifact-source')).toHaveTextContent('<circle');
  });
});

describe('Full screen', () => {
  it('covers the window where the browser has no element full screen, and Exit leaves it', async () => {
    vi.spyOn(window.history, 'back').mockImplementation(() => {});
    open('h1');
    await screen.findByTestId('html-preview-frame');
    const frameBefore = screen.getByTestId('html-preview-frame');
    await userEvent.click(screen.getByRole('button', { name: 'Full screen' }));
    const stage = screen.getByTestId('artifact-stage');
    expect(stage.dataset.fullscreen).toBe('cover');
    expect(stage).toHaveAttribute('role', 'dialog');
    // The same frame, so a running page keeps its state.
    expect(screen.getByTestId('html-preview-frame')).toBe(frameBefore);
    await userEvent.click(within(stage).getByRole('button', { name: 'Exit full screen' }));
    expect(stage.dataset.fullscreen).toBeUndefined();
  });

  it('closes with Back', async () => {
    open('g1');
    await screen.findByTestId('pan-zoom');
    await userEvent.click(screen.getByRole('button', { name: 'Full screen' }));
    expect(screen.getByTestId('artifact-stage').dataset.fullscreen).toBe('cover');
    act(() => {
      window.history.replaceState({}, '', window.location.href);
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(screen.getByTestId('artifact-stage').dataset.fullscreen).toBeUndefined();
  });
});

describe('On a phone', () => {
  it('Back closes the panel instead of leaving the chat', async () => {
    stubWidth(390);
    const push = vi.spyOn(window.history, 'pushState');
    open('m1');
    await screen.findByRole('heading', { name: 'Heading' });
    expect(push).toHaveBeenCalled();
    act(() => {
      window.history.replaceState({}, '', window.location.href);
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    await waitFor(() => expect(useUiStore.getState().artifactPanelOpen).toBe(false));
  });
});

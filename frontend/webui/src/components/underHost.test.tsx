// Answers and artifacts in a page under a host application's path. Every address in
// them is stored without the path.
import { fireEvent, render, screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { underHost } from '../test/underHost';
import { MOCK_ARTIFACTS, MOCK_ARTIFACT_FULL } from '../test/msw-handlers';

const ORIGIN = window.location.origin;

describe('under a host application\'s path', () => {
  it('shows Munin\'s images and links from there, and the host\'s only after a click', async () => {
    await underHost(async () => {
      const { Markdown } = await import('./Markdown');
      const { container } = render(<Markdown content={[
        '![plot](/api/artifacts/c1/a1)', '![twice](/munin/api/artifacts/c1/a2)', '[paper](/paper/10.1/pdf)',
        '![spy](/admin/delete?id=1)', '![near](/munin-other/x.png)', '![up](/api/../admin/x.png)', `![full](${ORIGIN}/admin/y.png)`,
        '[settings](/admin/settings)',
      ].join('\n\n')} />);
      expect([...container.querySelectorAll('img')].map(i => i.getAttribute('src')))
        .toEqual(['/munin/api/artifacts/c1/a1', '/munin/api/artifacts/c1/a2']);
      expect(screen.getByRole('link', { name: 'paper' })).toHaveAttribute('href', '/munin/paper/10.1/pdf');
      fireEvent.click(screen.getByRole('link', { name: 'paper' }));
      expect(screen.queryByTestId('open-link-address')).toBeNull();
      for (const name of ['Image: spy', 'Image: near', 'Image: up', 'Image: full', 'settings']) expect(screen.getByRole('link', { name })).toBeVisible();
      fireEvent.click(screen.getByRole('link', { name: 'settings' }));
      expect(screen.getByTestId('open-link-address')).toHaveTextContent(`${ORIGIN}/admin/settings`);
    });
  });

  it('a link in an HTML preview leads where it does in the chat', async () => {
    await underHost(async () => {
      const { previewLinkAddress } = await import('../lib/htmlPreview');
      const lead = (written: string, href = new URL(written, ORIGIN).href) => previewLinkAddress({ written, href });
      expect(lead('/api/artifacts/c1/a1')).toBe(`${ORIGIN}/munin/api/artifacts/c1/a1`);
      expect(lead(' /paper/10.1/pdf')).toBe(`${ORIGIN}/munin/paper/10.1/pdf`);
      expect(lead('/munin/c/x')).toBe(`${ORIGIN}/munin/c/x`);
      expect(lead('/admin/settings')).toBe(`${ORIGIN}/admin/settings`);
      expect(lead('/api/..;/admin')).toBe(`${ORIGIN}/api/..;/admin`);
      expect(lead('//example.org/api/x')).toBe(`${window.location.protocol}//example.org/api/x`);
      expect(lead('https://example.org/api/x')).toBe('https://example.org/api/x');
      expect(previewLinkAddress({ href: 'https://example.org/' })).toBe('https://example.org/');
    });
  });

  it('fetches a sandbox page and links a paper under the path', async () => {
    await underHost(async () => {
      const file = { ...MOCK_ARTIFACTS.artifacts[0], id: 'f2', title: 'page.html', content_type: 'text/html', source: 'sandbox_generated', external_url: '/api/artifacts/c1/cd34' };
      const asked: string[] = [];
      server.use(
        http.get('/munin/api/chats/:c/artifacts/:a', ({ params }) => HttpResponse.json({
          ...MOCK_ARTIFACT_FULL, ...file, id: params.a, content: '[Sandbox-generated file: page.html]' })),
        http.get('*/api/artifacts/c1/cd34', ({ request }) => { asked.push(new URL(request.url).pathname); return HttpResponse.text('<p>x</p>'); }),
      );
      const { useUiStore } = await import('../stores/uiStore');
      const { ArtifactPanel } = await import('./ArtifactPanel');
      useUiStore.setState({ selectedArtifactId: 'f2', artifactPanelOpen: true });
      const panel = render(<ArtifactPanel conversationId="c1" artifacts={[file]} />);
      await vi.waitFor(() => expect(asked).toEqual(['/munin/api/artifacts/c1/cd34']));
      panel.unmount();

      // Requests for papers wait for this answer, as long as the test waits for the link.
      server.use(http.get('/munin/api/system', () => HttpResponse.json({ packs: ['corpus', 'science'] })));
      server.use(http.get('/munin/api/tags/:type/:slug/papers', () => HttpResponse.json({
        papers: [{ doi: '10.1/x', title: 'A paper', authors: [], topics: [], groups: [], contributors: [], download_url: '/paper/10.1%2Fx/pdf' }], total: 1 })));
      const { KnowledgePage } = await import('./KnowledgePage');
      render(<KnowledgePage initialRoute="group/a" tagCatalog={{ topics: [], groups: [{ slug: 'a', display_name: 'A', paper_count: 1 }], contributors: [], contributor_count: 0 } as never} onChatWithTag={vi.fn()} />);
      expect(await screen.findByRole('link', { name: 'Download PDF: A paper' })).toHaveAttribute('href', '/munin/paper/10.1%2Fx/pdf');
    });
  });

  it('knows which addresses are its own', async () => {
    await underHost(async () => {
      const { addressOrigin, isOwnAddress, isOwnImage } = await import('../lib/knownAddresses');
      const { SITE_HOME, AUTH_BASE, DOCS_URL } = await import('../lib/urls');
      expect(AUTH_BASE).toBe('/munin');
      for (const own of [isOwnAddress, isOwnImage]) {
        expect(own(`${ORIGIN}/munin/c/1`)).toBe(true);
        expect(own('/api/artifacts/c/a')).toBe(true);
        for (const other of [`${ORIGIN}/`, `${ORIGIN}/c/1`, `${ORIGIN}/munin-other/`, '/logout', SITE_HOME, DOCS_URL, 'https://example.org/munin/']) {
          expect(own(other), other).toBe(false);
        }
      }
      expect(addressOrigin(`${ORIGIN}/logout`, [])).toBe('unknown');
      expect(addressOrigin(`${ORIGIN}/munin/c/1`, [])).toBe('known');
    });
  });

  it('fetches an artifact\'s file under the path, and copies its text as it is stored', async () => {
    await underHost(async () => {
      const content = 'See ![p](/api/artifacts/c1/a1) and [q](/paper/10.1/pdf).';
      const asked: string[] = [];
      const file = { ...MOCK_ARTIFACTS.artifacts[0], id: 'f1', title: 'plot.png', content_type: 'image/png', source: 'sandbox_generated', external_url: '/api/artifacts/c1/ab12' };
      server.use(
        http.get('/munin/api/chats/:c/artifacts/:a', ({ params }) => HttpResponse.json({
          ...MOCK_ARTIFACT_FULL, ...file, id: params.a, content: '[Sandbox-generated file: plot.png]' })),
        http.get('/munin/api/artifacts/c1/ab12', ({ request }) => { asked.push(new URL(request.url).pathname); return HttpResponse.text('x'); }),
      );
      const { useUiStore } = await import('../stores/uiStore');
      const { ArtifactPanel } = await import('./ArtifactPanel');
      const { ReplyActions } = await import('./ReplyActions');
      useUiStore.setState({ selectedArtifactId: 'f1', artifactPanelOpen: true });
      URL.createObjectURL = () => 'blob:x';
      URL.revokeObjectURL = () => {};
      const panel = render(<ArtifactPanel conversationId="c1" artifacts={[file]} />);
      expect(await screen.findByRole('img', { name: 'plot.png' })).toHaveAttribute('src', '/munin/api/artifacts/c1/ab12');
      fireEvent.click(screen.getByRole('button', { name: /^Download/ }));
      await vi.waitFor(() => expect(asked).toEqual(['/munin/api/artifacts/c1/ab12']));
      panel.unmount();

      const writeText = vi.fn(async () => {});
      vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard: { writeText } }));
      render(<ReplyActions content={content} replyNumber={1} latest canReport={false} />);
      fireEvent.click(screen.getByRole('button', { name: /copy/i }));
      expect(writeText).toHaveBeenCalledWith(content);
      vi.unstubAllGlobals();
    });
  });
});

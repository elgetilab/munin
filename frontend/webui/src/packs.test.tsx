// An installation without the corpus or the science pack (docs/adr/0015-packs.md, E6): what
// the page asks the server, and the texts. e2e/packs.spec.ts looks at the whole page.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, render, screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { isPackOff } from '../e2e/fixtures/packs';
import { GroupsTab } from './components/admin/GroupsTab';
import { UsersTab } from './components/admin/UsersTab';
import { MaintenancePage } from './components/MaintenancePage';
import { Markdown } from './components/Markdown';
import { SleepingPage } from './components/SleepingPage';
import { _resetTagCacheForTests, fetchEmbeddingMap, fetchPaperEnriched, fetchTagPapers, fetchTags } from './lib/api';
import { toolPhrase } from './lib/activity';
import { degradedMessage } from './lib/degraded';
import { previewLinkAddress } from './lib/htmlPreview';
import { _setPacksForTests, currentPacks, knownPacks, PACKS_RETRY_MS, PACKS_WAIT_MS, packsOf } from './lib/installation';
import { MODES, modeDescription } from './lib/modes';
import { withoutOwnPapers } from './lib/paperLink';
import type { SystemStatus } from './lib/types';
import { server } from './test/msw-server';

const ALL = { corpus: true, literature: true };

/** The server's answers to /api/system, one after the other; the last one stays. */
function answers(...bodies: (object | null)[]) {
  const asked = { count: 0 };
  server.use(http.get('/api/system', () => {
    const body = bodies[Math.min(asked.count++, bodies.length - 1)];
    return body === null ? new HttpResponse('down', { status: 502 }) : HttpResponse.json(body);
  }));
  return asked;
}

beforeEach(() => {
  _setPacksForTests(null);
  _resetTagCacheForTests();
});
afterEach(() => { vi.useRealTimers(); _setPacksForTests(null); });

describe('which packs are on', () => {
  it('follows the list, and without one everything is there', () => {
    expect(packsOf(null)).toEqual(ALL);
    expect(packsOf(['corpus', 'science'])).toEqual(ALL);
    expect(packsOf(['corpus'])).toEqual(ALL);
    expect(packsOf(['science', 'later'])).toEqual({ corpus: false, literature: true });
    expect(packsOf([])).toEqual({ corpus: false, literature: false });
  });

  it('is asked once, and not again after an answer', async () => {
    const asked = answers({ packs: ['science'] });
    expect(currentPacks()).toEqual(ALL);
    const both = await Promise.all([knownPacks(), knownPacks()]);
    expect(both.map(p => p.corpus)).toEqual([false, false]);
    await knownPacks();
    expect(asked.count).toBe(1);
  });

  it('with both packs the answer draws nothing again', async () => {
    answers({ packs: ['corpus', 'science'] });
    const before = currentPacks();
    expect(await knownPacks()).toBe(before);
  });

  it('an older server sends no list, which is an answer', async () => {
    const asked = answers({ backbone: null });
    expect(await knownPacks()).toEqual(ALL);
    await knownPacks();
    expect(asked.count).toBe(1);
  });

  it('asks again after a failure, and when the gateway does not reach its backend', async () => {
    // The third is from a file the gateway saved before there were packs.
    const asked = answers(null, { available: false }, { backbone: {}, available: true, stale: true }, { available: false, packs: [] });
    for (let i = 0; i < 3; i++) expect(await knownPacks()).toEqual(ALL);
    expect((await knownPacks()).corpus).toBe(false);
    expect(asked.count).toBe(4);
  });

  it('asks again by itself, for longer than the gateway keeps saved facts, and then stops', async () => {
    vi.useFakeTimers();
    let body: object = { available: true, stale: true };
    const fetched = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => Response.json(body));
    try {
      await knownPacks();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(currentPacks()).toEqual(ALL);
      body = { packs: [] };
      await vi.advanceTimersByTimeAsync(20_000);
      expect(currentPacks()).toEqual({ corpus: false, literature: false });
      const asked = fetched.mock.calls.length;
      await vi.advanceTimersByTimeAsync(600_000);
      expect(fetched).toHaveBeenCalledTimes(asked);

      _setPacksForTests(null);
      fetched.mockClear();
      body = { available: false };
      await knownPacks();
      await vi.advanceTimersByTimeAsync(600_000);
      expect(fetched).toHaveBeenCalledTimes(1 + PACKS_RETRY_MS.length);
    } finally {
      fetched.mockRestore();
    }
  });

  it('waits for a slow server, but not for ever, and takes its answer when it comes', async () => {
    vi.useFakeTimers();
    let answer: (r: Response) => void = () => {};
    const slow = vi.spyOn(globalThis, 'fetch').mockImplementation(() => new Promise(ok => { answer = ok; }));
    try {
      let known: object | null = null;
      void knownPacks().then(p => { known = p; });
      await vi.advanceTimersByTimeAsync(PACKS_WAIT_MS - 1);
      expect(known).toBeNull();
      await vi.advanceTimersByTimeAsync(1);
      expect(known).toEqual(ALL);
      // The next request does not wait again, and asks no second time.
      known = null;
      void knownPacks().then(p => { known = p; });
      await vi.advanceTimersByTimeAsync(0);
      expect(known).toEqual(ALL);
      expect(slow).toHaveBeenCalledTimes(1);
      answer(Response.json({ packs: [] }));
      await vi.advanceTimersByTimeAsync(0);
      expect(currentPacks().corpus).toBe(false);
    } finally {
      slow.mockRestore();
    }
  });
});

describe('requests', () => {
  const calls = {
    tags: () => fetchTags(), papers: () => fetchTagPapers('group', 'lab'), map: () => fetchEmbeddingMap(), paper: () => fetchPaperEnriched('10.1/x'),
  };
  function watchRequests() {
    const asked: string[] = [];
    server.use(http.all('*', ({ request }) => {
      const { pathname } = new URL(request.url);
      if (pathname === '/api/system') return undefined;
      asked.push(pathname);
      return HttpResponse.json({});
    }));
    return asked;
  }

  it.each(Object.entries(calls))('%s: not sent without the corpus, sent with it', async (_, call) => {
    answers({ packs: ['science'] });
    const asked = watchRequests();
    await expect(call()).rejects.toThrow('no shared paper collection');
    expect(asked).toEqual([]);
    _setPacksForTests(['corpus']);
    await call();
    expect(asked).toHaveLength(1);
    expect(isPackOff(asked[0], [])).toBe(true);
    expect(isPackOff(asked[0], ['corpus'])).toBe(false);
  });

  // The browser tests fail on a request to one of these. So the list has to be complete.
  it('the browser tests know every address of the corpus pack', () => {
    const routes = ['corpus_routes.py', 'paper_routes.py'].flatMap(f =>
      [...readFileSync(resolve(process.cwd(), '../../backend/retrieval', f), 'utf-8').matchAll(/^@router\.\w+\("([^"]+)"/gm)].map(m => m[1]));
    expect(routes.length).toBeGreaterThan(10);
    expect(routes.filter(r => !isPackOff(r.replace(/\{[^}]+\}/g, 'x'), []))).toEqual([]);
    for (const other of ['/api/chats', '/api/documents', '/api/system', '/paper', '/search', '/api/tagsx']) expect(isPackOff(other, [])).toBe(false);
  });
});

describe('links to our own copy of a paper, in old answers', () => {
  const origin = window.location.origin;
  it('lead to the paper itself without the corpus, and nothing else changes', () => {
    const cases: [string, string][] = [
      ['/paper/10.1000%2Fsample(1)/pdf', 'https://doi.org/10.1000/sample(1)'],
      [`${origin}/paper/10.1000%2Fa%3Cb/pdf`, 'https://doi.org/10.1000/a%3Cb'],
      ['/munin/paper/10.1000/x/pdf', 'https://doi.org/10.1000/x'],
    ];
    for (const [written, there] of cases) {
      expect(withoutOwnPapers(written, false)).toBe(there);
      expect(withoutOwnPapers(written, true)).toBe(written);
    }
    for (const same of ['https://other.example/paper/10.1000%2Fx/pdf', '/paper/upload_12/pdf', '/paper/%E0%A4%A/pdf', '/api/artifacts/c/a', '#top', 'mailto:a@example.org']) {
      expect(withoutOwnPapers(same, false)).toBe(same);
    }
  });

  it('also when the answer comes after the chat was drawn, and in a preview', async () => {
    render(<Markdown content="[file](/paper/10.1000%2Fx/pdf)" />);
    expect(screen.getByRole('link', { name: 'file' })).toHaveAttribute('href', '/paper/10.1000%2Fx/pdf');
    answers({ packs: [] });
    await act(async () => { await knownPacks(); });
    expect(screen.getByRole('link', { name: 'file' })).toHaveAttribute('href', 'https://doi.org/10.1000/x');
    for (const written of ['/paper/10.1000%2Fx/pdf', undefined]) {
      expect(previewLinkAddress({ written, href: `${origin}/paper/10.1000%2Fx/pdf` })).toBe('https://doi.org/10.1000/x');
    }
  });
});

describe('texts', () => {
  const research = MODES.find(m => m.id === 'research')!;
  const fallback = { vllm: { status: 'running', model: 'x' }, services: {}, timestamp: '', llm_fallback: { active: true, model: 'claude', since: null } } as SystemStatus;

  it('with both packs are the ones from before', () => {
    _setPacksForTests(['corpus', 'science']);
    expect(modeDescription(research)).toBe('Literature search, paper analysis, citations');
    expect(toolPhrase('source', false)).toBe('Reading a paper');
    expect(degradedMessage(fallback)).toMatch(/is shown\. Paper search still works\.$/);
  });

  it('promise no papers where there are none', () => {
    _setPacksForTests(['science']);
    expect(modeDescription(research)).toBe('Literature search, paper analysis, citations');
    expect(toolPhrase('source', true)).toBe('Read papers');
    expect(degradedMessage(fallback)).toMatch(/is shown\.$/);
    _setPacksForTests([]);
    expect(modeDescription(research)).not.toMatch(/paper|literature|citation/i);
    for (const m of MODES.filter(m => m !== research)) expect(modeDescription(m)).toBe(m.description);
    expect([toolPhrase('source', false), toolPhrase('source', true)]).toEqual(['Reading a source', 'Read sources']);
    // What an old chat did stays what it did.
    expect(toolPhrase('paper_search', true)).toBe('Searched papers');
  });

  it.each([['sleeping', <SleepingPage />], ['maintenance', <MaintenancePage />]])('the %s page links to the paper pages only with a corpus', (_, page) => {
    _setPacksForTests(['corpus']);
    const first = render(page);
    expect(screen.getAllByRole('link').map(a => a.textContent)).toEqual(['Paper Search is still available→', 'Upload papers→']);
    first.unmount();
    _setPacksForTests(['science']);
    render(page);
    expect(screen.queryByRole('link')).toBeNull();
  });
});

describe('admin', () => {
  const group = { id: 'g1', slug: 'lab', display_name: 'Lab', archived: false, member_count: 0, members: [] };
  beforeEach(() => {
    server.use(
      http.get(/\/admin\/groups$/, () => HttpResponse.json({ groups: [group] })),
      http.get(/\/admin\/users$/, () => HttpResponse.json({ users: [] })),
    );
  });

  it.each([true, false])('says what a role may upload only with a corpus (%s)', async (corpus) => {
    _setPacksForTests(corpus ? ['corpus'] : ['science']);
    render(<UsersTab />);
    (await screen.findByRole('button', { name: /New user|Add user/ })).click();
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent?.includes('Group leaders with a primary group can upload to the knowledge base. Admins can too, and manage users and groups. A role applies account-wide.')).toBe(corpus);
    expect(dialog.textContent?.includes('knowledge base')).toBe(corpus);
    expect(dialog).toHaveTextContent('manage users and groups. A role applies account-wide.');
    expect(screen.queryAllByPlaceholderText('for #@handle citations')).toHaveLength(corpus ? 1 : 0);
  });

  it.each([true, false])('the same in a group (%s)', async (corpus) => {
    _setPacksForTests(corpus ? ['corpus'] : []);
    render(<GroupsTab />);
    (await screen.findByRole('button', { name: /^Edit/ })).click();
    const dialog = await screen.findByRole('dialog');
    expect(/upload to the knowledge base/.test(dialog.textContent ?? '')).toBe(corpus);
  });
});

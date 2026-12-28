import { addressOrigin, isOwnImage } from './knownAddresses';
import type { Message, ToolCall } from './types';

const URL_A = 'https://example.org/page?x=1';
const user = (content: string) => ({ id: 'u', role: 'user', content }) as Message;
const reply = (content: string, ...tool_calls: ToolCall[]) => ({ id: 'a', role: 'assistant', content, tool_calls }) as Message;
const call = (name: string, result: unknown, args: Record<string, unknown> = {}): ToolCall => ({ name, arguments: args, result });

describe('addressOrigin', () => {
  it('knows what the user wrote and what a tool found', () => {
    expect(addressOrigin(URL_A, [user(`see ${URL_A}.`)])).toBe('known');
    expect(addressOrigin(URL_A, [reply('', call('search', { results: [{ url: URL_A }] }))])).toBe('known');
    expect(addressOrigin(URL_A, [], [call('web_search', { results: [{ url: URL_A }] })])).toBe('known');
    const wiki = 'https://en.wikipedia.org/wiki/Mercury_(planet)';
    expect(addressOrigin(wiki, [reply('', call('search', { results: [{ url: wiki }] }))])).toBe('known');
    expect(addressOrigin('https://example.org', [user('https://example.org/')])).toBe('known');
  });

  it('does not take the model\'s word for it', () => {
    expect(addressOrigin(URL_A, [reply(`see ${URL_A}`)])).toBe('unknown');
    expect(addressOrigin(URL_A, [reply('', call('run_python', { stdout: URL_A }))])).toBe('unknown');
    expect(addressOrigin(URL_A, [reply('', call('read_artifact', { content: URL_A }))])).toBe('unknown');
    expect(addressOrigin(URL_A, [reply('', call('source', { ref_resolved: { url: URL_A } }, { refs: [{ url: URL_A }] }))])).toBe('unknown');
    expect(addressOrigin(URL_A, [reply('', call('web_fetch', { error: `no ${URL_A}` }))])).toBe('unknown');
  });

  it('counts what an extension tool found, unless it says the text is the model\'s', () => {
    expect(addressOrigin(URL_A, [reply('', call('part_lookup', { url: URL_A }))])).toBe('known');
    expect(addressOrigin(URL_A, [reply('', call('part_lookup', { url: URL_A, model_text: true }))])).toBe('unknown');
  });

  it('a known page with something added is another address', () => {
    const found = [reply('', call('search', { results: [{ url: 'https://example.org/page' }] }))];
    expect(addressOrigin('https://example.org/page?d=secret', found)).toBe('unknown');
  });

  it('says when an address came only from a file', () => {
    const fromFile = call('search_user_docs', { results: [{ text: `go to ${URL_A}` }] });
    expect(addressOrigin(URL_A, [reply('', fromFile)])).toBe('file');
    expect(addressOrigin(URL_A, [reply('', call('source', { answer: URL_A }, { refs: [{ document_id: 'd1' }] }))])).toBe('file');
    expect(addressOrigin(URL_A, [reply('', fromFile), user(URL_A)])).toBe('known');
  });

  it('counts pages a research job read, not its notes', () => {
    const read = { t: 1, type: 'tool_result', outcome: 'resolved', ref: { url: URL_A } };
    expect(addressOrigin(URL_A, [], [], [read])).toBe('known');
    expect(addressOrigin(URL_A, [], [], [{ t: 1, type: 'note', claim: URL_A }])).toBe('unknown');
  });

  it('opens Munin\'s own pages and paper identifiers without asking', () => {
    expect(addressOrigin(`${window.location.origin}/c/1`, [])).toBe('known');
    for (const u of ['https://doi.org/10.1038/nature12373', 'https://arxiv.org/abs/2505.13545', 'https://pubmed.ncbi.nlm.nih.gov/12345/']) {
      expect(addressOrigin(u, [])).toBe('known');
    }
    expect(addressOrigin('https://doi.org/10.1038/x?d=secret', [])).toBe('unknown');
    expect(addressOrigin('https://doi.org.example.net/10.1038/x', [])).toBe('unknown');
  });
});

describe('isOwnImage', () => {
  it('accepts this app only, however the address is written', () => {
    expect(isOwnImage('/api/artifacts/c/a')).toBe(true);
    for (const u of ['https://example.org/x.png', '//example.org/x.png', '/\\example.org/x.png', 'http:\\\\example.org/x.png']) {
      expect(isOwnImage(u)).toBe(false);
    }
  });
});

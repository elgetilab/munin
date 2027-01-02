import type { Page } from '@playwright/test';

/** Every pack (backend/retrieval/packs.py), as an installation has them by default. */
export const ALL_PACKS = ['corpus', 'science'];

/**
 * The addresses that answer 404 `pack_off` without the corpus pack, by the app's own path.
 * The science pack has none. src/packs.test.tsx compares this with the routes.
 */
const CORPUS = [
  /^\/api\/(embedding_map|tags|admin\/ingest)(\/|$)/,
  /^\/(citations|references|author|co-authors|paper)\//,
  /^\/graph\/stats$/,
  /^\/search\/(hybrid|similar-by-authors)$/,
];

export function isPackOff(path: string, packs: readonly string[]): boolean {
  return !packs.includes('corpus') && CORPUS.some(re => re.test(path));
}

/** The packs of each page's mocked server (mock.ts). test.ts watches the page by them. */
export const packsOfPage = new WeakMap<Page, readonly string[]>();

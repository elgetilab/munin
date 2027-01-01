import { vi } from 'vitest';

/**
 * Runs `body` as a page under a host application's path, at /munin/. Modules read
 * the path once as they load, so `body` has to import what it tests.
 */
export async function underHost(body: () => Promise<void>): Promise<void> {
  const tags = [['munin-base', '/munin/'], ['munin-embedded', '1']].map(([name, content]) => {
    const tag = document.createElement('meta');
    tag.setAttribute('name', name);
    tag.setAttribute('content', content);
    document.head.append(tag);
    return tag;
  });
  window.history.replaceState(null, '', '/munin/');
  vi.resetModules();
  try {
    await body();
  } finally {
    tags.forEach(tag => tag.remove());
    vi.resetModules();
    window.history.replaceState(null, '', '/');
  }
}

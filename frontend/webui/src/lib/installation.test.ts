import { describe, expect, it } from 'vitest';
import { underHost } from '../test/underHost';
import { HAS, installationOf } from './installation';

const sources = import.meta.glob('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;

describe('what an installation has', () => {
  it('is everything in Munin itself, and nothing of it in a host application', async () => {
    expect(new Set(Object.values(HAS))).toEqual(new Set([true]));
    expect(new Set(Object.values(installationOf(true)))).toEqual(new Set([false]));
    await underHost(async () => {
      const there = await import('./installation');
      expect(there.HAS).toEqual(installationOf(true));
    });
  });

  it('is asked here: only what deals with addresses or the session looks at the mode itself', () => {
    const asking = Object.entries(sources)
      .filter(([file, text]) => !/\.test\.|\/test\//.test(file) && /\bEMBEDDED\b/.test(text.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, '')))
      .map(([file]) => file.replace(/^\.\//, 'lib/').replace(/^\.\.\//, ''));
    expect(asking.sort()).toEqual(['lib/base.ts', 'lib/installation.ts', 'lib/knownAddresses.ts', 'lib/session.ts', 'lib/theme.ts', 'lib/urls.ts']);
  });

  it('decides the tabs of Settings and what #api opens', async () => {
    const own = await import('./settingsTabs');
    expect(own.SETTINGS_TABS).toContain('api');
    expect(own.settingsTabFromHash('#api')).toBe('api');
    await underHost(async () => {
      const there = await import('./settingsTabs');
      expect(there.SETTINGS_TABS).toEqual(['general', 'personalization', 'documents', 'credit']);
      expect(there.settingsTabFromHash('#api')).toBe('general');
      expect(there.settingsTabFromHash('#credit')).toBe('credit');
      expect(there.settingsTabFromHash('#other')).toBeNull();
    });
  });
});

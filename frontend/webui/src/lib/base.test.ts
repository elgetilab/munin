import { addressesAt, parseBase } from './base';
import { underHost } from '../test/underHost';

const ORIGIN = window.location.origin;
const at = addressesAt('/munin/', true);

afterEach(() => window.history.replaceState(null, '', '/'));

describe('the path in the meta tag', () => {
  it('is a plain path with a slash at both ends, or the root', () => {
    for (const ok of ['/', '/munin/', '/apps/lab-1/munin/', '/a.b/~c_d/']) expect(parseBase(ok)).toBe(ok);
    for (const bad of [null, '', 'munin/', '/munin', '//evil.example/', '/\\evil/', 'https://evil.example/', '/a/../b/', '/a//b/', '/a b/', '/a?b/', '/"><script>/']) {
      expect(parseBase(bad), String(bad)).toBe('/');
    }
  });
});

describe('at the root', () => {
  const root = addressesAt('/', false);
  it('changes no address at all', () => {
    for (const a of ['/', '/c/x', '/api/chats?x=1#y', 'c/x', '../x', '//h/x', 'https://example.org/', '#a', '', 'mailto:a@b.c', '/munin/c/x']) {
      expect(root.appUrl(a)).toBe(a);
      expect(root.appPath(a)).toBe(a);
      expect(root.storedUrl(a)).toBe(a);
    }
    expect(root.isInsideApp('/anything')).toBe(true);
    expect(root.isInsideApp('https://example.org/')).toBe(false);
  });
});

describe('under a path', () => {
  it('puts the path in front of app addresses, once', () => {
    expect(at.appUrl('/')).toBe('/munin/');
    expect(at.appUrl('/c/x?a=1#b')).toBe('/munin/c/x?a=1#b');
    expect(at.appUrl(at.appUrl('/c/x'))).toBe('/munin/c/x');
    expect(at.appUrl('/?project=p')).toBe('/munin/?project=p');
    expect(at.appUrl('/munin')).toBe('/munin');
    expect(at.appUrl('/munin-other/x')).toBe('/munin/munin-other/x');
  });

  it('leaves everything that is not an app address', () => {
    for (const a of ['https://example.org/x', '//example.org/x', '/\\example.org/x', '#composer', 'data:image/png;base64,AA', 'blob:x', '']) {
      expect(at.appUrl(a)).toBe(a);
    }
  });

  it('takes the path off the address bar again', () => {
    expect(at.appPath('/munin/')).toBe('/');
    expect(at.appPath('/munin')).toBe('/');
    expect(at.appPath('/munin/c/x')).toBe('/c/x');
    expect(at.appPath('/munin-other/x')).toBe('/munin-other/x');
  });
});

describe('an address out of a chat, under a path', () => {
  it('gets the path if it is one of Munin\'s', () => {
    expect(at.storedUrl('/api/artifacts/c1/a1?v=2#p')).toBe('/munin/api/artifacts/c1/a1?v=2#p');
    expect(at.storedUrl('/paper/10.1000%2Fx/pdf')).toBe('/munin/paper/10.1000%2Fx/pdf');
    expect(at.storedUrl('/api/personas/munin/icon')).toBe('/munin/api/personas/munin/icon');
    expect(at.storedUrl('/c/x')).toBe('/munin/c/x');
    expect(at.storedUrl('/')).toBe('/munin/');
    expect(at.storedUrl('/munin/api/artifacts/c1/a1')).toBe('/munin/api/artifacts/c1/a1');
  });

  it('stays what it is if it is the host\'s or somebody else\'s', () => {
    for (const a of ['/admin/delete?id=1', '/munin-other/x', '/apis/x', 'https://example.org/api/x', '//example.org/api/x', 'mailto:a@b.c', `${ORIGIN}/api/x`]) {
      expect(new URL(at.storedUrl(a), ORIGIN).href, a).toBe(new URL(a, ORIGIN).href);
      expect(at.isInsideApp(a), a).toBe(false);
    }
  });

  // Every one of these is a page of the host, or may become one on its way there.
  it.each([
    '/api/../admin', '/api/../../admin', '/munin/../admin', '/munin/%2e%2e/admin', '/munin/.%2E/admin',
    '/munin/..%2fadmin', '/api/..%2f..%2fadmin', '/munin/..%252fadmin', '/munin/..%5cadmin', '/munin/%zz/..%2fadmin',
    '/munin/..;/admin', '/munin/%2e%2e;/admin', '/api/..;/..;/admin', '/munin/..;a=b/admin', '/munin/..%3b/admin', '/munin/c/..;',
    '\\admin', '/\tadmin', ' /admin', '/munin\\..\\admin', `${ORIGIN}/munin/../admin`, `${ORIGIN}/munin/..%2fadmin`,
  ])('%j is not inside', (address) => {
    expect(at.isInsideApp(address)).toBe(false);
    expect(new URL(at.storedUrl(address), ORIGIN).pathname).not.toMatch(/^\/munin\/admin/);
  });

  it.each(['/\t/example.org/x', '/\\example.org/x', '\\\\example.org/x', 'blob:https://chat.muninai.org/munin/x', 'javascript:alert(1)'])(
    '%j is not inside either', (address) => { expect(at.isInsideApp(address)).toBe(false); });

  // The browser reads these against the address bar, so that is how they are checked.
  it('a relative address is checked where it leads', () => {
    window.history.replaceState(null, '', '/munin/c/x');
    expect(at.isInsideApp('../../admin')).toBe(false);
    expect(at.storedUrl('../../admin')).toBe(`${ORIGIN}/admin`);
    expect(at.isInsideApp('../knowledge')).toBe(true);
    expect(at.storedUrl('../knowledge')).toBe(`${ORIGIN}/munin/knowledge`);
    window.history.replaceState(null, '', '/munin/');
    expect(at.isInsideApp('../knowledge')).toBe(false);
  });
});

describe('the page under a path', () => {
  it('asks, links and navigates under it', async () => {
    await underHost(async () => {
      const { appLocation, pushUrl, BASE, EMBEDDED } = await import('./base');
      const { AUTH_BASE, CHAT_URL } = await import('./urls');
      const { usageSummaryCsvUrl, documentFileUrl, sandboxArtifactId } = await import('./api');
      const { jobZipUrl } = await import('./jobsApi');
      const { VAD_ASSET_BASE } = await import('./voice/vad');
      const nav = await import('./nav');
      expect([BASE, EMBEDDED, AUTH_BASE, CHAT_URL]).toEqual(['/munin/', true, '/munin', `${ORIGIN}/munin`]);
      expect(usageSummaryCsvUrl('a', 'b')).toMatch(/^\/munin\/api\/usage\//);
      expect(documentFileUrl('d')).toBe('/munin/api/documents/d/file');
      expect(jobZipUrl('j')).toBe('/munin/api/jobs/j/zip?area=results');
      expect(VAD_ASSET_BASE).toBe('/munin/vad/');
      // Stored addresses are still read as they are stored.
      expect(sandboxArtifactId('/api/artifacts/c1/ab12')).toBe('ab12');

      pushUrl(null, '/c/1');
      expect(window.location.pathname).toBe('/munin/c/1');
      expect(appLocation().pathname).toBe('/c/1');
      nav.syncOverlayHistory({ view: 'settings', project: null, drawer: false, hash: '#api' });
      expect(window.location.pathname + window.location.hash).toBe('/munin/c/1#api');
      nav.syncChatPath('/c/2');
      expect(window.location.pathname + window.location.hash).toBe('/munin/c/2#api');
      nav.dropStaleOverlayEntry();
      nav.pushAppPath('/knowledge');
      expect(window.location.pathname).toBe('/munin/knowledge');
    });
  });

  it('puts the slash behind /munin, where the theme cookie is not seen', async () => {
    await underHost(async () => {
      window.history.replaceState({ a: 1 }, '', '/munin?project=p#api');
      await import('./base');
      expect(window.location.href).toBe(`${ORIGIN}/munin/?project=p#api`);
      expect(window.history.state).toEqual({ a: 1 });
    });
  });

  it('takes the admin link out of the address and keeps the path', async () => {
    await underHost(async () => {
      window.history.replaceState(null, '', '/munin/?admin=review&week=2026-W50&x=1#h');
      const { takeAdminDeepLink } = await import('./adminLink');
      expect(takeAdminDeepLink()).toEqual({ tab: 'review', week: '2026-W50' });
      expect(window.location.href).toBe(`${ORIGIN}/munin/?x=1#h`);
    });
  });

  it('keeps the theme cookie to itself and offers no install', async () => {
    await underHost(async () => {
      const set = vi.spyOn(document, 'cookie', 'set');
      const { setThemePref } = await import('./theme');
      setThemePref('light');
      expect(set.mock.calls[0][0]).toMatch(/^munin_theme=light; Path=\/munin\/; /);
      expect(set.mock.calls[0][0]).not.toMatch(/Domain/);
      set.mockRestore();
      localStorage.setItem('munin_pwa_first_reply_visit', 'earlier');
      const { installBannerEligible } = await import('./installBanner');
      expect(installBannerEligible()).toBe(false);
      localStorage.removeItem('munin_pwa_first_reply_visit');
    });
  });
});

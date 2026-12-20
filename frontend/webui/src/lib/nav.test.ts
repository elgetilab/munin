import { syncOverlayHistory, readOverlayEntry, dropStaleOverlayEntry } from './nav';

// Settings' entry carries its tab in the hash (#api); the page under it does not,
// so Back never lands on a URL that would open Settings again on reload.
describe('overlay history hash', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/c/1');
    dropStaleOverlayEntry();
  });

  it('puts the Settings tab on the overlay entry only, and follows tab changes in place', () => {
    const before = window.history.length;
    syncOverlayHistory({ view: 'settings', project: null, drawer: false, hash: '#general' });
    expect(window.location.hash).toBe('#general');
    expect(window.history.length).toBe(before + 1);
    expect(readOverlayEntry().depth).toBe(1);

    syncOverlayHistory({ view: 'settings', project: null, drawer: false, hash: '#api' });
    expect(window.location.pathname + window.location.hash).toBe('/c/1#api');
    expect(window.history.length).toBe(before + 1);

    // Another view takes over the entry and drops the tab.
    syncOverlayHistory({ view: 'admin', project: null, drawer: false, hash: '' });
    expect(window.location.hash).toBe('');
    expect(readOverlayEntry().view).toBe('admin');
  });
});

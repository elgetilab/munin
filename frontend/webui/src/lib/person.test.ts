import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { clearActiveStream, fetchMe, readActiveStream } from './api';
import { LAST_PERSON_KEY, _resetPersonForTests } from './person';
import { _resetSessionForTests, reportApiFailure, sessionChecked } from './session';
import { forgetOtherPeople } from '../stores/forgetPerson';
import { _resetChatStoreForTests, useChatStore } from '../stores/chatStore';
import { _resetUiStoreForTests, useUiStore } from '../stores/uiStore';
import { _resetUserStoreForTests, useUserStore } from '../stores/userStore';
import { _resetWorkspaceStoreForTests, useWorkspaceStore } from '../stores/workspaceStore';

const ME = 'https://auth.muninai.org/auth/me';
const answer = (user?: string) => server.use(http.get(ME, () => HttpResponse.json({ user, email: 'a@b.c', name: 'A', full_name: 'A', nickname: '', avatar: '' })));
const reload = vi.fn();

const OTHERS = { 'host.session': 'h', theme: 'dark', munin: 'x', munin_pwa_dismissed: '1' };

function leaveNotes() {
  useWorkspaceStore.getState().addReportedChat('c9');
  useWorkspaceStore.getState().setIsEphemeral(true);
  localStorage.setItem('munin.active_stream', JSON.stringify({ stream_id: 's', conversation_id: 'c9' }));
  localStorage.setItem('munin_reported_chats', '["c8"]');
  localStorage.setItem('munin_starred_chats', '["c7"]');
  sessionStorage.setItem('munin_session_started', '1');
  sessionStorage.setItem('host', 'h');
  for (const [k, v] of Object.entries(OTHERS)) localStorage.setItem(k, v);
  useUiStore.getState().setSidebarOpen(false);
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  _resetPersonForTests();
  _resetSessionForTests();
  _resetChatStoreForTests();
  _resetUiStoreForTests();
  _resetUserStoreForTests();
  _resetWorkspaceStoreForTests();
  reload.mockReset();
  window.history.replaceState(null, '', '/c/mine?x=1');
  forgetOtherPeople(reload);
});
afterEach(() => {
  clearActiveStream();
  window.history.replaceState(null, '', '/');
});

const notesKept = () => {
  expect(readActiveStream()?.conversation_id).toBe('c9');
  expect(useWorkspaceStore.getState().isEphemeral).toBe(true);
  expect(localStorage.getItem('munin-workspace')).toContain('c9');
  expect(reload).not.toHaveBeenCalled();
};

it('the first time it deletes nothing and remembers who it was', async () => {
  leaveNotes();
  answer('u1');
  await fetchMe();
  notesKept();
  expect(localStorage.getItem(LAST_PERSON_KEY)).toBe('u1');
});

it('keeps everything for the same person, and when the answer names nobody', async () => {
  leaveNotes();
  localStorage.setItem(LAST_PERSON_KEY, 'u1');
  answer('u1');
  await fetchMe();
  notesKept();
  answer(undefined);
  await fetchMe();
  notesKept();
  expect(localStorage.getItem(LAST_PERSON_KEY)).toBe('u1');
});

it('for somebody else it deletes the notes, and only those', async () => {
  leaveNotes();
  localStorage.setItem(LAST_PERSON_KEY, 'u1');
  forgetOtherPeople(reload);
  answer('h-ada');
  await fetchMe();

  expect(readActiveStream()).toBeNull();
  for (const key of ['munin-workspace', 'munin_reported_chats', 'munin_starred_chats']) expect(localStorage.getItem(key), key).toBeNull();
  expect(sessionStorage.getItem('host')).toBe('h');
  for (const [k, v] of Object.entries(OTHERS)) expect(localStorage.getItem(k), k).toBe(v);
  expect(localStorage.getItem('munin-ui')).toContain('"sidebarOpen":false');
  expect(useWorkspaceStore.getState().isEphemeral).toBe(false);
  expect(useWorkspaceStore.getState().reportedChats.size).toBe(0);
  expect(localStorage.getItem(LAST_PERSON_KEY)).toBe('h-ada');

  // In place, so that what this person has typed or opened meanwhile stays.
  expect(reload).not.toHaveBeenCalled();
  expect(window.location.pathname + window.location.search).toBe('/c/mine?x=1');
});

it('at the start it keeps what the new person did while the answer was on its way', async () => {
  localStorage.setItem(LAST_PERSON_KEY, 'u1');
  _resetPersonForTests();
  forgetOtherPeople(reload);
  useWorkspaceStore.getState().setIsEphemeral(true);
  useWorkspaceStore.getState().setActiveProjectId('p1');
  useChatStore.setState({ messages: [{ id: 'm', role: 'user', content: 'mine' }] as never });
  answer('u2');
  await fetchMe();
  expect(useWorkspaceStore.getState().isEphemeral).toBe(true);
  expect(useWorkspaceStore.getState().activeProjectId).toBe('p1');
  expect(useChatStore.getState().messages).toHaveLength(1);
});

it('at the start it drops the old notes from memory when another tab has deleted them already', async () => {
  leaveNotes();
  localStorage.setItem(LAST_PERSON_KEY, 'u1');
  _resetPersonForTests();
  forgetOtherPeople(reload);
  localStorage.setItem(LAST_PERSON_KEY, 'u2');
  answer('u2');
  await fetchMe();
  expect(useWorkspaceStore.getState().reportedChats.size).toBe(0);
  expect(useWorkspaceStore.getState().isEphemeral).toBe(false);
});

describe('another tab signs in as somebody else', () => {
  const theirs = '{"state":{"reportedChats":["theirs"]},"version":0}';
  const otherTab = (key: string) => {
    localStorage.setItem(LAST_PERSON_KEY, 'u2');
    localStorage.setItem('munin-workspace', theirs);
    window.dispatchEvent(new StorageEvent('storage', { key }));
  };

  it('this one starts again at once, and writes nothing of the other person back', async () => {
    leaveNotes();
    answer('u1');
    await fetchMe();
    useChatStore.setState({ conversationId: 'c9', messages: [{ id: 'm', role: 'user', content: 'secret' }] as never });
    otherTab('host.session');
    expect(reload).not.toHaveBeenCalled();
    otherTab(LAST_PERSON_KEY);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe('/');
    expect(useChatStore.getState().messages).toEqual([]);
    expect(useWorkspaceStore.getState().reportedChats.size).toBe(0);
    // Also not with a last click before the page is gone.
    useWorkspaceStore.getState().toggleEphemeral();
    expect(localStorage.getItem('munin-workspace')).toBe(theirs);
  });

  it('a page that comes back with Back notices it too', async () => {
    answer('u1');
    await fetchMe();
    localStorage.setItem(LAST_PERSON_KEY, 'u2');
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: false }));
    expect(reload).not.toHaveBeenCalled();
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('nothing happens for the same person, or when the name is deleted', async () => {
    leaveNotes();
    answer('u1');
    await fetchMe();
    window.dispatchEvent(new StorageEvent('storage', { key: LAST_PERSON_KEY }));
    localStorage.removeItem(LAST_PERSON_KEY);
    window.dispatchEvent(new StorageEvent('storage', { key: LAST_PERSON_KEY }));
    notesKept();
  });

  it('a page without an answer of its own forgets the old notes and stays', () => {
    leaveNotes();
    localStorage.setItem(LAST_PERSON_KEY, 'u1');
    _resetPersonForTests();
    forgetOtherPeople(reload);
    otherTab(LAST_PERSON_KEY);
    expect(useWorkspaceStore.getState().reportedChats.size).toBe(0);
    expect(reload).not.toHaveBeenCalled();
    expect(window.location.pathname).toBe('/c/mine');
  });
});

it('notices it in a tab that was open, and leaves the other person\'s chat', async () => {
  answer('u1');
  await fetchMe();
  useChatStore.setState({ conversationId: 'c9', messages: [{ id: 'm', role: 'user', content: 'secret' }] as never });
  useUserStore.setState({ isAdmin: true });
  useUiStore.setState({ artifactDraftChanged: true });
  // Another tab has signed in as u2 and put the notes right; u2 has some by now.
  localStorage.setItem(LAST_PERSON_KEY, 'u2');
  localStorage.setItem('munin-workspace', '{"state":{"reportedChats":["theirs"]},"version":0}');
  answer('u2');
  reportApiFailure('network');
  await sessionChecked();

  expect(useChatStore.getState().messages).toEqual([]);
  expect(useChatStore.getState().conversationId).toBeNull();
  expect(useUserStore.getState().isAdmin).toBe(false);
  expect(useUiStore.getState().artifactDraftChanged).toBe(false);
  expect(localStorage.getItem('munin-workspace')).toContain('theirs');
  expect(window.location.pathname).toBe('/');
  expect(reload).toHaveBeenCalledTimes(1);
});

it('does not keep the old name when the browser cannot write', async () => {
  localStorage.setItem(LAST_PERSON_KEY, 'u1');
  const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError'); });
  answer('u2');
  await fetchMe();
  write.mockRestore();
  expect(localStorage.getItem(LAST_PERSON_KEY)).toBeNull();
});

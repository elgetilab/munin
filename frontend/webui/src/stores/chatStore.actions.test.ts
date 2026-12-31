import { waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { AUTH_BASE } from '../lib/urls';
import { server } from '../test/msw-server';
import { useChatStore, _resetChatStoreForTests, INITIAL_STREAMING } from './chatStore';
import type { Action, ActionStatus } from '../lib/types';

const makeAction = (id: string, status: ActionStatus = 'pending', message_id = 'saved-a'): Action => ({
  id, message_id, status, tool_call_id: `tc-${id}`, tool: 'update_stock', target: 'A-100', old_text: '3', new_text: '5',
  arguments_text: '{}', result_text: null, error: null, created_at: '', expires_at: '', decided_at: null, finished_at: null,
});

const chat = (id: string, extra: Record<string, unknown> = {}) => ({
  id, title: 'T', persona: 'munin', created_at: '', updated_at: '', summary: null, plan: null, active_stream: null,
  messages: [{ id: 'u1', role: 'user', content: 'q', created_at: '' }, { id: 'saved-a', role: 'assistant', content: 'a', created_at: '' }],
  ...extra,
});

function sse(events: Array<[string, unknown]>): Response {
  return new Response(events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(''),
    { headers: { 'Content-Type': 'text/event-stream' } });
}

const store = () => useChatStore.getState();
const statuses = () => store().actions.map(a => `${a.id}:${a.status}`);

beforeEach(() => { _resetChatStoreForTests(); });
afterEach(() => { vi.useRealTimers(); });

describe('the actions of a chat', () => {
  it('come with the event, once each, under the saved id of the answer', async () => {
    server.use(http.post('/api/chat/completions', () => sse([
      ['conversation', { id: 'c1', title: 'T', is_new: true, stream_id: 's-act1' }],
      ['token', { content: 'Asked for your approval.' }],
      ['action_pending', { actions: [makeAction('a1'), makeAction('a2')] }],
      ['action_pending', { actions: [makeAction('a1')] }],
      ['done', { finish_reason: 'action_approval', message_ids: { user: 'u', assistant: 'saved-a' } }],
    ])));
    await store().sendMessage('change it', 'munin');
    expect(statuses()).toEqual(['a1:pending', 'a2:pending']);
    expect(store().messages.at(-1)?.id).toBe('saved-a');
    expect(store().actionsPoll).toBe(false);
  });

  it('come back with a reload, and go with a new chat', async () => {
    server.use(http.get('/api/chats/c1', () => HttpResponse.json(chat('c1', { actions: [makeAction('a1')], actions_poll: false }))));
    await store().loadConversation('c1');
    expect(statuses()).toEqual(['a1:pending']);
    store().clearConversation();
    expect(store()).toMatchObject({ actions: [], actionsPoll: false, decidingAction: null });
  });

  it('are none when an older server sends no such fields', async () => {
    server.use(http.get('/api/chats/c1', () => HttpResponse.json(chat('c1'))));
    await store().loadConversation('c1');
    expect(store()).toMatchObject({ actions: [], actionsPoll: false });
  });

  it('ignores a list for a chat that is no longer open', () => {
    useChatStore.setState({ conversationId: 'c2', actions: [] });
    store().applyActionList('c1', { actions: [makeAction('a1', 'running')], poll: true });
    expect(store()).toMatchObject({ actions: [], actionsPoll: false });
  });

  it('are asked for again when a new message withdrew them', async () => {
    useChatStore.setState({ conversationId: 'c1', actions: [makeAction('a1')] });
    server.use(
      http.post('/api/chat/completions', () => sse([
        ['conversation', { id: 'c1', title: 'T', is_new: false, stream_id: 's-act2' }],
        ['done', { finish_reason: 'stop' }],
      ])),
      http.get('/api/chats/c1/actions', () => HttpResponse.json({ actions: [makeAction('a1', 'withdrawn')], poll: false })),
    );
    await store().sendMessage('something else', 'munin');
    await waitFor(() => expect(statuses()).toEqual(['a1:withdrawn']));
  });
});

describe('polling a running action', () => {
  it('goes on over a failed request, then reads the chat again and attaches to the new turn', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let polls = 0;
    let loads = 0;
    let artifacts = 0;
    server.use(
      http.get('/api/chats/c1', () => {
        loads++;
        return HttpResponse.json(loads === 1
          ? chat('c1', { actions: [makeAction('a1', 'running')], actions_poll: true })
          : chat('c1', { actions: [makeAction('a1', 'done')], actions_poll: false, active_stream: { stream_id: 's-act3', done: false, last_seq: 1 } }));
      }),
      http.get('/api/chats/c1/actions', () => {
        polls++;
        if (polls === 1) return new HttpResponse(null, { status: 502 });
        return HttpResponse.json(polls === 2
          ? { actions: [makeAction('a1', 'running')], poll: true }
          : { actions: [makeAction('a1', 'done')], poll: false });
      }),
      http.get('/api/chats/c1/artifacts', () => { artifacts++; return HttpResponse.json({ artifacts: [], total: 0 }); }),
      http.get('/api/chat/completions/resume', () => sse([
        ['conversation', { id: 'c1', title: 'T', is_new: false, stream_id: 's-act3' }],
        ['token', { content: 'It is now 5.' }],
        ['done', { finish_reason: 'stop', message_ids: { assistant: 'a-next' } }],
      ])),
    );
    await store().loadConversation('c1');
    // As after a Stop: the phase must not keep the new turn from showing.
    useChatStore.setState({ streaming: { ...INITIAL_STREAMING, phase: 'done' } });
    expect(store().actionsPoll).toBe(true);
    for (let i = 0; i < 3; i++) await vi.advanceTimersByTimeAsync(2100);
    await waitFor(() => expect(store().messages.at(-1)?.content).toBe('It is now 5.'));
    await waitFor(() => expect(artifacts).toBe(1));
    expect(statuses()).toEqual(['a1:done']);
    expect(store().actionsPoll).toBe(false);
    await vi.advanceTimersByTimeAsync(10_000);
    expect([polls, loads]).toEqual([3, 2]);
  });

  it('stops when the user opens another chat, and never comes back to the first', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let polls = 0;
    server.use(
      http.get('/api/chats/c1', () => HttpResponse.json(chat('c1', { actions: [makeAction('a1', 'running')], actions_poll: true }))),
      http.get('/api/chats/c2', () => HttpResponse.json(chat('c2'))),
      http.get('/api/chats/c1/actions', () => { polls++; return HttpResponse.json({ actions: [makeAction('a1', 'done')], poll: false }); }),
    );
    await store().loadConversation('c1');
    await store().loadConversation('c2');
    await vi.advanceTimersByTimeAsync(10_000);
    expect(polls).toBe(0);
    expect(store()).toMatchObject({ conversationId: 'c2', actions: [], actionsPoll: false });
  });

  it('drops the reload of a chat that was left while it was on its way', async () => {
    let release = () => {};
    const held = new Promise<void>(r => { release = r; });
    server.use(
      http.get('/api/chats/c1', async () => { await held; return HttpResponse.json(chat('c1')); }),
      http.get('/api/chats/c2', () => HttpResponse.json(chat('c2'))),
    );
    useChatStore.setState({ conversationId: 'c1' });
    const refresh = store().loadConversation('c1', { refresh: true });
    await store().loadConversation('c2');
    release();
    expect(await refresh).toBeNull();
    expect(store().conversationId).toBe('c2');
  });

  it('gives up when the chat is gone', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.use(http.get('/api/chats/c1/actions', () =>
      HttpResponse.json({ detail: { error: { code: 'not_found', message: 'Not found.' } } }, { status: 404 })));
    useChatStore.setState({ conversationId: 'c1' });
    store().applyActionList('c1', { actions: [makeAction('a1', 'running')], poll: true });
    await vi.advanceTimersByTimeAsync(1100);
    await waitFor(() => expect(store().actionsPoll).toBe(false));
  });
});

describe('deciding', () => {
  it('sends one request at a time, whichever card it is for', async () => {
    const calls: string[] = [];
    server.use(http.post('/api/chats/c1/actions/:id/approve', ({ params }) => {
      calls.push(String(params.id));
      return HttpResponse.json({ actions: [makeAction('a1', 'running'), makeAction('a2')], poll: true }, { status: 202 });
    }));
    useChatStore.setState({ conversationId: 'c1', actions: [makeAction('a1'), makeAction('a2')] });
    await Promise.all([store().decideAction('c1', 'a1', 'approve'), store().decideAction('c1', 'a2', 'approve')]);
    expect(calls).toEqual(['a1']);
    expect(store()).toMatchObject({ actionsPoll: true, decidingAction: null });
  });

  it('finds out about an approval whose answer was lost', async () => {
    server.use(
      http.post('/api/chats/c1/actions/a1/approve', () => HttpResponse.error()),
      http.get('/api/chats/c1/actions', () => HttpResponse.json({ actions: [makeAction('a1', 'running')], poll: true })),
    );
    useChatStore.setState({ conversationId: 'c1', actions: [makeAction('a1')] });
    expect(await store().decideAction('c1', 'a1', 'approve')).toBeNull();
    expect(statuses()).toEqual(['a1:running']);
    expect(store().actionsPoll).toBe(true);
  });
});

describe('an answer and its stream', () => {
  it('shows an answer once that was saved before its stream ended', async () => {
    server.use(
      http.get('/api/chats/c1', () => HttpResponse.json(chat('c1', { active_stream: { stream_id: 's-act5', done: false, last_seq: 1 } }))),
      http.get('/api/chat/completions/resume', () => sse([
        ['conversation', { id: 'c1', title: 'T', is_new: false, stream_id: 's-act5' }],
        ['token', { content: 'a' }],
        ['done', { finish_reason: 'stop', message_ids: { user: 'u1', assistant: 'saved-a' } }],
      ])),
    );
    await store().loadConversation('c1');
    await waitFor(() => expect(store().streaming.phase).toBe('idle'));
    expect(store().messages.map(m => m.id)).toEqual(['u1', 'saved-a']);
  });

  it('leaves the text of the proposing step only in the answer', async () => {
    server.use(http.post('/api/chat/completions', () => sse([
      ['token', { content: 'Let me look.' }],
      ['tool_call', { id: 't1', name: 'calculate', arguments: {} }],
      ['tool_result', { id: 't1', result: {} }],
      ['token', { content: 'I will set it.\n' }],
      ['tool_call', { id: 't2', name: 'update_stock', arguments: {} }],
      ['tool_result', { id: 't2', result: { status: 'awaiting_action_approval' } }],
      ['token', { content: 'I will set it.\n\nAsked for your approval to run update_stock.' }],
      ['done', { finish_reason: 'action_approval', narration_in_log: true, message_ids: {} }],
    ])));
    await store().sendMessage('go', 'munin');
    const last = store().messages.at(-1);
    expect(last?.content).toBe('I will set it.\n\nAsked for your approval to run update_stock.');
    expect(last?.tool_calls?.map(t => t.step_text)).toEqual(['Let me look.', undefined]);
  });
});

describe('a message refused while an action runs', () => {
  const refusal = 'An action of this chat is still running. Try again when it has finished.';
  const open = () => useChatStore.setState({ conversationId: 'c1', actions: [makeAction('a1')], messages: chat('c1').messages as never });

  beforeEach(() => {
    server.use(http.post('/api/chat/completions', () =>
      HttpResponse.json({ detail: { error: { code: 'action_running', message: refusal } } }, { status: 409 })));
  });

  it('goes back to the composer, and the chat is read again when the action ends', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.use(
      http.get('/api/chats/c1/actions', () => HttpResponse.json({ actions: [makeAction('a1', 'done')], poll: false })),
      http.get('/api/chats/c1', () => HttpResponse.json(chat('c1', { actions: [makeAction('a1', 'done')], actions_poll: false }))),
      http.get('/api/chats/c1/artifacts', () => HttpResponse.json({ artifacts: [], total: 0 })),
    );
    open();
    await store().sendMessage('a long message', 'munin');
    expect(store()).toMatchObject({ unsent: 'a long message', error: refusal, actionsPoll: true });
    expect(store().messages.map(m => m.id)).toEqual(['u1', 'saved-a']);
    await vi.advanceTimersByTimeAsync(1100);
    await waitFor(() => expect(store().actionsPoll).toBe(false));
    expect(store()).toMatchObject({ unsent: 'a long message', error: null });
    expect(statuses()).toEqual(['a1:done']);
  });

  it.each([['an Edit', 'q, but shorter', 'q, but shorter'], ['a Retry', 'q', null]])('%s puts the replaced messages back', async (_, text, unsent) => {
    open();
    await store().sendMessage(text, 'munin', false, undefined, undefined, undefined, undefined, 'u1');
    expect(store().messages.map(m => m.id)).toEqual(['u1', 'saved-a']);
    expect(store().unsent).toBe(unsent);
  });
});

describe('a plan the persona asks approval for', () => {
  it('puts the plan of plan_approval_required on the answer', async () => {
    const plan = { conversation_id: 'c1', items: [{ id: 's1', title: 'Do it', status: 'pending' }], requires_approval: false, approved_at: null, approval_mode: 'each', created_at: '', updated_at: '' };
    server.use(http.post('/api/chat/completions', () => sse([
      ['plan_approval_required', { tool: 'run_python', arguments: {}, plan }],
      ['done', { finish_reason: 'stop' }],
    ])));
    await store().sendMessage('go', 'munin');
    expect(store().messages.at(-1)?.plan_snapshot).toEqual(plan);
  });
});

describe('a message refused because the user is blocked', () => {
  const refusal = { error: { code: 'user_blocked', message: 'Your access has been blocked by an admin.' } };

  it('goes back to the composer and leaves no failed answer', async () => {
    server.use(http.post('/api/chat/completions', () => HttpResponse.json(refusal, { status: 403 })));
    useChatStore.setState({ conversationId: 'c1', messages: chat('c1').messages as never });
    await store().sendMessage('a long message', 'munin');
    expect(store()).toMatchObject({ unsent: 'a long message', actionsPoll: false });
    expect(store().messages.map(m => m.id)).toEqual(['u1', 'saved-a']);
    expect(store().streaming.phase).toBe('idle');
  });

  it('goes back to the composer too when the request ended at the login page', async () => {
    server.use(
      http.post('/api/chat/completions', () => HttpResponse.error()),
      http.get(`${AUTH_BASE}/auth/me`, () => HttpResponse.json(refusal, { status: 403 })),
    );
    useChatStore.setState({ conversationId: 'c1', messages: chat('c1').messages as never });
    await store().sendMessage('a long message', 'munin');
    expect(store().unsent).toBe('a long message');
    expect(store().messages.map(m => m.id)).toEqual(['u1', 'saved-a']);
  });

  it('keeps the partial answer of a turn that had begun', async () => {
    server.use(http.post('/api/chat/completions', () => new HttpResponse(
      'event: conversation\ndata: {"id":"c1","stream_id":"s1"}\n\nevent: token\ndata: {"content":"Half an answer"}\n\n'
      + `event: error\ndata: ${JSON.stringify(refusal.error)}\n\n`,
      { headers: { 'Content-Type': 'text/event-stream' } })));
    await store().sendMessage('a long message', 'munin');
    expect(store().unsent).toBeNull();
    expect(store().messages.map(m => m.role)).toEqual(['user', 'assistant']);
    expect(store().messages[1].content).toContain('Half an answer');
  });
});

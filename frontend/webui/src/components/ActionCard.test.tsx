import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { server } from '../test/msw-server';
import { ActionCard } from './ActionCard';
import { useChatStore, _resetChatStoreForTests } from '../stores/chatStore';
import type { Action, ActionStatus } from '../lib/types';

function makeAction(overrides: Partial<Action> = {}): Action {
  return {
    id: 'act_1', message_id: 'm1', tool_call_id: 'tc1', tool: 'update_stock', status: 'pending',
    target: 'Stock list, part A-100', old_text: '3', new_text: '5',
    arguments_text: '{\n  "part_no": "A-100"\n}', result_text: null, error: null,
    created_at: '2026-12-28T10:00:00Z', expires_at: '2026-12-29T10:00:00Z', decided_at: null, finished_at: null,
    ...overrides,
  };
}

const card = (a: Action, props: { disabled?: boolean; othersOpen?: boolean } = {}) =>
  <ActionCard action={a} conversationId="c1" disabled={props.disabled ?? false} othersOpen={props.othersOpen ?? false} />;

/** The card as the chat shows it: fed from the store. */
function Live() {
  const a = useChatStore(s => s.actions)[0];
  return a ? card(a) : null;
}

const approve = () => screen.getByRole('button', { name: 'Approve' });
const reject = () => screen.getByRole('button', { name: 'Reject' });

beforeEach(() => {
  _resetChatStoreForTests();
  useChatStore.setState({ conversationId: 'c1', actions: [makeAction()] });
});

describe('ActionCard content', () => {
  it('shows tool, target, old and new value and the arguments, in that order', () => {
    const { container } = render(card(makeAction()));
    expect(screen.getByText('Approve this action?')).toBeInTheDocument();
    expect([...container.querySelectorAll('dt')].map(e => e.textContent))
      .toEqual(['Tool', 'Target', 'Now', 'After', 'Exact arguments']);
    expect([...container.querySelectorAll('dd')].map(e => e.textContent))
      .toEqual(['update_stock', 'Stock list, part A-100', '3', '5', '{\n  "part_no": "A-100"\n}']);
    expect(screen.getByText(/^Expires /)).toBeInTheDocument();
  });

  it('tells no value, an empty one and the word "nothing" apart', () => {
    const { container } = render(card(makeAction({ old_text: null, new_text: '' })));
    expect(screen.getByText('nothing').tagName).toBe('SPAN');
    expect(screen.getByText('empty text')).toBeInTheDocument();
    expect(container.querySelectorAll('pre')).toHaveLength(1);
  });

  it('keeps markup in every field as text', () => {
    const evil = '<img src=x onerror="alert(1)"> **bold** [here](https://evil.example) https://evil.example';
    const all = { tool: evil, target: evil, old_text: evil, new_text: evil, arguments_text: evil };
    const { container, rerender } = render(card(makeAction(all)));
    expect(screen.getAllByText(evil)).toHaveLength(5);
    rerender(card(makeAction({ ...all, status: 'changed', result_text: evil })));
    expect(screen.getAllByText(evil)).toHaveLength(6);
    rerender(card(makeAction({ ...all, status: 'failed', error: evil })));
    expect(screen.getByTestId('action-status')).toHaveTextContent(evil);
    expect(container.querySelector('img, a, strong, script')).toBeNull();
  });
});

describe('ActionCard states', () => {
  it.each<[ActionStatus, string, Partial<Action>]>([
    ['running', 'Running...', {}],
    ['done', 'Done.', { result_text: '{"version": 4}' }],
    ['failed', 'It did not work. The part does not exist.', { error: 'The part does not exist.' }],
    ['changed', 'Not run: it changed since you were asked.', { error: 'It changed.', result_text: '{"old": 4}' }],
    ['unknown', 'Outcome unknown. It may have taken effect. Check there before you try again.', { error: 'Timed out.' }],
    ['rejected', 'Rejected.', {}],
    ['expired', 'Expired, not run. Write a message to go on.', {}],
    ['withdrawn', 'Not run: you wrote something else instead.', {}],
  ])('%s says so and offers no buttons', (status, line, extra) => {
    render(card(makeAction({ status, ...extra })));
    expect(screen.getByRole('status')).toHaveTextContent(line);
    expect(screen.queryByRole('button', { name: /Approve|Reject/ })).not.toBeInTheDocument();
    expect(screen.queryByText('Approve this action?')).not.toBeInTheDocument();
    expect(screen.queryByText(/^Expires /)).not.toBeInTheDocument();
  });

  it('shows the new preview of a changed action', () => {
    render(card(makeAction({ status: 'changed', result_text: '{"old": 4}' })));
    expect(screen.getByText('{"old": 4}')).toBeInTheDocument();
  });

  it('keeps the result of a done action folded until asked', () => {
    render(card(makeAction({ status: 'done', result_text: '{"version": 4}' })));
    expect(screen.queryByText('{"version": 4}')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show result' }));
    expect(screen.getByText('{"version": 4}')).toBeInTheDocument();
  });

  it('says that the others need a decision too', () => {
    render(card(makeAction(), { othersOpen: true }));
    expect(screen.getByRole('status')).toHaveTextContent('Munin continues when you have decided on all of them.');
  });

  it('does not take the focus by itself', () => {
    render(card(makeAction()));
    expect(document.body).toHaveFocus();
  });
});

describe('ActionCard decisions', () => {
  it('disables both buttons while it may not be decided', () => {
    render(card(makeAction(), { disabled: true }));
    expect(approve()).toBeDisabled();
    expect(reject()).toBeDisabled();
  });

  it('sends one request for a double click, with the id of its action', async () => {
    const calls: string[] = [];
    server.use(http.post('/api/chats/:cid/actions/:id/:what', ({ params }) => {
      calls.push(`${params.cid}/${params.id}/${params.what}`);
      return HttpResponse.json({ actions: [makeAction({ status: 'running' })], poll: true }, { status: 202 });
    }));
    render(<Live />);
    const button = approve();
    act(() => { button.click(); button.click(); });
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Running...'));
    expect(calls).toEqual(['c1/act_1/approve']);
    expect(screen.getByTestId('action-card')).toHaveFocus();
  });

  it('goes to the composer after Reject', async () => {
    server.use(
      http.post('/api/chats/c1/actions/act_1/reject', () =>
        HttpResponse.json({ actions: [makeAction({ status: 'rejected' })], poll: false })),
      http.get('/api/chats/c1', () => HttpResponse.json({ id: 'c1', messages: [], actions: [makeAction({ status: 'rejected' })], actions_poll: false })),
    );
    render(<><Live /><textarea id="composer-textarea" aria-label="composer" /></>);
    fireEvent.click(reject());
    await waitFor(() => expect(screen.getByLabelText('composer')).toHaveFocus());
    expect(screen.getByRole('status')).toHaveTextContent('Rejected.');
  });

  it('shows the reason when the action still waits, and takes it away on the next try', async () => {
    server.use(
      http.post('/api/chats/c1/actions/act_1/approve', () =>
        HttpResponse.json({ detail: { error: { code: 'tool_unavailable', message: 'The tool is not installed.' } } }, { status: 409 })),
      http.get('/api/chats/c1/actions', () => HttpResponse.json({ actions: [makeAction()], poll: false })),
    );
    render(<Live />);
    fireEvent.click(approve());
    expect(await screen.findByRole('alert')).toHaveTextContent('The tool is not installed.');
    expect(approve()).toBeEnabled();
    fireEvent.click(approve());
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(await screen.findByRole('alert')).toBeInTheDocument();
  });

  it('shows the real state, not an error, when it was decided or expired meanwhile', async () => {
    server.use(
      http.post('/api/chats/c1/actions/act_1/approve', () =>
        HttpResponse.json({ detail: { error: { code: 'not_pending', message: 'Already decided.' } } }, { status: 409 })),
      http.get('/api/chats/c1/actions', () => HttpResponse.json({ actions: [makeAction({ status: 'expired' })], poll: false })),
      http.get('/api/chats/c1', () => HttpResponse.json({ id: 'c1', messages: [], actions: [makeAction({ status: 'expired' })], actions_poll: false })),
    );
    render(<Live />);
    fireEvent.click(approve());
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Expired, not run.'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('says so when Munin cannot be reached', async () => {
    server.use(
      http.post('/api/chats/c1/actions/act_1/approve', () => HttpResponse.error()),
      http.get('/api/chats/c1/actions', () => HttpResponse.error()),
    );
    render(<Live />);
    fireEvent.click(approve());
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not reach Munin. Try again.');
  });

  it('does not keep saying that another action runs once that has ended', async () => {
    let running = true;
    const list = () => ({ actions: [makeAction()], poll: running });
    server.use(
      http.post('/api/chats/c1/actions/act_1/approve', () =>
        HttpResponse.json({ detail: { error: { code: 'action_running', message: 'Another action of this chat is still running.' } } }, { status: 409 })),
      http.get('/api/chats/c1/actions', () => HttpResponse.json(list())),
      http.get('/api/chats/c1/artifacts', () => HttpResponse.json({ artifacts: [], total: 0 })),
      http.get('/api/chats/c1', () => HttpResponse.json({ id: 'c1', messages: [], actions: [makeAction()], actions_poll: running })),
    );
    function Listed() {
      const busy = useChatStore(s => s.actionsPoll || s.decidingAction !== null);
      return card(useChatStore(s => s.actions)[0], { disabled: busy });
    }
    render(<Listed />);
    fireEvent.click(approve());
    await waitFor(() => expect(useChatStore.getState()).toMatchObject({ actionsPoll: true, decidingAction: null }));
    running = false;
    await waitFor(() => expect(approve()).toBeEnabled(), { timeout: 3000 });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('reads the chat again when the other action ended just now', async () => {
    let loads = 0;
    server.use(
      http.post('/api/chats/c1/actions/act_1/approve', () =>
        HttpResponse.json({ detail: { error: { code: 'action_running', message: 'Another action of this chat is still running.' } } }, { status: 409 })),
      http.get('/api/chats/c1/actions', () => HttpResponse.json({ actions: [makeAction()], poll: false })),
      http.get('/api/chats/c1/artifacts', () => HttpResponse.json({ artifacts: [], total: 0 })),
      http.get('/api/chats/c1', () => { loads++; return HttpResponse.json({ id: 'c1', messages: [], actions: [makeAction()], actions_poll: false }); }),
    );
    render(<Live />);
    fireEvent.click(approve());
    expect(await screen.findByRole('alert')).toHaveTextContent('It has finished, so you can try again.');
    expect(loads).toBe(1);
  });
});

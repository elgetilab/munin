import { act } from '@testing-library/react';
import { http } from 'msw';
import { server } from '../test/msw-server';
import { useChatStore, _resetChatStoreForTests } from './chatStore';
import type { SSEEvent } from '../lib/types';

// Call mode: sendMessage(..., { onEvent }) sends voice: true, hands every
// stream event to the call as well, and the turn is otherwise a normal one.

function sseResponse(events: Array<{ event: string; data: unknown }>): Response {
  const body = events.map(e => `event: ${e.event}\ndata: ${JSON.stringify(e.data)}\n\n`).join('');
  return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } });
}

describe('chatStore voice turns', () => {
  let sent: Record<string, unknown> | null = null;

  beforeEach(() => {
    _resetChatStoreForTests();
    sent = null;
    server.use(
      http.post('/api/chat/completions', async ({ request }) => {
        sent = await request.json() as Record<string, unknown>;
        return sseResponse([
          { event: 'token', data: { content: 'Spoken answer.' } },
          { event: 'done', data: { finish_reason: 'stop', message_ids: { user: 'u', assistant: 'a' } } },
        ]);
      }),
    );
  });

  it('sends voice: true and passes the stream events on', async () => {
    const events: SSEEvent[] = [];
    await act(async () => {
      await useChatStore.getState().sendMessage('Was ist EPR?', 'munin', false, undefined, undefined, undefined, undefined, undefined, { onEvent: e => events.push(e) });
    });
    expect(sent?.voice).toBe(true);
    expect(events.map(e => e.type)).toEqual(['token', 'done']);
    // The transcript is an ordinary user message.
    expect(useChatStore.getState().messages.map(m => [m.role, m.content])).toEqual([['user', 'Was ist EPR?'], ['assistant', 'Spoken answer.']]);
  });

  it('leaves voice out of a typed turn', async () => {
    await act(async () => { await useChatStore.getState().sendMessage('typed', 'munin'); });
    expect(sent).not.toHaveProperty('voice');
  });
});

import { renderHook } from '@testing-library/react';
import { useChatLifecycle } from './useChatLifecycle';
import { useChatStore, _resetChatStoreForTests } from '../stores/chatStore';

describe('the answer that was still running', () => {
  const load = vi.fn(async () => {});
  const original = useChatStore.getState().loadConversation;
  beforeEach(() => {
    _resetChatStoreForTests();
    load.mockClear();
    useChatStore.setState({ loadConversation: load });
    window.history.replaceState(null, '', '/');
    localStorage.setItem('munin.active_stream', JSON.stringify({ stream_id: 's', conversation_id: 'c9' }));
  });
  afterEach(() => {
    useChatStore.setState({ loadConversation: original });
    localStorage.clear();
    window.history.replaceState(null, '', '/');
  });
  const run = () => renderHook(({ ready }) => useChatLifecycle(ready), { initialProps: { ready: false } });

  it('opens once it is known who is asking', () => {
    const { rerender } = run();
    expect(load).not.toHaveBeenCalled();
    rerender({ ready: true });
    expect(load).toHaveBeenCalledWith('c9');
  });

  it('does not open when its note went with the person before', () => {
    const { rerender } = run();
    localStorage.removeItem('munin.active_stream');
    rerender({ ready: true });
    expect(load).not.toHaveBeenCalled();
  });

  it('does not open over a question asked meanwhile, or on another page', () => {
    const first = run();
    useChatStore.setState({ messages: [{ id: 'm', role: 'user', content: 'hi' }] as never });
    first.rerender({ ready: true });
    useChatStore.setState({ messages: [] });
    window.history.replaceState(null, '', '/c/other');
    run().rerender({ ready: true });
    expect(load).not.toHaveBeenCalled();
  });
});

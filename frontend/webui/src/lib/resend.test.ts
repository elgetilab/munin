import { canResend, isResultMessage } from './resend';
import type { Message } from './types';

const user = (extra: Partial<Message> = {}): Message => ({ id: 'u1', role: 'user', content: 'hello', created_at: '', ...extra });

describe('result messages', () => {
  const result = user({ tool_calls: [{ name: 'update_stock', arguments: {} }] });

  it('are told from what the user wrote', () => {
    expect(isResultMessage(result)).toBe(true);
    expect(isResultMessage(user())).toBe(false);
    expect(isResultMessage(user({ tool_calls: [] }))).toBe(false);
    expect(isResultMessage({ ...result, role: 'assistant' })).toBe(false);
  });

  it('cannot be sent again', () => {
    expect(canResend(user())).toBe(true);
    expect(canResend(result)).toBe(false);
  });
});

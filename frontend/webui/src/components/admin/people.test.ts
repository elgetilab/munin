import type { HostUser } from '../../lib/api';
import { describePerson, type People } from './people';

const user = (key: string, name: string, email: string | null) => ({ key, name, email }) as HostUser;
const people: People = {
  users: [user('h-1', 'Ada', 'ada@x.org'), user('h-2', 'Nikos', 'same@x.org'), user('h-3', 'Cleo', 'same@x.org')],
  error: null,
  reload: () => {},
};

it.each([
  ['the key names the person, not an address that two have', 'h-3', 'same@x.org', 'Cleo', 'same@x.org'],
  ['also the other one', 'h-2', 'same@x.org', 'Nikos', 'same@x.org'],
  ['without a known key the address does', null, 'ada@x.org', 'Ada', 'ada@x.org'],
  ['the key may stand where an address would', undefined, 'h-1', 'Ada', 'ada@x.org'],
  ['an address that two have names neither', null, 'same@x.org', 'same@x.org', ''],
  ['nobody in the directory', 'h-9', 'h-9', 'h-9', ''],
])('%s', (_what, key, address, name, detail) => {
  expect(describePerson(people, key, address)).toEqual({ name, detail });
});

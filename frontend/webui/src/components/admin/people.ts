import { createContext, useContext } from 'react';
import type { HostUser } from '../../lib/api';

/**
 * Names for the user keys in the admin tabs. A host application's users have keys such
 * as "h-3f9a", and some have no e-mail address, so their rows need the directory.
 */
export interface People {
  /** Everybody the host application has registered; null until they are loaded. */
  users: HostUser[] | null;
  error: string | null;
  reload: () => void;
}

/** null in Munin itself, whose rows already have an address for everybody. */
export const PeopleContext = createContext<People | null>(null);
export const usePeople = () => useContext(PeopleContext);

/** What to show for somebody: two lines, the second may be empty. */
export function describePerson(people: People, key: string | null | undefined, address?: string | null): { name: string; detail: string } {
  const users = people.users ?? [];
  // Two people may have the same address, so it counts only where no key does.
  const withAddress = address ? users.filter(u => u.email === address) : [];
  const user = users.find(u => u.key === key) ?? users.find(u => u.key === address) ?? (withAddress.length === 1 ? withAddress[0] : undefined);
  const mail = user?.email ?? (address?.includes('@') ? address : '');
  // Somebody who is not in the directory has only the key to be told apart by.
  return user ? { name: user.name, detail: mail } : { name: mail || key || address || '', detail: '' };
}

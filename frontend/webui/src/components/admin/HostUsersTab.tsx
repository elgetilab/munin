import { useState } from 'react';
import type { HostUser, UserBlock, UserBlockResult } from '../../lib/api';
import { useUserStore } from '../../stores/userStore';
import { Dialog } from '../ui/Dialog';
import { ErrorNotice } from '../ui/ErrorNotice';
import { ROW_HOVER } from '../ui/themeClasses';
import { BlockAccessSection } from './BlockAccessSection';
import { BlockedMark } from './BlockedMark';
import { SECONDARY_BUTTON } from './formControls';
import { describePerson, type People } from './people';
import { useUserBlocks } from './useUserBlocks';
import { PRODUCT } from '../../lib/product';

const PAGE = 100;

/**
 * The Users tab in a host application: who the host has registered. Names, groups and
 * admin rights are changed there, so the one thing to do here is to block somebody.
 */
export function HostUsersTab({ people }: { people: People }) {
  const [query, setQuery] = useState('');
  const [shown, setShown] = useState(PAGE);
  const [open, setOpen] = useState<HostUser | null>(null);
  const [blocksRead, setBlocksRead] = useState(0);
  const { blocks, blocksError, reloadBlocks, blockChanged } = useUserBlocks(blocksRead);
  const { users, error, reload } = people;

  if (!users) {
    return error
      ? <ErrorNotice message={error} onRetry={reload} className="my-8" />
      : <div className="text-text-secondary text-sm py-12 text-center">Loading users...</div>;
  }

  // Before the list of blocks is there, the directory says at least that there is one.
  const blockOf = (u: HostUser): UserBlock | undefined => {
    const block = blocks ? blocks[u.key] : u.blocked ? { blocked: true, reason: null, by: null, at: null } : undefined;
    if (!block?.by) return block;
    return { ...block, by: block.by === 'host' ? `the application ${PRODUCT} is part of` : describePerson(people, block.by, block.by).name };
  };
  const q = query.trim().toLowerCase();
  const found = q ? users.filter(u => [u.name, u.email ?? '', ...u.groups].some(t => t.toLowerCase().includes(q))) : users;

  return (
    <div className="space-y-4">
      {error && <ErrorNotice message={`Could not refresh, showing the last loaded list: ${error}`} onRetry={reload} />}
      {blocksError && !open && (
        <ErrorNotice message={`Could not load who is blocked, so the list may not show it: ${blocksError}`} onRetry={() => setBlocksRead(n => n + 1)} />
      )}
      <p className="text-xs text-text-secondary">
        People, groups and admin rights come from the application that {PRODUCT} is part of, and are changed there.
      </p>
      <div className="flex items-center gap-2">
        <input
          type="search"
          placeholder="Search users..."
          aria-label="Search users by name, email, or group"
          value={query}
          onChange={e => { setQuery(e.target.value); setShown(PAGE); }}
          className="flex-1 min-w-0 bg-bg-secondary border border-border rounded-lg px-3 py-1.5 text-sm text-text-primary placeholder:text-text-secondary focus:outline-none focus:border-text-secondary"
        />
        <span className="text-xs text-text-secondary whitespace-nowrap">{found.length} / {users.length}</span>
      </div>

      {/* Scrolls sideways on a phone; the button stays at the right edge. */}
      <div className="bg-bg-secondary border border-border rounded-lg overflow-x-auto">
        <table className="w-full text-sm" aria-label="Users">
          <thead>
            <tr className="border-b border-border text-left text-text-secondary text-xs">
              <th className="px-3 py-2 font-medium">Name</th>
              <th className="px-3 py-2 font-medium">Email</th>
              <th className="px-3 py-2 font-medium">Groups</th>
              <th className="px-3 py-2 font-medium">Admin</th>
              <th className="px-3 py-2 w-px sticky right-0 bg-bg-secondary"><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {found.slice(0, shown).map(u => (
              <tr key={u.key} className={ROW_HOVER}>
                <td className="px-3 py-2 text-text-primary">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="wrap-anywhere">{u.name}</span>
                    <BlockedMark block={blockOf(u)} />
                  </div>
                </td>
                <td className="px-3 py-2 text-text-secondary font-mono text-xs">{u.email ?? '-'}</td>
                <td className="px-3 py-2 text-text-secondary text-xs">{u.groups.join(', ') || '-'}</td>
                <td className="px-3 py-2 text-text-secondary text-xs">{u.admin ? 'Yes' : 'No'}</td>
                <td className="px-3 py-2 whitespace-nowrap sticky right-0 bg-bg-secondary">
                  <button type="button" onClick={() => setOpen(u)} aria-label={`Access of ${u.name}`} className="text-xs text-accent hover:underline cursor-pointer">
                    Access
                  </button>
                </td>
              </tr>
            ))}
            {found.length === 0 && (
              <tr><td colSpan={5} className="px-3 py-6 text-center text-text-secondary text-sm">
                {users.length === 0 ? 'Nobody has been registered yet.' : 'No users match the search.'}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
      {found.length > shown && (
        <div className="flex justify-center">
          <button type="button" onClick={() => setShown(n => n + PAGE)} className={SECONDARY_BUTTON}>Show more ({found.length - shown} left)</button>
        </div>
      )}

      {open && (
        <UserDialog
          user={open}
          block={blockOf(open)}
          loaded={blocks !== null}
          loadError={blocksError}
          onRetry={reloadBlocks}
          onChanged={r => { blockChanged(r); reload(); }}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}

function UserDialog({ user, onClose, ...access }: {
  user: HostUser;
  block?: UserBlock;
  loaded: boolean;
  loadError: string | null;
  onRetry: () => void;
  onChanged: (r: UserBlockResult) => void;
  onClose: () => void;
}) {
  const me = useUserStore(s => s.userProfile?.user);
  return (
    <Dialog title={user.name} onClose={onClose} footer={<button type="button" onClick={onClose} className={SECONDARY_BUTTON}>Close</button>}>
      <div className="space-y-3">
        {(user.email || user.groups.length > 0) && (
          <p className="text-sm text-text-secondary wrap-anywhere">
            {[user.email, user.groups.join(', ')].filter(Boolean).join(' · ')}
          </p>
        )}
        {user.key === me
          ? <p className="text-sm text-text-secondary">This is you. Nobody can block themselves.</p>
          : <BlockAccessSection userKey={user.key} name={user.name} {...access} />}
      </div>
    </Dialog>
  );
}

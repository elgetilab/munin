import { useState, useEffect, useCallback, useId } from 'react';
import {
  fetchAdminUsers,
  fetchAdminGroups,
  createAdminUser,
  updateAdminUser,
  deleteAdminUser,
  addAdminUserEmail,
  removeAdminUserEmail,
  setAdminUserPrimaryEmail,
  fetchApiAccessSummary,
  fetchUserBlocks,
  userKeyOf,
} from '../../lib/api';
import type { AdminUser, AdminGroup, AdminRole, ApiAccessSummary, UserBlock, UserBlockResult } from '../../lib/api';
import { useUserStore } from '../../stores/userStore';
import { ApiAccessSection } from './ApiAccessSection';
import { BlockAccessSection } from './BlockAccessSection';
import { blockedLine } from './blockText';
import { formatTokens } from './tokenAmounts';
import { Dialog } from '../ui/Dialog';
import { ErrorNotice } from '../ui/ErrorNotice';
import { ROW_HOVER } from '../ui/themeClasses';
import { Field, Input, ModalActions, PRIMARY_BUTTON, SECONDARY_BUTTON, Select } from './formControls';


const ROLES: AdminRole[] = ['user', 'group_leader', 'admin'];

function roleLabel(role: AdminRole): string {
  return role === 'group_leader' ? 'Group leader' : role[0].toUpperCase() + role.slice(1);
}

// The confirmation for removing an address, saying what the auth service does
// beyond the removal: it deletes that address's sessions and, for the primary,
// promotes the alphabetically first remaining address.
function removeEmailPrompt(user: Pick<AdminUser, 'name' | 'emails' | 'primary_email'>, email: string): string {
  const parts = [`Remove ${email} from ${user.name}?`, 'This signs out sessions using this address.'];
  if (email === user.primary_email) {
    const next = user.emails.filter(e => e !== email).sort()[0];
    parts.push(`${next} becomes the new primary email.`);
  }
  return parts.join('\n\n');
}

// A user's groups, primary first. Falls back to the primary group alone for
// an auth service that does not list memberships yet.
function groupsOf(u: AdminUser): string[] {
  return u.groups ?? (u.group ? [u.group] : []);
}

// The group filter's value: every user, users in no group, or one group's slug.
const ALL_GROUPS = '';
const NO_GROUP = '__none__';

type SortKey = 'first_name' | 'last_name' | 'primary_email' | 'role' | 'group' | 'emails' | 'api';

// Rank roles by privilege so the Role column sorts user -> group_leader ->
// admin rather than alphabetically.
const ROLE_RANK: Record<AdminRole, number> = { user: 0, group_leader: 1, admin: 2 };

// Comparable value for a user under a given column. Numbers sort numerically
// (role rank, email count); everything else case-insensitively as strings.
function sortValue(u: AdminUser, key: SortKey, api: Record<string, ApiAccessSummary>): string | number {
  switch (key) {
    // API tokens this month; a paused user sorts below everyone with none.
    case 'api': {
      const a = api[userKeyOf(u.id)];
      return a ? (a.disabled ? -1 : a.used) : 0;
    }
    case 'first_name': return u.first_name.toLowerCase();
    case 'last_name': return u.last_name.toLowerCase();
    case 'primary_email': return u.primary_email.toLowerCase();
    case 'role': return ROLE_RANK[u.role];
    // By primary group slug; users in no group sort last going up.
    case 'group': return u.group ? u.group.toLowerCase() : '\uffff';
    case 'emails': return u.emails.length;
  }
}

function SortHeader({ label, col, active, dir, onSort, align }: {
  label: string;
  col: SortKey;
  active: boolean;
  dir: 'asc' | 'desc';
  onSort: (key: SortKey) => void;
  align?: 'right';
}) {
  return (
    <th className={`px-3 py-2 font-medium ${align === 'right' ? 'text-right' : ''}`}>
      <button
        type="button"
        onClick={() => onSort(col)}
        className={`inline-flex items-center gap-1 whitespace-nowrap hover:text-text-primary cursor-pointer ${align === 'right' ? 'flex-row-reverse' : ''}`}
      >
        <span>{label}</span>
        <span className={active ? 'text-accent' : 'text-text-secondary/40'} aria-hidden>
          {active ? (dir === 'asc' ? '▲' : '▼') : '↕'}
        </span>
      </button>
    </th>
  );
}


// `initialGroup` opens the tab filtered to one group (the Groups tab links
// here from a group's member count).
export function UsersTab({ initialGroup = ALL_GROUPS }: { initialGroup?: string } = {}) {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [groups, setGroups] = useState<AdminGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<AdminUser | null>(null);
  const [adding, setAdding] = useState(false);
  const [filter, setFilter] = useState('');
  const [groupFilter, setGroupFilter] = useState(initialGroup);
  const [sortKey, setSortKey] = useState<SortKey>('first_name');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');
  // API tokens this month per user key, for the "API" column. Optional: if
  // the gateway cannot answer, the column just shows dashes.
  const [apiUse, setApiUse] = useState<Record<string, ApiAccessSummary> | null>(null);

  // Click a header to sort by it; click the active header again to flip
  // direction. Switching columns always starts ascending.
  const toggleSort = (key: SortKey) => {
    if (key === sortKey) {
      setSortDir(d => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir('asc');
    }
  };

  // Effect-owned read, same shape as GroupsTab: nothing is set synchronously
  // when the effect fires, a response that arrives after unmount or after a
  // newer read started is discarded, and `load` is now "ask for another
  // read" rather than "do a read". Both requests still go out together,
  // because the table needs the group list to render a user's group.
  const [reloadKey, setReloadKey] = useState(0);
  const load = useCallback(() => setReloadKey(k => k + 1), []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [u, g] = await Promise.all([fetchAdminUsers(), fetchAdminGroups()]);
        if (cancelled) return;
        setUsers(u);
        setGroups(g);
        setHasLoaded(true);
        setError(null);
      } catch (e) {
        if (cancelled) return;
        setError(e instanceof Error ? e.message : 'Failed to load users');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [reloadKey]);

  const [apiReloadKey, setApiReloadKey] = useState(0);
  const reloadApi = useCallback(() => setApiReloadKey(k => k + 1), []);
  useEffect(() => {
    let cancelled = false;
    fetchApiAccessSummary()
      .then(r => { if (!cancelled) setApiUse(r.users); })
      .catch(() => { /* the column shows dashes */ });
    return () => { cancelled = true; };
  }, [reloadKey, apiReloadKey]);

  // Who is blocked, by user key; null until it is known.
  const [blocks, setBlocks] = useState<Record<string, UserBlock> | null>(null);
  const [blocksError, setBlocksError] = useState<string | null>(null);
  const [blocksReloadKey, setBlocksReloadKey] = useState(0);
  const reloadBlocks = useCallback(() => setBlocksReloadKey(k => k + 1), []);
  useEffect(() => {
    let cancelled = false;
    fetchUserBlocks()
      .then(b => { if (!cancelled) { setBlocks(b); setBlocksError(null); } })
      .catch(e => { if (!cancelled) setBlocksError(e instanceof Error ? e.message : 'Failed to load'); });
    return () => { cancelled = true; };
  }, [reloadKey, blocksReloadKey]);
  // The answer to a change counts at once. The new read also drops an older one
  // still on its way, which would bring the old state back.
  const blockChanged = (r: UserBlockResult) => {
    setBlocks(prev => {
      const next = { ...prev };
      if (r.blocked) next[r.user_key] = r;
      else delete next[r.user_key];
      return next;
    });
    reloadBlocks();
  };

  const groupNames = new Map(groups.map(g => [g.slug, g.display_name]));
  const groupName = (slug: string) => groupNames.get(slug) ?? slug;

  const filtered = users.filter(u => {
    const ug = groupsOf(u);
    // "No group" = in no group at all, not merely without a primary one.
    if (groupFilter === NO_GROUP && ug.length > 0) return false;
    if (groupFilter !== ALL_GROUPS && groupFilter !== NO_GROUP && !ug.includes(groupFilter)) return false;
    if (!filter) return true;
    const f = filter.toLowerCase();
    return (
      u.first_name.toLowerCase().includes(f) ||
      u.last_name.toLowerCase().includes(f) ||
      u.name.toLowerCase().includes(f) ||
      u.emails.some(e => e.toLowerCase().includes(f)) ||
      ug.some(g => g.toLowerCase().includes(f) || groupName(g).toLowerCase().includes(f))
    );
  });

  const displayed = [...filtered].sort((a, b) => {
    const av = sortValue(a, sortKey, apiUse ?? {});
    const bv = sortValue(b, sortKey, apiUse ?? {});
    const cmp =
      typeof av === 'number' && typeof bv === 'number'
        ? av - bv
        : String(av).localeCompare(String(bv));
    return sortDir === 'asc' ? cmp : -cmp;
  });

  if (loading) return <div className="text-text-secondary text-sm py-12 text-center">Loading users...</div>;
  // Only a first load with nothing to show replaces the page. A failed refresh
  // keeps the table, and any dialog open over it, with a notice above.
  if (error && !hasLoaded) return <ErrorNotice message={error} onRetry={load} className="my-8" />;

  return (
    <div className="space-y-4">
      {error && <ErrorNotice message={`Could not refresh, showing the last loaded list: ${error}`} onRetry={load} />}
      {blocksError && !editing && (
        <ErrorNotice message={`Could not load who is blocked, so the list may not show it: ${blocksError}`} onRetry={reloadBlocks} />
      )}
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="text"
          placeholder="Filter users..."
          aria-label="Filter users by first or last name, email, or group"
          value={filter}
          onChange={e => setFilter(e.target.value)}
          className="w-full sm:w-auto sm:flex-1 min-w-0 bg-bg-secondary border border-border rounded-lg px-3 py-1.5 text-sm text-text-primary placeholder:text-text-secondary focus:outline-none focus:border-text-secondary"
        />
        <select
          value={groupFilter}
          onChange={e => setGroupFilter(e.target.value)}
          aria-label="Show users in group"
          className="bg-bg-secondary border border-border rounded-lg px-2 py-1.5 text-sm text-text-primary cursor-pointer focus:outline-none focus:border-text-secondary"
        >
          <option value={ALL_GROUPS}>All groups</option>
          <option value={NO_GROUP}>No group</option>
          {groups.map(g => (
            <option key={g.slug} value={g.slug}>{g.display_name}</option>
          ))}
        </select>
        <span className="ml-auto sm:ml-0 text-xs text-text-secondary whitespace-nowrap">{filtered.length} / {users.length}</span>
        <button
          onClick={() => setAdding(true)}
          className="bg-accent hover:bg-accent/90 text-bg-primary text-sm font-medium px-3 py-1.5 rounded-lg cursor-pointer transition-colors whitespace-nowrap"
        >
          + Add user
        </button>
      </div>

      {/* Scrolls sideways on a phone; the Edit column stays pinned to the right
          edge so every user can be edited without panning. */}
      <div className="bg-bg-secondary border border-border rounded-lg overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-text-secondary text-xs">
              <SortHeader label="First name" col="first_name" active={sortKey === 'first_name'} dir={sortDir} onSort={toggleSort} />
              <SortHeader label="Last name" col="last_name" active={sortKey === 'last_name'} dir={sortDir} onSort={toggleSort} />
              <SortHeader label="Primary email" col="primary_email" active={sortKey === 'primary_email'} dir={sortDir} onSort={toggleSort} />
              <SortHeader label="Role" col="role" active={sortKey === 'role'} dir={sortDir} onSort={toggleSort} />
              <SortHeader label="Groups" col="group" active={sortKey === 'group'} dir={sortDir} onSort={toggleSort} />
              <SortHeader label="Emails" col="emails" active={sortKey === 'emails'} dir={sortDir} onSort={toggleSort} align="right" />
              <SortHeader label="API this month" col="api" active={sortKey === 'api'} dir={sortDir} onSort={toggleSort} align="right" />
              <th className="px-3 py-2 font-medium w-px sticky right-0 bg-bg-secondary"></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {displayed.map(u => (
              <tr key={u.id} className={ROW_HOVER}>
                <td className="px-3 py-2 text-text-primary">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span>{u.first_name}</span>
                    <BlockedMark block={blocks?.[userKeyOf(u.id)]} />
                  </div>
                </td>
                <td className="px-3 py-2 text-text-primary">
                  {u.last_name || <span className="text-text-secondary/50">–</span>}
                </td>
                <td className="px-3 py-2 text-text-secondary font-mono text-xs">{u.primary_email}</td>
                <td className="px-3 py-2"><RoleBadge role={u.role} /></td>
                <td className="px-3 py-2">
                  <GroupChips groups={groupsOf(u)} primary={u.group} name={groupName} onPick={setGroupFilter} />
                </td>
                <td className="px-3 py-2 text-right text-text-secondary text-xs">{u.emails.length}</td>
                <td className="px-3 py-2 text-right text-xs whitespace-nowrap"><ApiCell loaded={apiUse !== null} use={apiUse?.[userKeyOf(u.id)]} /></td>
                <td className="px-3 py-2 whitespace-nowrap sticky right-0 bg-bg-secondary">
                  <button
                    onClick={() => setEditing(u)}
                    className="text-xs text-accent hover:underline cursor-pointer mr-2"
                  >Edit</button>
                </td>
              </tr>
            ))}
            {displayed.length === 0 && (
              <tr><td colSpan={8} className="px-3 py-6 text-center text-text-secondary text-sm">
                {users.length === 0
                  ? 'No users yet.'
                  : groupFilter === NO_GROUP && !filter
                    ? 'No users without a group: everyone belongs to one.'
                    : groupFilter !== ALL_GROUPS && groupFilter !== NO_GROUP && !filter
                      ? `No users in ${groupName(groupFilter)}.`
                      : 'No users match the filter.'}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>

      {editing && (
        <UserEditModal
          user={editing}
          groups={groups}
          onClose={() => setEditing(null)}
          onReload={load}
          onApiChanged={reloadApi}
          block={blocks?.[userKeyOf(editing.id)]}
          blocksLoaded={blocks !== null}
          blocksError={blocksError}
          onReloadBlocks={reloadBlocks}
          onBlockChanged={blockChanged}
          onSaved={() => { setEditing(null); load(); }}
        />
      )}
      {adding && (
        <UserCreateModal
          groups={groups}
          onClose={() => setAdding(false)}
          onSaved={() => { setAdding(false); load(); }}
        />
      )}
    </div>
  );
}


// A user's groups as chips, primary first and marked. Clicking a chip shows
// only that group's members.
function GroupChips({ groups, primary, name, onPick }: {
  groups: string[];
  primary: string | null;
  name: (slug: string) => string;
  onPick: (slug: string) => void;
}) {
  if (groups.length === 0) return <span className="text-text-secondary/50">–</span>;
  return (
    <div className="flex flex-wrap gap-1">
      {groups.map(g => {
        const isPrimary = g === primary;
        return (
          <button
            key={g}
            type="button"
            onClick={() => onPick(g)}
            title={isPrimary ? `${g}, primary group. Show only its members` : `${g}. Show only its members`}
            aria-label={`${name(g)}${isPrimary ? ' (primary group)' : ''}: show only its members`}
            className={`whitespace-nowrap text-[11px] px-1.5 py-0.5 rounded cursor-pointer transition-colors border ${
              isPrimary
                ? 'bg-accent/15 text-accent border-accent/40 hover:bg-accent/25 [[data-theme=light]_&]:text-accent-hover'
                : 'bg-bg-tertiary text-text-secondary border-border hover:text-text-primary'
            }`}
          >
            {name(g)}
          </button>
        );
      })}
    </div>
  );
}


// "1.2M / 2M" weighted tokens (output + input at input_weight), "300K" (no
// limit), "Paused", or "0" for no API use this month. A dash when the gateway
// did not answer. The raw split is in the tooltip.
function ApiCell({ loaded, use }: { loaded: boolean; use?: ApiAccessSummary }) {
  if (!loaded) return <span className="text-text-secondary/50">–</span>;
  if (!use) return <span className="text-text-secondary">0</span>;
  if (use.disabled) {
    return (
      <span className="inline-block text-[10px] font-medium uppercase tracking-wide px-1.5 py-0.5 rounded border border-error/50 text-error">
        Paused
      </span>
    );
  }
  const near = use.limit !== null && use.used >= use.limit * 0.9;
  const split = use.tokens_input !== undefined
    ? `Weighted tokens. Input ${formatTokens(use.tokens_input)} + output ${formatTokens(use.tokens_output ?? 0)}`
    : undefined;
  return (
    <span className={near ? 'text-error' : 'text-text-secondary'} title={split}>
      {formatTokens(use.used)}{use.limit !== null ? ` / ${formatTokens(use.limit)}` : ''}
    </span>
  );
}


// Beside the first name, the column a phone shows without panning.
function BlockedMark({ block }: { block?: UserBlock }) {
  if (!block?.blocked) return null;
  return (
    <span
      title={[blockedLine(block), block.reason].filter(Boolean).join('. ')}
      className="inline-block text-[10px] font-medium uppercase tracking-wide px-1.5 py-0.5 rounded border border-error/50 text-error"
    >
      Blocked
    </span>
  );
}


function RoleBadge({ role }: { role: AdminRole }) {
  const colors: Record<AdminRole, string> = {
    user: 'bg-text-secondary/15 text-text-secondary',
    group_leader: 'bg-success/15 text-success',
    admin: 'bg-accent/20 text-accent [[data-theme=light]_&]:text-accent-hover',
  };
  return (
    <span className={`inline-block whitespace-nowrap text-[10px] font-medium uppercase tracking-wide px-1.5 py-0.5 rounded ${colors[role]}`}>
      {roleLabel(role)}
    </span>
  );
}


function UserCreateModal({ groups, onClose, onSaved }: {
  groups: AdminGroup[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<AdminRole>('user');
  const [group, setGroup] = useState<string>('');
  const [username, setUsername] = useState('');
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const formId = useId();

  async function submit() {
    setSaving(true);
    setErr(null);
    try {
      await createAdminUser({
        first_name: firstName.trim(),
        last_name: lastName.trim() || undefined,
        email: email.trim(),
        role,
        group: group || null,
        username: username.trim() || null,
      });
      onSaved();
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to create');
      setSaving(false);
    }
  }

  const emailValid = email.trim().includes('@');
  const canSubmit = !!firstName.trim() && emailValid;
  const hasInput =
    !!firstName || !!lastName || !!email || !!username || role !== 'user' || !!group;
  const missing = [
    !firstName.trim() && 'a first name',
    !emailValid && 'an email address',
  ].filter(Boolean).join(' and ');

  return (
    <Dialog
      title="Add user"
      onClose={onClose}
      closeOnBackdrop={!hasInput}
      footer={
        <ModalActions
          formId={formId}
          onCancel={onClose}
          submitLabel="Create"
          submitting={saving}
          disabled={!canSubmit}
        />
      }
    >
      <form
        id={formId}
        className="space-y-3"
        onSubmit={e => {
          e.preventDefault();
          if (canSubmit && !saving) submit();
        }}
      >
        <Field label="First name">
          <Input value={firstName} onChange={setFirstName} placeholder="Jane" />
        </Field>
        <Field label="Last name">
          <Input value={lastName} onChange={setLastName} placeholder="Doe (optional)" />
        </Field>
        <Field label="Primary email">
          <Input value={email} onChange={setEmail} placeholder="jane.doe@example.org" />
        </Field>
        <Field label="Role">
          <Select value={role} onChange={v => setRole(v as AdminRole)} options={ROLES.map(r => ({ value: r, label: roleLabel(r) }))} />
          <RoleHint />
        </Field>
        <Field label="Primary group">
          <Select value={group} onChange={setGroup} options={[
            { value: '', label: '(none)' },
            ...groups.map(g => ({ value: g.slug, label: `${g.display_name} (${g.slug})` })),
          ]} />
          <GroupHint />
        </Field>
        <Field label="Username (optional)">
          <Input value={username} onChange={setUsername} placeholder="for #@handle citations" />
        </Field>
        {err && <div className="text-xs text-error">{err}</div>}
        {missing && <p className="text-[11px] text-text-secondary">To create this user, enter {missing}.</p>}
      </form>
    </Dialog>
  );
}


function UserEditModal({
  user, groups, onClose, onReload, onApiChanged, onSaved,
  block, blocksLoaded, blocksError, onReloadBlocks, onBlockChanged,
}: {
  user: AdminUser;
  groups: AdminGroup[];
  onClose: () => void;
  // API access changes apply at once; the table's API column re-reads.
  onApiChanged?: () => void;
  // Email changes apply immediately and leave the dialog open, so the table
  // behind it has to be re-read each time.
  onReload: () => void;
  onSaved: () => void;
  block?: UserBlock;
  blocksLoaded: boolean;
  blocksError: string | null;
  onReloadBlocks: () => void;
  onBlockChanged: (result: UserBlockResult) => void;
}) {
  const me = useUserStore(s => s.userProfile);
  const [current, setCurrent] = useState<AdminUser>(user);
  const [firstName, setFirstName] = useState(user.first_name);
  const [lastName, setLastName] = useState(user.last_name);
  const [role, setRole] = useState<AdminRole>(user.role);
  const [group, setGroup] = useState<string>(user.group ?? '');
  const [username, setUsername] = useState(user.username ?? '');
  const [newEmail, setNewEmail] = useState('');
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const formId = useId();

  // Nobody can block their own account. An auth service that does not send the
  // key yet still sends the address.
  const isMe = !!me && (me.user ? me.user === userKeyOf(user.id) : user.emails.includes(me.email));

  const dirty =
    firstName.trim() !== current.first_name ||
    lastName.trim() !== current.last_name ||
    role !== current.role ||
    (group || null) !== current.group ||
    (username.trim() || null) !== current.username;

  async function saveProps() {
    setSaving(true);
    setErr(null);
    try {
      const updated = await updateAdminUser(current.id, {
        first_name: firstName.trim(),
        last_name: lastName.trim(),
        role,
        group: group || null,
        username: username.trim() || null,
      });
      setCurrent(updated);
      onSaved();
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to save');
    }
    setSaving(false);
  }

  async function withBusy<T>(key: string, fn: () => Promise<T>) {
    setBusy(key);
    setErr(null);
    try { return await fn(); }
    catch (e) { setErr(e instanceof Error ? e.message : 'Failed'); }
    finally { setBusy(null); }
  }

  async function addEmail() {
    const em = newEmail.trim();
    if (!em || !em.includes('@') || busy) return;
    const updated = await withBusy('add-' + em, () => addAdminUserEmail(current.id, em));
    if (updated) { setCurrent(updated); setNewEmail(''); onReload(); }
  }

  async function removeEmail(em: string) {
    if (current.emails.length === 1) return;
    if (!confirm(removeEmailPrompt(current, em))) return;
    const updated = await withBusy('rm-' + em, () => removeAdminUserEmail(current.id, em));
    if (updated) { setCurrent(updated); onReload(); }
  }

  async function setPrimary(em: string) {
    const updated = await withBusy('prim-' + em, () => setAdminUserPrimaryEmail(current.id, em));
    if (updated) { setCurrent(updated); onReload(); }
  }

  async function deleteUser() {
    if (!confirm(`Delete user ${current.name} (${current.primary_email})? This will sign them out and cascade to all their emails.`)) return;
    await withBusy('delete', async () => {
      await deleteAdminUser(current.id);
      onSaved();
    });
  }

  return (
    <Dialog
      title={`Edit ${user.name}`}
      onClose={onClose}
      closeOnBackdrop={!dirty && !newEmail.trim()}
      footer={
        <>
          <button
            type="button"
            onClick={deleteUser}
            disabled={!!busy || saving}
            className="mr-auto text-xs text-error hover:underline cursor-pointer disabled:opacity-50"
          >Delete user</button>
          <button
            type="button"
            onClick={onClose}
            className={SECONDARY_BUTTON}
          >Close</button>
          <button
            type="submit"
            form={formId}
            disabled={!dirty || saving}
            className={PRIMARY_BUTTON}
          >{saving ? 'Saving...' : 'Save'}</button>
        </>
      }
    >
      <div className="space-y-3">
        <form
          id={formId}
          className="space-y-3"
          onSubmit={e => {
            e.preventDefault();
            if (dirty && !saving) saveProps();
          }}
        >
          <Field label="First name">
            <Input value={firstName} onChange={setFirstName} />
          </Field>
          <Field label="Last name">
            <Input value={lastName} onChange={setLastName} placeholder="(optional)" />
          </Field>
          <Field label="Role">
            <Select value={role} onChange={v => setRole(v as AdminRole)} options={ROLES.map(r => ({ value: r, label: roleLabel(r) }))} />
            <RoleHint />
          </Field>
          <Field label="Primary group">
            <Select value={group} onChange={setGroup} options={[
              { value: '', label: '(none)' },
              ...groups.map(g => ({ value: g.slug, label: `${g.display_name} (${g.slug})` })),
            ]} />
            <GroupHint />
          </Field>
          <Field label="Username">
            <Input value={username} onChange={setUsername} placeholder="for #@handle citations" />
          </Field>
        </form>

        {/* Outside the form above: these apply at once, and Enter in the alias
            box adds the alias rather than saving the fields. */}
        <Field label={`Emails (${current.emails.length})`}>
          <div className="space-y-1">
            {current.emails.map(em => {
              const isPrimary = em === current.primary_email;
              return (
                <div key={em} className="flex items-center gap-2 text-sm">
                  <span className="font-mono flex-1 min-w-0 truncate text-text-primary">{em}</span>
                  {isPrimary ? (
                    <span className="text-[10px] uppercase tracking-wide text-accent px-1.5 py-0.5 bg-accent/15 rounded">Primary</span>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setPrimary(em)}
                      disabled={!!busy}
                      className="text-[11px] text-text-secondary hover:text-text-primary cursor-pointer disabled:opacity-50"
                    >Make primary</button>
                  )}
                  <button
                    type="button"
                    onClick={() => removeEmail(em)}
                    disabled={current.emails.length === 1 || !!busy}
                    className="text-[11px] text-text-secondary hover:text-error cursor-pointer disabled:opacity-30 disabled:cursor-not-allowed"
                    title={current.emails.length === 1 ? 'A user must have at least one email' : 'Remove'}
                  >Remove</button>
                </div>
              );
            })}
            {current.identity_email && (
              <div className="text-[11px] text-text-secondary pt-1">
                Chats and files are stored under{' '}
                <span className="font-mono">{current.identity_email}</span>, whichever address is used to sign in.
              </div>
            )}
            <form
              className="flex items-center gap-2 pt-2"
              onSubmit={e => {
                e.preventDefault();
                addEmail();
              }}
            >
              <Input value={newEmail} onChange={setNewEmail} placeholder="add an alias..." />
              <button
                type="submit"
                disabled={!newEmail.trim() || !newEmail.includes('@') || !!busy}
                className="text-xs px-2 py-1 bg-accent/15 text-accent hover:bg-accent/25 rounded-lg cursor-pointer disabled:opacity-50"
              >Add</button>
            </form>
          </div>
        </Field>

        {err && <div className="text-xs text-error">{err}</div>}

        {!isMe && (
          <BlockAccessSection
            userKey={userKeyOf(current.id)}
            name={current.name}
            block={block}
            loaded={blocksLoaded}
            loadError={blocksError}
            onRetry={onReloadBlocks}
            onChanged={onBlockChanged}
          />
        )}
        <ApiAccessSection userKey={userKeyOf(current.id)} onChanged={onApiChanged} />
      </div>
    </Dialog>
  );
}


// What allowed_kb_contribution in frontend/auth/main.py and its admin checks allow.
function RoleHint() {
  return (
    <p className="text-[11px] text-text-secondary mt-1">
      Group leaders with a primary group can upload to the knowledge base. Admins can too, and manage users and groups. A role applies account-wide.
    </p>
  );
}

function GroupHint() {
  return (
    <p className="text-[11px] text-text-secondary mt-1">
      Other group memberships are managed in the Groups tab.
    </p>
  );
}

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { fetchAdminActivity, fetchAdminUsage, fetchHostUsers } from '../lib/api';
import { HAS } from '../lib/installation';
import type { HostUser, AdminActivity, AdminActivityUser, AdminUsage } from '../lib/api';
import { useUiStore } from '../stores/uiStore';
import { HostUsersTab } from './admin/HostUsersTab';
import { describePerson, PeopleContext, usePeople, type People } from './admin/people';
import { UsersTab } from './admin/UsersTab';
import { GroupsTab } from './admin/GroupsTab';
import { MetricsTab } from './admin/MetricsTab';
import { AnnouncementTab } from './admin/AnnouncementTab';
import { ReviewTab } from './admin/ReviewTab';
import { JobsTab } from './admin/JobsTab';
import { ErrorNotice } from './ui/ErrorNotice';
import { PageHeader } from './ui/PageHeader';

function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

function timeAgo(iso: string): string {
  const now = Date.now();
  const then = new Date(iso).getTime();
  const seconds = Math.floor((now - then) / 1000);
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

function shortEmail(email: string): string {
  return email.split('@')[0];
}

const SOURCE_LABELS: Record<string, string> = { browser: 'Browser', api_key: 'API key' };

function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? source;
}

// The usage period arrives as "2026-11"; show it as "November 2026".
function formatPeriod(period: string): string {
  const m = /^(\d{4})-(\d{2})$/.exec(period);
  if (!m) return period;
  const date = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, 1));
  return date.toLocaleDateString('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' });
}

// The users of a host application; null in Munin itself, which asks for nobody.
function useHostPeople(): People | null {
  const [users, setUsers] = useState<HostUser[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = useCallback(() => setReloadKey(k => k + 1), []);
  useEffect(() => {
    if (HAS.ownAccounts) return;
    let cancelled = false;
    fetchHostUsers()
      .then(list => { if (!cancelled) { setUsers(list); setError(null); } })
      .catch(e => { if (!cancelled) setError(e instanceof Error ? e.message : 'Failed to load users'); });
    return () => { cancelled = true; };
  }, [reloadKey]);
  return useMemo(() => (HAS.ownAccounts ? null : { users, error, reload }), [users, error, reload]);
}

// Two lines for a person: what the address says, or the directory of a host application.
function usePersonLines() {
  const people = usePeople();
  return (key: string | undefined, email: string) => (
    people ? describePerson(people, key, email) : { name: shortEmail(email), detail: email });
}

// P2 #26 commit 2: onClose used to be a prop; App.tsx passed
// `() => setShowAdmin(false)` purely to invert its own flag. With
// uiStore the panel can close itself, so the prop is gone and
// AdminPanel becomes a zero-prop component.
export function AdminPanel() {
  const setShowAdmin = useUiStore(s => s.setShowAdmin);
  const onClose = () => setShowAdmin(false);
  // A deep link (the weekly review e-mail) picks the first tab and week.
  const [link] = useState(() => {
    const l = useUiStore.getState().adminLink;
    if (l) useUiStore.getState().setAdminLink(null);
    return l;
  });
  const people = useHostPeople();
  const [tab, setTab] = useState<AdminTab>(() => (isAdminTab(link?.tab) ? link.tab : 'activity'));
  // The group the Users tab opens filtered to, set by following a group's
  // member count on the Groups tab. Choosing the Users tab itself clears it.
  const [usersGroup, setUsersGroup] = useState('');
  const selectTab = (t: AdminTab) => {
    setUsersGroup('');
    setTab(t);
  };
  const showGroupMembers = (slug: string) => {
    setUsersGroup(slug);
    setTab('users');
  };
  const [activity, setActivity] = useState<AdminActivity | null>(null);
  const [usage, setUsage] = useState<AdminUsage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Activity/usage data is on a 30s timer; users + groups load on their
  // own tab mount because they're rarely-changing CRUD lists.
  const needsLiveData = tab === 'activity' || tab === 'usage';

  // The read lives in the effect and the timer only asks for another one.
  // That split fixes a visible defect as well as the lint rule: the old
  // loadData raised `loading` on every 30s refresh, and the summary cards
  // below render behind `!loading`, so the dashboard blanked and came back
  // twice a minute while an admin was reading it. Here `loading` is only
  // ever turned off, so a refresh swaps the numbers in place.
  const [reloadKey, setReloadKey] = useState(0);
  const reload = () => setReloadKey(k => k + 1);

  useEffect(() => {
    if (!needsLiveData) return;
    let cancelled = false;
    (async () => {
      try {
        const [act, usg] = await Promise.all([fetchAdminActivity(), fetchAdminUsage()]);
        if (cancelled) return;
        setActivity(act);
        setUsage(usg);
        setError(null);
      } catch (e) {
        if (cancelled) return;
        setError(e instanceof Error ? e.message : 'Failed to load admin data');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [needsLiveData, reloadKey]);

  // Auto-refresh every 30 seconds (only while the user is looking at
  // a tab that consumes the live data).
  useEffect(() => {
    if (!needsLiveData) return;
    const timer = setInterval(() => setReloadKey(k => k + 1), 30_000);
    return () => clearInterval(timer);
  }, [needsLiveData]);

  return (
    <div className="flex-1 overflow-y-auto">
      <PageHeader title="Admin Dashboard" onBack={onClose} width="max-w-4xl" />
      <div className="max-w-4xl mx-auto px-6 py-8">

        {/* Summary cards: only on the tabs that keep them fresh. */}
        {needsLiveData && !loading && activity && usage && (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
            <div className="bg-bg-secondary border border-border rounded-lg px-4 py-3">
              <div className="text-2xl font-bold text-success">{activity.online.length}</div>
              <div className="text-xs text-text-secondary">Online now</div>
            </div>
            <div className="bg-bg-secondary border border-border rounded-lg px-4 py-3">
              <div className="text-2xl font-bold text-text-primary">{activity.recent.length}</div>
              <div className="text-xs text-text-secondary">{RECENT_LABEL}</div>
            </div>
            <div className="bg-bg-secondary border border-border rounded-lg px-4 py-3">
              <div className="text-2xl font-bold text-accent">{usage.active_users}</div>
              <div className="text-xs text-text-secondary">Users this month</div>
            </div>
            <div className="bg-bg-secondary border border-border rounded-lg px-4 py-3">
              <div className="text-2xl font-bold text-text-primary">{formatTokens(usage.total_tokens)}</div>
              <div className="text-xs text-text-secondary">Tokens this month</div>
            </div>
          </div>
        )}

        {/* Tabs */}
        {/* The outer box scrolls on a narrow phone, so the page itself never
            shifts sideways. The border sits on the inner row, which the active
            tab's underline overlaps by a pixel. */}
        <div className="mb-4 overflow-x-auto">
          <div className="flex gap-1 min-w-max border-b border-border">
            <TabButton current={tab} value="activity" onClick={selectTab}>Activity</TabButton>
            <TabButton current={tab} value="usage" onClick={selectTab}>Usage</TabButton>
            <TabButton current={tab} value="metrics" onClick={selectTab}>Metrics</TabButton>
            <TabButton current={tab} value="review" onClick={selectTab}>Review</TabButton>
            <TabButton current={tab} value="jobs" onClick={selectTab}>Compute</TabButton>
            <TabButton current={tab} value="users" onClick={selectTab}>Users</TabButton>
            {HAS.ownAccounts && <TabButton current={tab} value="groups" onClick={selectTab}>Groups</TabButton>}
            <TabButton current={tab} value="announcement" onClick={selectTab}>Announcement</TabButton>
          </div>
        </div>

        {/* Content */}
        <PeopleContext value={people}>
        {tab === 'users' && people ? (
          <HostUsersTab people={people} />
        ) : tab === 'users' ? (
          // Keyed so a new click-through starts from that group's filter.
          <UsersTab key={usersGroup} initialGroup={usersGroup} />
        ) : tab === 'announcement' ? (
          <AnnouncementTab />
        ) : tab === 'groups' ? (
          <GroupsTab onShowMembers={showGroupMembers} />
        ) : tab === 'metrics' ? (
          <MetricsTab />
        ) : tab === 'review' ? (
          <ReviewTab initialWeek={link?.week ?? undefined} />
        ) : tab === 'jobs' ? (
          <JobsTab />
        ) : loading ? (
          <div className="text-center text-text-secondary text-sm py-12">Loading...</div>
        ) : error && (!activity || !usage) ? (
          <ErrorNotice message={error} onRetry={reload} className="my-8" />
        ) : (
          <>
            {error && (
              <ErrorNotice
                message={`Could not refresh, showing the last loaded data: ${error}`}
                onRetry={reload}
                className="mb-4"
              />
            )}
            {tab === 'activity' ? <ActivityTab activity={activity!} /> : <UsageTab usage={usage!} />}
          </>
        )}
        </PeopleContext>
      </div>
    </div>
  );
}

type AdminTab = 'activity' | 'usage' | 'metrics' | 'review' | 'jobs' | 'users' | 'groups' | 'announcement';
const ADMIN_TABS = (['activity', 'usage', 'metrics', 'review', 'jobs', 'users', 'groups', 'announcement'] as AdminTab[])
  .filter(t => t !== 'groups' || HAS.ownAccounts);
function isAdminTab(t: string | undefined): t is AdminTab {
  return !!t && (ADMIN_TABS as string[]).includes(t);
}

// The gateway's "recent" list is everyone seen in the last 24 hours who is not
// online now. The card and the Activity filter use the same words for it.
const RECENT_LABEL = 'Recent (24h)';

function TabButton({ current, value, onClick, children }: {
  current: AdminTab;
  value: AdminTab;
  onClick: (t: AdminTab) => void;
  children: React.ReactNode;
}) {
  const active = current === value;
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (active) ref.current?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [active]);
  return (
    <button
      ref={ref}
      onClick={() => onClick(value)}
      className={`px-2.5 sm:px-4 py-2 text-sm whitespace-nowrap transition-colors cursor-pointer border-b-2 -mb-px ${
        active
          ? 'border-accent text-accent'
          : 'border-transparent text-text-secondary hover:text-text-primary'
      }`}
    >
      {children}
    </button>
  );
}


type ActivityStatus = 'online' | 'recent' | 'offline';
type ActivityFilter = 'all' | 'online' | 'recent';

const STATUS_LABELS: Record<ActivityStatus, string> = {
  online: 'Online',
  recent: RECENT_LABEL,
  offline: 'Not seen in 24h',
};

// One list of tracked users, with a filter for who is online or recent, so
// nobody is listed twice.
function ActivityTab({ activity }: { activity: AdminActivity }) {
  const [filter, setFilter] = useState<ActivityFilter>('all');
  // Keyed by user key: two users can show the same last address (one
  // handed an address another removed).
  const idOf = (u: AdminActivityUser) => u.user ?? u.email;
  const online = new Set(activity.online.map(idOf));
  const recent = new Set(activity.recent.map(idOf));
  const statusOf = (id: string): ActivityStatus =>
    online.has(id) ? 'online' : recent.has(id) ? 'recent' : 'offline';
  const rows = activity.all_users.filter(u => filter === 'all' || statusOf(idOf(u)) === filter);
  const filters: { value: ActivityFilter; label: string }[] = [
    { value: 'all', label: `All (${activity.total})` },
    { value: 'online', label: `Online (${activity.online.length})` },
    { value: 'recent', label: `${RECENT_LABEL} (${activity.recent.length})` },
  ];

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <h3 className="text-sm font-semibold text-text-primary">Tracked users</h3>
        <div role="group" aria-label="Show" className="flex flex-wrap gap-1">
          {filters.map(f => (
            <button
              key={f.value}
              onClick={() => setFilter(f.value)}
              aria-pressed={filter === f.value}
              className={`px-2.5 py-1 rounded-lg text-xs cursor-pointer transition-colors border ${
                filter === f.value
                  ? 'bg-accent/20 text-accent border-accent'
                  : 'bg-bg-tertiary text-text-secondary border-border hover:text-text-primary'
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>
      <div className="bg-bg-secondary border border-border rounded-lg divide-y divide-border max-h-[50vh] overflow-y-auto">
        {rows.map(u => (
          <UserRow key={idOf(u)} user={u} status={statusOf(idOf(u))} />
        ))}
        {activity.all_users.length === 0 ? (
          <div className="px-4 py-6 text-center text-text-secondary text-sm">No activity recorded yet</div>
        ) : rows.length === 0 && (
          <div className="px-4 py-6 text-center text-text-secondary text-sm">No users match this filter</div>
        )}
      </div>
    </div>
  );
}

function UserRow({ user, status }: { user: { user?: string; email: string; last_seen_at: string; source: string }; status: ActivityStatus }) {
  const person = usePersonLines()(user.user, user.email);
  const dotColor = status === 'online' ? 'bg-success' : status === 'recent' ? 'bg-text-secondary' : 'bg-text-secondary/30';
  return (
    <div className="flex items-center gap-3 px-4 py-2.5">
      <span role="img" aria-label={STATUS_LABELS[status]} title={STATUS_LABELS[status]} className={`w-2 h-2 rounded-full ${dotColor} flex-shrink-0`} />
      <div className="flex-1 min-w-0">
        <div className="text-sm text-text-primary truncate">{person.name}</div>
        <div className="text-[11px] text-text-secondary truncate">{person.detail}</div>
      </div>
      <div className="text-right flex-shrink-0">
        <div className="text-xs text-text-secondary">{timeAgo(user.last_seen_at)}</div>
        <div className="text-[11px] text-text-secondary">{sourceLabel(user.source)}</div>
      </div>
    </div>
  );
}

function UsageTab({ usage }: { usage: AdminUsage }) {
  const linesOf = usePersonLines();
  return (
    <div className="space-y-6">
      {/* Period */}
      <div className="text-sm text-text-secondary">
        Period: <span className="text-text-primary font-medium">{formatPeriod(usage.period)}</span>
        {' '}&middot;{' '}
        {usage.total_requests.toLocaleString()} requests
        {' '}&middot;{' '}
        {formatTokens(usage.total_tokens)} tokens
      </div>

      {/* Per-user table */}
      <div>
        <h3 className="text-sm font-semibold text-text-primary mb-2">Per-user usage</h3>
        <div className="bg-bg-secondary border border-border rounded-lg overflow-hidden">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-left text-text-secondary text-xs">
                <th className="px-4 py-2 font-medium">User</th>
                <th className="px-4 py-2 font-medium text-right">Tokens</th>
                <th className="px-4 py-2 font-medium text-right">Requests</th>
                {HAS.apiKeys && <th className="px-4 py-2 font-medium text-right hidden md:table-cell">Browser</th>}
                {HAS.apiKeys && <th className="px-4 py-2 font-medium text-right hidden md:table-cell">API</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {usage.top_users.map(u => {
                const person = linesOf(u.user, u.email);
                const browserTokens = u.by_source?.browser?.tokens || 0;
                const apiTokens = u.by_source?.api_key?.tokens || 0;
                // Bar width relative to top user
                const maxTokens = usage.top_users[0]?.tokens || 1;
                const pct = Math.max(1, (u.tokens / maxTokens) * 100);
                return (
                  <tr key={u.user ?? u.email} className="relative">
                    <td className="px-4 py-2.5 relative">
                      {/* Background bar */}
                      <div
                        className="absolute inset-y-0 left-0 bg-accent/8"
                        style={{ width: `${pct}%` }}
                      />
                      <div className="relative">
                        <div className="text-text-primary truncate max-w-[200px]">{person.name}</div>
                        <div className="text-[10px] text-text-secondary truncate md:hidden">{person.detail}</div>
                      </div>
                    </td>
                    <td className="px-4 py-2.5 text-right text-text-primary font-mono text-xs">
                      {formatTokens(u.tokens)}
                    </td>
                    <td className="px-4 py-2.5 text-right text-text-secondary text-xs">
                      {u.requests.toLocaleString()}
                    </td>
                    {HAS.apiKeys && <td className="px-4 py-2.5 text-right text-text-secondary text-xs hidden md:table-cell">
                      {browserTokens > 0 ? formatTokens(browserTokens) : '-'}
                    </td>}
                    {HAS.apiKeys && <td className="px-4 py-2.5 text-right text-text-secondary text-xs hidden md:table-cell">
                      {apiTokens > 0 ? formatTokens(apiTokens) : '-'}
                    </td>}
                  </tr>
                );
              })}
              {usage.top_users.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-text-secondary">No usage data this month</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Tools usage */}
      {Object.keys(usage.tools_usage).length > 0 && (
        <div>
          <h3 className="text-sm font-semibold text-text-primary mb-2">Tool invocations</h3>
          <div className="bg-bg-secondary border border-border rounded-lg divide-y divide-border">
            {Object.entries(usage.tools_usage)
              .sort(([, a], [, b]) => b - a)
              .map(([tool, count]) => (
                <div key={tool} className="flex items-center px-4 py-2">
                  <span className="text-sm text-text-primary flex-1 font-mono">{tool}</span>
                  <span className="text-xs text-text-secondary">{count.toLocaleString()}</span>
                </div>
              ))}
          </div>
        </div>
      )}
    </div>
  );
}

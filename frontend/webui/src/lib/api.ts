import type { ActionList, Persona, ConversationSummary, Conversation, ChatRequest, SystemStatus, SSEEvent, MuninProfile, ArtifactSummary, ArtifactFull, Project, TagCatalog, TagPapersResponse, EmbeddingMap } from './types';
import { AUTH_BASE } from './urls';
import { appUrl } from './base';
import { HAS, knownPacks } from './installation';
import { notePerson } from './person';
import { accessLost, askHostWhoThisIs, blockedMessage, checkBlocked, classifyApiFailure, endedBy, isSessionEnded, noteRefusal, noteUserBlocked, reportApiFailure, samePerson, sessionChecked, xhrAnswer } from './session';

const API = appUrl('/api');

/**
 * fetch for every request below, so that a session that ended while the tab
 * was open, or a user who has been blocked, is noticed in one place
 * (lib/session.ts). It only reports: what it resolves or throws is exactly what
 * fetch did. A block is known before the caller sees the refusal. Use it for any request behind
 * the sign-in, also outside this file. In a host application a change is not sent, like an
 * aborted one, when somebody else has signed in meanwhile.
 */
export async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  if (!HAS.ownAccounts && (init?.method ?? 'GET') !== 'GET') await onlyForSamePerson();
  let res: Response;
  try {
    res = await fetch(input, init);
  } catch (e) {
    reportApiFailure(classifyApiFailure(e));
    throw e;
  }
  reportApiFailure(classifyApiFailure(res));
  await checkBlocked(res);
  return res;
}

async function onlyForSamePerson(): Promise<void> {
  if (!await samePerson()) throw new DOMException('Somebody else has signed in', 'AbortError');
}

// ── Personas ─────────────────────────────────────────────────────────────────

export async function fetchPersonas(): Promise<{ personas: Persona[]; default_persona: string }> {
  const res = await apiFetch(`${API}/personas`);
  if (!res.ok) throw new Error('Failed to fetch personas');
  return res.json();
}

// ── Conversations ────────────────────────────────────────────────────────────

export async function fetchChats(params?: {
  limit?: number;
  offset?: number;
  persona?: string;
  search?: string;
  project_id?: string;
  pinned_only?: boolean;
}): Promise<{ conversations: ConversationSummary[]; total: number }> {
  const query = new URLSearchParams();
  if (params?.limit) query.set('limit', String(params.limit));
  if (params?.offset) query.set('offset', String(params.offset));
  if (params?.persona) query.set('persona', params.persona);
  if (params?.search) query.set('search', params.search);
  if (params?.project_id) query.set('project_id', params.project_id);
  if (params?.pinned_only) query.set('pinned_only', 'true');
  const qs = query.toString();
  const res = await apiFetch(`${API}/chats${qs ? '?' + qs : ''}`);
  if (!res.ok) throw new Error('Failed to fetch chats');
  return res.json();
}

export async function fetchChat(id: string): Promise<Conversation> {
  const res = await apiFetch(`${API}/chats/${id}`);
  if (!res.ok) throw new Error('Failed to fetch chat');
  return res.json();
}

export async function deleteChat(id: string): Promise<void> {
  const res = await apiFetch(`${API}/chats/${id}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to delete chat');
}

export async function renameChat(id: string, title: string): Promise<void> {
  const res = await apiFetch(`${API}/chats/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  });
  if (!res.ok) throw new Error('Failed to rename chat');
}

export async function pinChat(id: string): Promise<void> {
  const res = await apiFetch(`${API}/chats/${id}/pin`, { method: 'POST' });
  if (!res.ok) throw new Error('Failed to pin chat');
}

export async function unpinChat(id: string): Promise<void> {
  const res = await apiFetch(`${API}/chats/${id}/pin`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to unpin chat');
}

// ── User ────────────────────────────────────────────────────────────────────

export interface UserProfile {
  /** The account's key, "u12". */
  user?: string;
  email: string;
  name: string;
  full_name: string;
  nickname: string;
  avatar: string;
}

// Plain fetch: this is the request the session check makes, and App answers a
// 401 here on page load by going to the login page. In a host application there is none
// to go to: lib/session.ts notes why there is no answer.
export async function fetchMe(): Promise<UserProfile> {
  if (!HAS.ownAccounts) {
    const me = await askHostWhoThisIs() as UserProfile | null;
    if (!me) throw new Error('Failed to fetch user info');
    notePerson(me.user);
    return me;
  }
  const res = await fetch(`${AUTH_BASE}/auth/me`, { credentials: 'include' });
  if (!res.ok) throw Object.assign(new Error('Failed to fetch user info'), { status: res.status });
  const me = await res.json() as UserProfile;
  notePerson(me.user);
  return me;
}

export async function updateProfile(data: { full_name?: string; nickname?: string; avatar?: string }): Promise<UserProfile> {
  const res = await apiFetch(`${AUTH_BASE}/auth/me`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
    credentials: 'include',
  });
  if (!res.ok) throw new Error('Failed to update profile');
  return res.json();
}

// ── Sign-in addresses ──────────────────────────────────────────────────────

export interface MyEmail {
  email: string;
  primary: boolean;
  // The address this session signed in with.
  current: boolean;
}

export interface MyEmails {
  emails: MyEmail[];
  max: number;
}

// The auth service answers {error: "..."} in words meant for the user.
async function authJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(`${AUTH_BASE}${path}`, {
    credentials: 'include',
    ...init,
    headers: init?.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || 'Something went wrong. Please try again.');
  return body as T;
}

export function fetchMyEmails(): Promise<MyEmails> {
  return authJson('/auth/me/emails');
}

// Mails a confirmation code to `email`. `send` reports on that mail through
// fetchCodeMailState.
export function requestEmailCode(email: string): Promise<{ email: string; send: string; expiry_minutes: number }> {
  return authJson('/auth/me/emails', { method: 'POST', body: JSON.stringify({ email }) });
}

export function confirmEmailCode(email: string, code: string): Promise<MyEmails> {
  return authJson('/auth/me/emails/verify', { method: 'POST', body: JSON.stringify({ email, code }) });
}

export function removeMyEmail(email: string): Promise<MyEmails> {
  return authJson(`/auth/me/emails/${encodeURIComponent(email)}`, { method: 'DELETE' });
}

export function makeMyEmailPrimary(email: string): Promise<MyEmails> {
  return authJson(`/auth/me/emails/${encodeURIComponent(email)}/primary`, { method: 'PUT' });
}

export async function fetchCodeMailState(send: string): Promise<'sending' | 'sent' | 'failed' | 'unknown'> {
  const res = await fetch(`${AUTH_BASE}/verify/status?send=${encodeURIComponent(send)}`, { credentials: 'include' });
  if (!res.ok) return 'unknown';
  return (await res.json()).state;
}

// ── Munin Profile ──────────────────────────────────────────────────────────

// Resolves to null when there is no profile. Every other failure rejects, so a
// caller can't mistake an outage for an empty profile and then save over it.
export async function fetchMuninProfile(): Promise<MuninProfile | null> {
  const res = await apiFetch(`${API}/profile`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error('Failed to fetch profile');
  return res.json();
}

export async function updateMuninProfile(data: Partial<Pick<MuninProfile, 'about_me' | 'response_format' | 'default_persona' | 'default_rag_sources' | 'timezone'>>): Promise<MuninProfile> {
  const res = await apiFetch(`${API}/profile`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error('Failed to update profile');
  return res.json();
}

export async function deleteMuninProfile(): Promise<void> {
  const res = await apiFetch(`${API}/profile`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to delete profile');
}

// ── API Keys ────────────────────────────────────────────────────────────────

export interface ApiKeyInfo {
  id: string;
  key_prefix: string;
  name: string;
  created_at: string;
  last_used_at: string | null;
  revoked: boolean;
  /** Requests with this key are never answered by a hosted model. Missing: an older gateway. */
  own_model_only?: boolean;
}

export interface CreateKeyResponse {
  id: string;
  key: string;
  key_prefix: string;
  name: string;
  created_at: string;
  warning: string;
}

export interface UsageStats {
  current_month: {
    /** WEIGHTED API-key tokens counted against the limit (output + input x
     *  input_weight): this month, or since an admin reset. */
    tokens_used: number;
    /** Raw API-key input / output tokens in the same window. */
    tokens_input?: number;
    tokens_output?: number;
    /** How much one input token counts (0..1). */
    input_weight?: number;
    /** The monthly limit including free tokens granted this month; null when unlimited. */
    tokens_limit: number | null;
    tokens_remaining: number | null;
    tokens_granted?: number;
    unlimited?: boolean;
    reset_at?: string | null;
    requests: number;
    /** API-key requests only; `requests` also counts browser chat. */
    api_requests?: number;
    chat_tokens?: number;
    tools_used: Record<string, number>;
  };
  api_keys: {
    key_prefix: string;
    name: string;
    tokens_this_month: number;
    last_used: string | null;
  }[];
  is_admin?: boolean;
  /** An admin paused this user's API access; their keys are kept but refused. */
  disabled?: boolean;
}

/** Thrown when the gateway refuses because an admin paused the user's API access. */
export class ApiPausedError extends Error {
  constructor(message = 'API access paused by an admin.') {
    super(message);
    this.name = 'ApiPausedError';
  }
}

async function throwIfPaused(res: Response): Promise<void> {
  if (res.status !== 403) return;
  const body = await res.json().catch(() => null);
  if (body?.error?.code === 'api_disabled') throw new ApiPausedError(body.error.message || undefined);
}

export async function fetchApiKeys(): Promise<{ keys: ApiKeyInfo[] }> {
  const res = await apiFetch(`${API}/keys`);
  if (!res.ok) throw new Error('Failed to fetch API keys');
  return res.json();
}

export async function createApiKey(name: string): Promise<CreateKeyResponse> {
  const res = await apiFetch(`${API}/keys`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  await throwIfPaused(res);
  if (!res.ok) throw new Error('Failed to create API key');
  return res.json();
}

export async function revokeApiKey(id: string): Promise<void> {
  const res = await apiFetch(`${API}/keys/${id}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to revoke API key');
}

export async function setKeyOwnModelOnly(id: string, on: boolean): Promise<void> {
  const res = await apiFetch(`${API}/keys/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ own_model_only: on }),
  });
  if (!res.ok) throw new Error('Failed to change the API key');
}

/** A one-time install command for Munin Code (gateway POST /api/munin-code/connect). */
export interface MuninCodeConnect {
  code: string;
  expires_at: string;
  linux: string;
  windows: string;
}

/** The parts of the public /api/system facts the API card shows. */
export interface SystemFacts {
  backbone?: { served_name?: string | null; display?: string | null; context_window?: number | null } | null;
  /** The hosted model that answers while the own one is off. */
  fallback?: { display?: string | null } | null;
}

export async function fetchSystemFacts(): Promise<SystemFacts> {
  const res = await apiFetch(`${API}/system`);
  if (!res.ok) throw new Error('Failed to load system facts');
  return res.json();
}

export async function createMuninCodeConnect(): Promise<MuninCodeConnect> {
  const res = await apiFetch(`${API}/munin-code/connect`, { method: 'POST' });
  await throwIfPaused(res);
  if (!res.ok) throw new Error('Failed to create an install command');
  return res.json();
}

/** One model's share of a user's usage (gateway /api/usage/me/summary). */
export interface ModelUsage {
  model: string;
  display: string;
  developer?: string | null;
  checkpoint?: string | null;
  revision?: string | null;
  quantization?: string | null;
  vllm_version?: string | null;
  /** Set for a hosted model (the Claude fallback during an outage). */
  hosted_by?: string | null;
  first_use: string | null;
  last_use: string | null;
  requests: number;
  /** Rows from before the model was recorded; model taken from history. */
  inferred_requests: number;
  conversations: number;
  deep_research_jobs: number;
  tokens_total: number;
}

export interface UsageSummary {
  from: string | null;
  to: string | null;
  models: ModelUsage[];
  totals: { requests: number; conversations: number; deep_research_jobs: number; tokens_total: number };
  statement: {
    methods?: string;
    writing_only?: string;
    acknowledgment?: string;
    references_apa?: string[];
    bibtex?: string;
  };
  notes: string[];
}

function summaryQuery(from: string, to: string, extra: Record<string, string> = {}): string {
  const q = new URLSearchParams(extra);
  if (from) q.set('from', from);
  if (to) q.set('to', to);
  const s = q.toString();
  return s ? `?${s}` : '';
}

export async function fetchUsageSummary(from: string, to: string): Promise<UsageSummary> {
  const res = await apiFetch(`${API}/usage/me/summary${summaryQuery(from, to)}`);
  if (!res.ok) throw new Error('Failed to fetch usage summary');
  return res.json();
}

/** Link for the CSV export of the same summary (a plain download). */
export function usageSummaryCsvUrl(from: string, to: string): string {
  return `${API}/usage/me/summary${summaryQuery(from, to, { format: 'csv' })}`;
}

export async function fetchUsageStats(): Promise<UsageStats> {
  const res = await apiFetch(`${API}/usage/me`);
  if (!res.ok) throw new Error('Failed to fetch usage stats');
  return res.json();
}

// ── Admin ────────────────────────────────────────────────────────────────

export interface AdminActivityUser {
  // The last address seen for this user, for display.
  email: string;
  // The user key ("u12") rows are stored under; absent from older gateways.
  user?: string;
  last_seen_at: string;
  source: string;
}

export interface AdminActivity {
  online: AdminActivityUser[];
  recent: AdminActivityUser[];
  all_users: AdminActivityUser[];
  total: number;
}

export interface AdminUsageUser {
  email: string;
  user?: string;
  tokens: number;
  requests: number;
  by_source: Record<string, { tokens: number; requests: number }>;
}

export interface AdminUsage {
  period: string;
  total_tokens: number;
  total_requests: number;
  active_users: number;
  top_users: AdminUsageUser[];
  tools_usage: Record<string, number>;
}

export async function fetchAdminActivity(): Promise<AdminActivity> {
  const res = await apiFetch(`${API}/usage/admin/activity`);
  if (!res.ok) throw new Error('Failed to fetch admin activity');
  return res.json();
}

export async function fetchAdminUsage(): Promise<AdminUsage> {
  const res = await apiFetch(`${API}/usage/admin`);
  if (!res.ok) throw new Error('Failed to fetch admin usage');
  return res.json();
}

// ── Admin: per-user API access (gateway /api/admin/api-access) ──────────────
//
// Keyed by the gateway user key, "u" + the auth user id. Changes apply at once.

export type ApiLimitMode = 'default' | 'custom' | 'unlimited';

export interface ApiAccessLedgerEntry {
  kind: 'grant' | 'reset' | 'disable' | 'enable' | 'limit' | 'own_model';
  tokens: number | null;
  month: string;
  reason: string | null;
  by: string | null;
  at: string;
}

export interface ApiAccess {
  user_key: string;
  month: string;
  disabled: boolean;
  limit_mode: ApiLimitMode;
  unlimited: boolean;
  /** The limit before grants; null when unlimited. */
  base_limit: number | null;
  /** The quotas.yml limit the default mode uses; null when that is unlimited. */
  default_limit: number | null;
  granted: number;
  /** base_limit + granted; null when unlimited. Weighted tokens. */
  limit: number | null;
  /** Weighted: output + input x input_weight. */
  used: number;
  /** Raw input / output tokens in the same window. */
  tokens_input?: number;
  tokens_output?: number;
  input_weight?: number;
  remaining: number | null;
  reset_at: string | null;
  note: string;
  active_keys: number;
  /** The active keys. Missing: an older gateway. */
  keys?: Omit<ApiKeyInfo, 'revoked'>[];
  ledger: ApiAccessLedgerEntry[];
}

export interface ApiAccessSummary {
  disabled: boolean;
  limit_mode: ApiLimitMode;
  unlimited: boolean;
  limit: number | null;
  used: number;
  granted: number;
  tokens_input?: number;
  tokens_output?: number;
}

export function userKeyOf(id: number): string {
  return `u${id}`;
}

async function apiAccessJSON<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(`${API}/admin/api-access${path}`, {
    ...init,
    headers: init?.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(body?.error?.message ?? `Request failed (${res.status})`);
  }
  return res.json();
}

export async function fetchApiAccessSummary(): Promise<{ month: string; input_weight?: number; users: Record<string, ApiAccessSummary> }> {
  return apiAccessJSON('');
}

export async function fetchApiAccess(userKey: string): Promise<ApiAccess> {
  return apiAccessJSON(`/${encodeURIComponent(userKey)}`);
}

export async function updateApiAccess(userKey: string, patch: {
  disabled?: boolean;
  limit_mode?: ApiLimitMode;
  limit?: number;
  note?: string;
  reason?: string;
}): Promise<ApiAccess> {
  return apiAccessJSON(`/${encodeURIComponent(userKey)}`, { method: 'PUT', body: JSON.stringify(patch) });
}

export async function setUserKeyOwnModelOnly(userKey: string, keyId: string, on: boolean): Promise<ApiAccess> {
  return apiAccessJSON(`/${encodeURIComponent(userKey)}/keys/${encodeURIComponent(keyId)}`, {
    method: 'PATCH', body: JSON.stringify({ own_model_only: on }),
  });
}

export async function grantApiTokens(userKey: string, tokens: number, reason?: string): Promise<ApiAccess> {
  return apiAccessJSON(`/${encodeURIComponent(userKey)}/grant`, {
    method: 'POST', body: JSON.stringify({ tokens, reason: reason || undefined }),
  });
}

export async function resetApiUsage(userKey: string, reason?: string): Promise<ApiAccess> {
  return apiAccessJSON(`/${encodeURIComponent(userKey)}/reset`, {
    method: 'POST', body: JSON.stringify({ reason: reason || undefined }),
  });
}

// ── Admin: the users of a host application (gateway /api/admin/host-users) ──

export interface HostUser {
  /** "h-3f9a": for requests, not for people. */
  key: string;
  name: string;
  email: string | null;
  groups: string[];
  admin: boolean;
  blocked: boolean;
  created_at: string;
  updated_at: string;
}

/** Everybody the host application has registered, by name. */
export async function fetchHostUsers(): Promise<HostUser[]> {
  const res = await apiFetch(`${API}/admin/host-users`);
  if (!res.ok) throw new Error(errorMessage(await res.json().catch(() => null)) || `Request failed (${res.status})`);
  return (await res.json()).users;
}

// ── Admin: blocking a user (gateway /api/admin/user-blocks) ─────────────────

export interface UserBlock {
  blocked: boolean;
  reason: string | null;
  by: string | null;
  at: string | null;
}

export interface UserBlockResult extends UserBlock {
  user_key: string;
  /** False while a part of Munin has not answered yet; the gateway repeats it. */
  confirmed: boolean;
  /** Those parts: "backend", "standby backend", "munin-auth". */
  waiting: string[];
}

/** The blocked users, by user key. */
export async function fetchUserBlocks(): Promise<Record<string, UserBlock>> {
  const res = await apiFetch(`${API}/admin/user-blocks`);
  if (!res.ok) throw new Error(errorMessage(await res.json().catch(() => null)) || `Request failed (${res.status})`);
  return (await res.json()).users;
}

export async function setUserBlocked(userKey: string, blocked: boolean, reason?: string): Promise<UserBlockResult> {
  const res = await apiFetch(`${API}/admin/user-blocks/${encodeURIComponent(userKey)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ blocked, reason: reason || undefined }),
  });
  if (!res.ok) throw new Error(errorMessage(await res.json().catch(() => null)) || `Request failed (${res.status})`);
  return res.json();
}

// ── Admin: weekly chat review (REVIEW-LOOP-PLAN.md) ─────────────────────────
//
// The cluster serves the review job's metrics.json: counts, pseudonyms
// (U12), conversation-id prefixes, signal kinds and the judges' paraphrases,
// plus the operator's decisions and the decision worker's steps. Never chat
// text.

export interface ReviewTrend {
  users: number | null;
  conversations: number | null;
  user_turns: number | null;
  replies: number | null;
  marker_rate: number | null;
  tool_fail_rate: number | null;
  latency_p50_s: number | null;
  latency_p90_s: number | null;
  claimed_action_notes: number | null;
  cjk_leaks: number | null;
  wrong_language: number | null;
  complaint_candidates: number | null;
  reports: number | null;
  abandoned_after_failure: number | null;
  tool_calls: number | null;
  tool_failures: number | null;
}

export interface ReviewWeekSummary {
  week: string;
  real: ReviewTrend;
  regressions: string[];
  packets: number;
  // Judged failures (stage 2); null when the week was not judged.
  failures?: number | null;
  // Judged failures without a decision yet; null when the week was not judged.
  undecided?: number | null;
}

// Per judge: its findings the operator kept (test case, fix) or called wrong.
export interface ReviewJudgeScore {
  kept: number;
  wrong: number;
}

export interface ReviewWeekList {
  weeks: ReviewWeekSummary[];
  judges: Record<string, ReviewJudgeScore>;
}

export type ReviewAction = 'case' | 'fix' | 'known' | 'wrong';

export interface ReviewDecision {
  finding: string;
  action: ReviewAction;
  reason: string | null;
  // Facts the operator verified outside the chat; the drafter treats them as established.
  truth?: string;
  by: string;
  at: string;
  // Set on a group decision: the group's first finding, the one a test case
  // is drafted from.
  group?: string;
}

export interface ReviewCaseCheck {
  type: string;
  [param: string]: unknown;
}

// The decision worker's latest step for a finding (REVIEW-LOOP-PLAN.md 10d).
export interface ReviewWorkerStep {
  finding: string;
  step: 'drafted' | 'rejected' | 'needs_attachment' | 'draft_failed' | 'baseline_deferred'
    | 'baseline_failed' | 'promoted' | 'retired' | 'noted' | 'note_failed' | 'note_waiting';
  at: string;
  decision_at?: string | null;
  case_id?: string;
  detail?: string;
  category?: string;
  tier?: 'mechanical' | 'rubric';
  checks?: ReviewCaseCheck[];
  rubric?: string[];
  passes?: number;
  graded?: number;
  runs?: number;
  cost_usd?: number;
  // A fix note (phase 4 step 1): Claude's diagnosis against the deployed source.
  note?: ReviewFixNote;
  commit?: string | null;
  turns?: number;
}

export interface ReviewFixNote {
  kind: 'harness_fix' | 'model_limit' | 'not_a_bug' | 'unclear';
  summary: string;
  cause: string;
  locations: { path: string; line: number; why: string }[];
  change: string;
  tests: string[];
  cases: string[];
  risk: string;
  measurable_by_replay: boolean;
  hands_off: boolean;
  confidence: 'low' | 'medium' | 'high';
}

export interface ReviewFailure {
  conv: string;
  user: string;
  turn: number;
  category: string;
  severity: 'high' | 'medium' | 'low';
  confidence: number;
  complaint_turn: number | null;
  justified: 'yes' | 'no' | 'partly' | 'no_complaint';
  summary: string;
  expected: string;
  status: 'NEW' | 'KNOWN' | 'RECURRING';
  // The earlier decision the status matched: "<week> <finding id>".
  status_ref?: string | null;
  // "<conv prefix>:<turn>"; the key for decisions and worker steps.
  id?: string;
  judges: string[];
  agreed: boolean | null;
}

export interface ReviewTriage {
  packets: number;
  skipped?: string | null;
  qwen_model: string | null;
  qwen_judged: number;
  claude_judged: number;
  claude_available?: boolean;
  claude_cost_usd: number;
  failures: number;
  by_category: Record<string, number>;
  by_severity: Record<string, number>;
  justified_complaints: number;
  judge_agreement: number | null;
  rows: ReviewFailure[];
}

export interface ReviewToolStat {
  calls: number;
  failed: number;
  rate: number;
}

export interface ReviewMetrics extends ReviewTrend {
  new_conversations: number;
  marker_counts: Record<string, number>;
  empty_replies: number;
  orphan_turns: number;
  turns_over_5min: number;
  tools: Record<string, ReviewToolStat>;
  failure_classes: Record<string, number>;
  audits: Record<string, number>;
  complaint_kinds: Record<string, number>;
}

export interface ReviewConversation {
  conv: string;
  user: string;
  stratum: 'real' | 'admin';
  signals: Record<string, number>;
  score: number;
}

export interface ReviewWeek {
  week: string;
  window?: { start: string; end: string };
  real: ReviewMetrics;
  admin: ReviewMetrics;
  harness: { conversations?: number };
  regressions: string[];
  packets: number;
  conversations?: ReviewConversation[];
  triage?: ReviewTriage | null;
  decisions?: Record<string, ReviewDecision>;
  actions?: Record<string, ReviewWorkerStep>;
  // Fix notes per finding (a Fix decision also keeps or drafts a test case, in `actions`).
  notes?: Record<string, ReviewWorkerStep>;
}

async function reviewGet<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(`${API}/admin/review/${path}`, { credentials: 'include', ...init });
  if (!res.ok) {
    let detail = '';
    try {
      detail = errorMessage(await res.json());
    } catch {
      /* not JSON */
    }
    throw new Error(detail || `Review request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export async function fetchReviewWeeks(): Promise<ReviewWeekList> {
  const body = await reviewGet<Partial<ReviewWeekList>>('weeks');
  return { weeks: body.weeks ?? [], judges: body.judges ?? {} };
}

export async function fetchReviewWeek(week: string): Promise<ReviewWeek> {
  return reviewGet<ReviewWeek>(`weeks/${encodeURIComponent(week)}`);
}

export async function postReviewDecision(
  week: string, findings: string | string[], action: ReviewAction, reason?: string, truth?: string,
): Promise<ReviewDecision[]> {
  // One finding, or a group (one conversation, one kind) decided at once.
  const target = typeof findings === 'string' ? { finding: findings } : { findings };
  const body = await reviewGet<{ decision: ReviewDecision; decisions?: ReviewDecision[] }>(
    `weeks/${encodeURIComponent(week)}/decisions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...target, action, ...(reason ? { reason } : {}), ...(truth ? { truth } : {}) }),
    });
  return body.decisions ?? [body.decision];
}

// ── Admin: Users + Groups (P1 #11) ──────────────────────────────────────────
//
// CRUD against the auth service. All endpoints require an admin session
// cookie. Failure surfaces a server-supplied error string when present so
// the UI can show "email already in use" instead of a generic "Failed".

const AUTH_ADMIN = `${AUTH_BASE}/admin`;

export type AdminRole = 'user' | 'group_leader' | 'admin';

export interface AdminUser {
  id: number;
  first_name: string;
  last_name: string;
  // `name` is a back-compat alias the auth service computes as
  // f"{first_name} {last_name}".strip(). Kept on the type so legacy
  // consumers (retrieval's X-Munin-Name header, /auth/me) don't need
  // to change all at once.
  name: string;
  role: AdminRole;
  // Primary group: the one knowledge-base uploads go to.
  group: string | null;
  // Every group the user belongs to, primary first. Optional only so a
  // frontend can run against an auth service that predates the field.
  groups?: string[];
  username: string | null;
  primary_email: string;
  // Account key all of the user's data is stored under. Set once, never
  // changed: logging in with any address, or changing the primary, keeps it.
  identity_email?: string | null;
  emails: string[];
  created_at: string;
  updated_at: string;
}

export interface AdminGroup {
  slug: string;
  display_name: string;
  member_count: number;
  created_at: string;
  updated_at: string;
}

async function adminRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const res = await apiFetch(`${AUTH_ADMIN}${path}`, {
    credentials: 'include',
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...(init.headers || {}),
    },
  });
  return res;
}

/**
 * The human-readable message in an error response body, whichever shape it
 * has. The backend's HTTPExceptions arrive as {"detail": {"error": {"message"}}}
 * (FastAPI wraps the detail), responses it builds itself as
 * {"error": {"message"}}, the auth service sends {"error": "..."}, and
 * FastAPI's own errors {"detail": "..."}. Reading only `body.error` showed
 * users "Request failed (400)" instead of the reason. Empty when none found.
 */
export function errorMessage(body: unknown): string {
  const pick = (v: unknown): string => {
    if (typeof v === 'string') return v;
    if (v && typeof v === 'object') {
      const o = v as Record<string, unknown>;
      if (typeof o.message === 'string') return o.message;
      if (o.error !== undefined) return pick(o.error);
    }
    return '';
  };
  if (!body || typeof body !== 'object') return '';
  const b = body as Record<string, unknown>;
  return pick(b.error) || pick(b.detail);
}

async function adminJSON<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await adminRequest(path, init);
  if (!res.ok) {
    let detail = '';
    try {
      const body = await res.json();
      detail = errorMessage(body);
    } catch {
      // not JSON
    }
    throw new Error(detail || `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export async function fetchAdminUsers(): Promise<AdminUser[]> {
  const data = await adminJSON<{ users: AdminUser[] }>('/users');
  return data.users;
}

export async function createAdminUser(input: {
  first_name: string;
  last_name?: string;
  email: string;
  role?: AdminRole;
  group?: string | null;
  username?: string | null;
}): Promise<AdminUser> {
  return adminJSON<AdminUser>('/users', {
    method: 'POST',
    body: JSON.stringify(input),
  });
}

export async function updateAdminUser(id: number, patch: {
  first_name?: string;
  last_name?: string;
  role?: AdminRole;
  group?: string | null;
  username?: string | null;
}): Promise<AdminUser> {
  return adminJSON<AdminUser>(`/users/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
}

export async function deleteAdminUser(id: number): Promise<void> {
  const res = await adminRequest(`/users/${id}`, { method: 'DELETE' });
  if (!res.ok) {
    let detail = '';
    try { detail = errorMessage(await res.json()); } catch { /* */ }
    throw new Error(detail || `Delete failed (${res.status})`);
  }
}

export async function addAdminUserEmail(id: number, email: string): Promise<AdminUser> {
  return adminJSON<AdminUser>(`/users/${id}/emails`, {
    method: 'POST',
    body: JSON.stringify({ email }),
  });
}

export async function removeAdminUserEmail(id: number, email: string): Promise<AdminUser> {
  return adminJSON<AdminUser>(`/users/${id}/emails/${encodeURIComponent(email)}`, {
    method: 'DELETE',
  });
}

export async function setAdminUserPrimaryEmail(id: number, email: string): Promise<AdminUser> {
  return adminJSON<AdminUser>(`/users/${id}/emails/${encodeURIComponent(email)}/primary`, {
    method: 'PUT',
  });
}

export async function fetchAdminGroups(): Promise<AdminGroup[]> {
  const data = await adminJSON<{ groups: AdminGroup[] }>('/groups');
  return data.groups;
}

export async function createAdminGroup(input: {
  slug: string;
  display_name: string;
}): Promise<AdminGroup> {
  return adminJSON<AdminGroup>('/groups', {
    method: 'POST',
    body: JSON.stringify(input),
  });
}

export async function updateAdminGroup(slug: string, display_name: string): Promise<AdminGroup> {
  return adminJSON<AdminGroup>(`/groups/${encodeURIComponent(slug)}`, {
    method: 'PATCH',
    body: JSON.stringify({ display_name }),
  });
}

export async function deleteAdminGroup(slug: string): Promise<void> {
  const res = await adminRequest(`/groups/${encodeURIComponent(slug)}`, { method: 'DELETE' });
  if (!res.ok) {
    let detail = '';
    try { detail = errorMessage(await res.json()); } catch { /* */ }
    throw new Error(detail || `Delete failed (${res.status})`);
  }
}

// ── Group membership ───────────────────────────────────────────────────────
// A user can belong to several groups. These manage the membership join
// table; the user's primary group (AdminUser.group) is maintained server-side.

export async function fetchGroupMembers(slug: string): Promise<AdminUser[]> {
  const data = await adminJSON<{ members: AdminUser[] }>(`/groups/${encodeURIComponent(slug)}/members`);
  return data.members;
}

export async function addGroupMember(slug: string, userId: number): Promise<AdminUser[]> {
  const data = await adminJSON<{ members: AdminUser[] }>(`/groups/${encodeURIComponent(slug)}/members`, {
    method: 'POST',
    body: JSON.stringify({ user_id: userId }),
  });
  return data.members;
}

export async function removeGroupMember(slug: string, userId: number): Promise<AdminUser[]> {
  const data = await adminJSON<{ members: AdminUser[] }>(
    `/groups/${encodeURIComponent(slug)}/members/${userId}`,
    { method: 'DELETE' },
  );
  return data.members;
}

// ── Admin metrics (Prometheus proxy) ───────────────────────────────────────

/**
 * Prometheus range-query response, narrowed to the fields the
 * dashboard actually reads. The proxy on retrieval forwards the
 * upstream body verbatim; nothing else is added.
 */
export interface PromSeries {
  metric: Record<string, string>;
  values: Array<[number, string]>; // [unix_seconds, value_as_string]
}

export interface PromRangeResponse {
  status: 'success' | 'error';
  data: {
    resultType: 'matrix';
    result: PromSeries[];
  };
  errorType?: string;
  error?: string;
}

export interface PromInstantResponse {
  status: 'success' | 'error';
  data: {
    resultType: 'vector' | 'scalar' | 'string';
    result: Array<{ metric: Record<string, string>; value: [number, string] }>;
  };
  errorType?: string;
  error?: string;
}

/** Throws a generic Error with the upstream message on non-2xx. */
async function metricsRequest(path: string, body: object): Promise<unknown> {
  const res = await apiFetch(`${API}/admin/metrics/${path}`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = '';
    try {
      const err = await res.json();
      detail = errorMessage(err);
    } catch {
      /* not JSON */
    }
    throw new Error(detail || `Metrics request failed (${res.status})`);
  }
  return res.json();
}

export async function metricsQueryRange(
  query: string,
  start: Date,
  end: Date,
  stepSeconds: number,
): Promise<PromRangeResponse> {
  return (await metricsRequest('query_range', {
    query,
    start: start.toISOString(),
    end: end.toISOString(),
    step: `${stepSeconds}s`,
  })) as PromRangeResponse;
}

export async function metricsQuery(
  query: string,
  at?: Date,
): Promise<PromInstantResponse> {
  return (await metricsRequest('query', {
    query,
    ...(at ? { time: at.toISOString() } : {}),
  })) as PromInstantResponse;
}


// ── Announcements ───────────────────────────────────────────────────────────

export interface Announcement {
  message: string;
  level: 'info' | 'warning' | 'error';
  updated_at: string;
}

export async function fetchAnnouncement(): Promise<Announcement | null> {
  const res = await apiFetch(`${API}/announcement`);
  if (!res.ok) return null;
  const data = await res.json();
  return data.announcement || null;
}

export async function setAnnouncement(message: string, level: string = 'info'): Promise<void> {
  const res = await apiFetch(`${API}/announcement`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, level }),
  });
  if (!res.ok) throw new Error('Failed to set announcement');
}

export async function clearAnnouncement(): Promise<void> {
  const res = await apiFetch(`${API}/announcement`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to clear announcement');
}

// ── Documents ───────────────────────────────────────────────────────────────

export interface UploadedDocument {
  document_id: string;
  filename: string;
  chunks: number;
  status: 'embedded' | 'stored';
  // For a TEXT upload that stored without embedding, saying why:
  // 'no_text_layer' (a scanned/printed PDF; OCR is running in the background
  // and the document becomes searchable shortly), 'no_text_extracted' (parser
  // read nothing and no recovery applies), 'no_chunks', or 'index_unavailable'
  // (operational). Images store with no reason, since that is the correct
  // outcome for them. The rest say that the file could not be read, or only its
  // beginning ('pages_cut', 'text_cut', or without some pages 'page_failed': also when
  // embedded), or only the header of a mail ('encrypted', 'sealed' in a signature).
  // 'busy' is read in the background, like a scan, and so is a long spreadsheet.
  // See BACKEND-API.md 4.9.
  reason?: 'no_text_layer' | 'no_text_extracted' | 'no_chunks' | 'index_unavailable'
    | 'damaged' | 'password' | 'limit' | 'crashed' | 'failed' | 'busy' | 'pages_cut' | 'text_cut'
    | 'page_failed' | 'encrypted' | 'sealed';
  // The file has text a reader cannot see; it is not in the search or the prompt.
  hidden_text?: true;
  // The collection it is in, if any (BACKEND-API.md 4.11j).
  collection_id?: string;
  // What to tell the user about the two fields above, and which attachments of a mail
  // were not read, in full sentences.
  note?: string;
  // 'data': any non-document type (instrument export, spreadsheet, zip).
  // Attached to a message it is copied to the code sandbox's inputs/. Of these only
  // XLSX, XLS, CSV and TSV are embedded: their names, headers and rows with words.
  kind?: 'data';
  size_bytes?: number;
  upload_time: string;
}

export async function uploadDocument(
  file: File,
  conversationId?: string | null,
  onProgress?: (pct: number) => void,
  signal?: AbortSignal,
  uploadId?: string,
): Promise<UploadedDocument> {
  if (!HAS.ownAccounts) {
    await onlyForSamePerson();
    signal?.throwIfAborted();
  }
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${API}/documents/upload`);

    if (onProgress) {
      xhr.upload.addEventListener('progress', (e) => {
        if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100));
      });
    }

    xhr.onload = () => {
      reportApiFailure(classifyApiFailure(xhrAnswer(xhr)));
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText));
        } catch {
          reject(new Error('Upload succeeded but the server response was malformed'));
        }
      } else {
        // The backend returns { error: { message } }, but a gateway/proxy
        // error (502/504) can send a non-JSON body. Guard the parse so the
        // real status still surfaces instead of a thrown SyntaxError.
        let msg = `Upload failed (${xhr.status})`;
        try {
          const body: unknown = JSON.parse(xhr.responseText);
          if (xhr.status === 403) noteRefusal(body);
          msg = errorMessage(body) || msg;
        } catch {
          // Not JSON: the message keeps the status.
          if (xhr.status === 403) noteRefusal(null);
        }
        reject(new Error(msg));
      }
    };
    xhr.onerror = () => {
      // Also what a redirect to the login page looks like (lib/session.ts).
      reportApiFailure('network');
      reject(new Error('Upload failed'));
    };
    xhr.onabort = () => reject(new DOMException('Upload cancelled', 'AbortError'));
    signal?.addEventListener('abort', () => xhr.abort(), { once: true });

    const form = new FormData();
    form.append('file', file);
    if (conversationId) form.append('conversation_id', conversationId);
    if (uploadId) form.append('upload_id', uploadId);
    xhr.send(form);
  });
}

/** Aborting the request does not stop the server, so this removes the document too. */
export async function cancelUpload(uploadId: string): Promise<void> {
  const res = await apiFetch(`${API}/documents/upload/${encodeURIComponent(uploadId)}/cancel`, { method: 'POST' });
  if (!res.ok) throw new Error('Failed to cancel upload');
}

export async function fetchDocuments(conversationId?: string): Promise<{ documents: UploadedDocument[]; index_available?: boolean }> {
  const qs = conversationId ? `?conversation_id=${encodeURIComponent(conversationId)}` : '';
  const res = await apiFetch(`${API}/documents${qs}`);
  if (!res.ok) throw new Error('Failed to fetch documents');
  return res.json();
}

export async function deleteDocument(id: string): Promise<void> {
  const res = await apiFetch(`${API}/documents/${id}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to delete document');
}

// ── Sharing documents (BACKEND-API.md 4.11j) ─────────────────────────────

export interface Reader {
  key: string;
  kind: 'person' | 'group' | 'everyone';
  name: string;
}

export interface Collection {
  id: string;
  name: string;
  documents: number;
  readers: Reader[];
  // Only for an admin looking at what somebody else shares.
  owner?: string;
}

export interface Collections {
  collections: Collection[];
  can_share: boolean;
  can_share_with_everyone: boolean;
  groups: { key: string; name: string }[];
  others?: Collection[];
}

export interface SharedDocument {
  document_id: string;
  filename: string;
  upload_time: string;
  owner: string;
  collection: string;
}

// The error's text is meant for the user.
async function sharingJson<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const res = await apiFetch(`${API}${path}`, {
    method,
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  });
  const answer = await res.json().catch(() => null);
  if (!res.ok) throw new Error(errorMessage(answer) || 'Something went wrong. Please try again.');
  return answer as T;
}

export const fetchCollections = () => sharingJson<Collections>('/collections');
export const fetchSharedDocuments = () => sharingJson<{ documents: SharedDocument[] }>('/documents/shared');
export const createCollection = (name: string) => sharingJson<Collection>('/collections', 'POST', { name });
export const changeCollection = (id: string, change: { name?: string; add?: string[]; remove?: string[] }) =>
  sharingJson<Collection>(`/collections/${encodeURIComponent(id)}`, 'PATCH', change);
export const deleteCollection = (id: string) =>
  sharingJson<{ deleted: true }>(`/collections/${encodeURIComponent(id)}`, 'DELETE');
export const findPerson = (email: string) =>
  sharingJson<{ key: string; name: string }>('/collections/people', 'POST', { email });
export const fileDocument = (id: string, collectionId: string | null) =>
  sharingJson<unknown>(`/documents/${encodeURIComponent(id)}/collection`, 'PUT', { collection_id: collectionId });
export const documentFileUrl = (id: string) => `${API}/documents/${encodeURIComponent(id)}/file`;

// ── Reports ─────────────────────────────────────────────────────────────

export async function reportChat(
  conversationId: string,
  reason?: string,
): Promise<{ reported: boolean; report_id: string }> {
  const res = await apiFetch(`${API}/chats/${conversationId}/report`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ reason: reason || undefined }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(errorMessage(err) || `Report failed (${res.status})`);
  }
  return res.json();
}

// ── Deep Research ─────────────────────────────────────────────────────────────
// Long-running detached backend agent. `start` returns immediately with a
// job_id; `status` is polled (durable across disconnect). The finished report is
// delivered as a markdown artifact in the conversation. Auth (X-Munin-Email) is
// injected by the gateway, same as every other /api call.

export interface ResearchEventDTO { t: number; type: string; [k: string]: unknown }

export interface ResearchStatus {
  job_id: string;
  conversation_id?: string;
  question: string;
  status: 'queued' | 'running' | 'done' | 'error' | 'cancelled';
  events?: ResearchEventDTO[];
  artifact_id?: string | null;
  error?: string | null;
}

export async function startDeepResearch(
  conversationId: string | null,
  question: string,
  budgets?: { max_subq?: number; screen_keep?: number; read_cap?: number },
): Promise<{ job_id: string; conversation_id: string; created_conversation: boolean; status: string }> {
  const res = await apiFetch(`${API}/research/start`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    // Omit conversation_id for a brand-new chat; the backend creates one and
    // returns it so we can switch to it.
    body: JSON.stringify({ ...(conversationId ? { conversation_id: conversationId } : {}), question, ...budgets }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(errorMessage(err) || `Failed to start research (${res.status})`);
  }
  return res.json();
}

export async function cancelDeepResearch(jobId: string): Promise<void> {
  const res = await apiFetch(`${API}/research/cancel/${encodeURIComponent(jobId)}`, { method: 'POST' });
  if (!res.ok) throw new Error(`Failed to cancel research (${res.status})`);
}

export async function getResearchStatus(jobId: string): Promise<ResearchStatus> {
  const res = await apiFetch(`${API}/research/status/${encodeURIComponent(jobId)}`);
  if (!res.ok) throw new Error(`Failed to fetch research status (${res.status})`);
  return res.json();
}

// The conversation's most recent DR job (+ its event log), or {job: null}. Used
// on chat open to re-load and render the inline research view.
export async function fetchResearchForConversation(conversationId: string): Promise<{ job: ResearchStatus | null }> {
  const res = await apiFetch(`${API}/research/for-conversation/${encodeURIComponent(conversationId)}`);
  if (!res.ok) return { job: null };
  return res.json();
}

// ── Artifacts ───────────────────────────────────────────────────────────────

export async function fetchArtifacts(conversationId: string): Promise<{ artifacts: ArtifactSummary[]; total: number }> {
  const res = await apiFetch(`${API}/chats/${conversationId}/artifacts`);
  if (!res.ok) throw new Error('Failed to fetch artifacts');
  return res.json();
}

export async function fetchArtifact(conversationId: string, artifactId: string, version?: number): Promise<ArtifactFull> {
  const qs = version ? `?version=${version}` : '';
  const res = await apiFetch(`${API}/chats/${conversationId}/artifacts/${artifactId}${qs}`);
  if (!res.ok) throw new Error('Failed to fetch artifact');
  return res.json();
}

/** The sandbox artifact id inside a `/api/artifacts/{cid}/{aid}` URL. */
export function sandboxArtifactId(externalUrl?: string | null): string | null {
  const m = externalUrl?.match(/^\/api\/artifacts\/[^/]+\/([0-9a-f]+)$/);
  return m ? m[1] : null;
}

/**
 * A zip of the chat's code outputs (all of them, or the given sandbox
 * artifact ids) with the input files, the code that produced them, the
 * package versions and a SHA256SUMS file to verify it against.
 */
export async function fetchBundle(conversationId: string, sandboxIds?: string[]): Promise<Blob> {
  const qs = sandboxIds && sandboxIds.length ? `?ids=${sandboxIds.join(',')}` : '';
  const res = await apiFetch(`${API}/bundles/${encodeURIComponent(conversationId)}${qs}`, { credentials: 'include' });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(body?.detail?.error?.message ?? body?.error?.message ?? `Download failed (${res.status})`);
  }
  return res.blob();
}

export async function fetchArtifactStructure(conversationId: string, artifactId: string, version?: number): Promise<{ format: string; data: string }> {
  const qs = version ? `?version=${version}` : '';
  const res = await apiFetch(`${API}/chats/${conversationId}/artifacts/${artifactId}/structure${qs}`);
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(body?.detail?.error?.message ?? body?.error?.message ?? 'Could not load the structure');
  }
  return res.json();
}

export async function updateArtifact(conversationId: string, artifactId: string, content: string, changeSummary: string): Promise<ArtifactFull> {
  const res = await apiFetch(`${API}/chats/${conversationId}/artifacts/${artifactId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, change_summary: changeSummary }),
  });
  if (!res.ok) throw new Error('Failed to update artifact');
  return res.json();
}

// ── Projects ────────────────────────────────────────────────────────────────

export async function fetchProjects(archived?: boolean): Promise<{ projects: Project[]; total: number }> {
  const qs = archived ? '?archived=true' : '';
  const res = await apiFetch(`${API}/projects${qs}`);
  if (!res.ok) throw new Error('Failed to fetch projects');
  return res.json();
}

export async function fetchProject(id: string): Promise<Project> {
  const res = await apiFetch(`${API}/projects/${id}`);
  if (!res.ok) throw new Error('Failed to fetch project');
  return res.json();
}

export async function createProject(data: { name: string; description?: string; instructions?: string; default_persona?: string }): Promise<Project> {
  const res = await apiFetch(`${API}/projects`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error('Failed to create project');
  return res.json();
}

// null clears a field. Leaving a key out keeps its stored value.
export async function updateProject(id: string, data: { name?: string; description?: string | null; instructions?: string | null; default_persona?: string | null; archived?: boolean }): Promise<Project> {
  const res = await apiFetch(`${API}/projects/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(errorMessage(err) || 'Failed to update project');
  }
  return res.json();
}

export async function deleteProject(id: string): Promise<void> {
  const res = await apiFetch(`${API}/projects/${id}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to delete project');
}

export async function fileConversation(projectId: string, conversationId: string): Promise<void> {
  const res = await apiFetch(`${API}/projects/${projectId}/conversations/${conversationId}`, { method: 'POST' });
  if (!res.ok) throw new Error('Failed to file conversation');
}

export async function unfileConversation(projectId: string, conversationId: string): Promise<void> {
  const res = await apiFetch(`${API}/projects/${projectId}/conversations/${conversationId}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to unfile conversation');
}

// ── Knowledge / Tags ────────────────────────────────────────────────────────

/** For the addresses of the corpus pack. Without it they only refuse, so they are not asked. */
async function corpusFetch(address: string): Promise<Response> {
  if (!(await knownPacks()).corpus) throw new Error('This installation has no shared paper collection.');
  return apiFetch(address);
}

let tagCatalogCache: { data: TagCatalog; fetchedAt: number } | null = null;

/** Test helper, same pattern as the stores' _reset*ForTests. The catalog
 *  cache is module-level and vitest isolates modules per file, not per test,
 *  so without this one test's successful fetch silently answers the next
 *  test's request and the handler under test never runs. */
export function _resetTagCacheForTests(): void {
  tagCatalogCache = null;
}
const TAG_CACHE_TTL = 120_000; // 2 minutes

export async function fetchTags(): Promise<TagCatalog> {
  if (tagCatalogCache && Date.now() - tagCatalogCache.fetchedAt < TAG_CACHE_TTL) {
    return tagCatalogCache.data;
  }
  const res = await corpusFetch(`${API}/tags`);
  if (!res.ok) throw new Error('Failed to fetch tags');
  const data = await res.json();
  tagCatalogCache = { data, fetchedAt: Date.now() };
  return data;
}

export async function fetchTagPapers(
  kind: string,
  slug: string,
  params?: { offset?: number; limit?: number; sort?: string },
): Promise<TagPapersResponse> {
  const query = new URLSearchParams();
  if (params?.offset) query.set('offset', String(params.offset));
  if (params?.limit) query.set('limit', String(params.limit));
  if (params?.sort) query.set('sort', params.sort);
  const qs = query.toString();
  const res = await corpusFetch(`${API}/tags/${kind}/${slug}/papers${qs ? '?' + qs : ''}`);
  if (!res.ok) throw new Error('Failed to fetch papers');
  return res.json();
}

export async function fetchEmbeddingMap(): Promise<EmbeddingMap> {
  const res = await corpusFetch(`${API}/embedding_map`);
  if (!res.ok) throw new Error('Failed to fetch embedding map');
  // Before the first map is built the server can reply {}. Give the page empty
  // lists so it shows its empty state instead of crashing.
  const data = (await res.json()) ?? {};
  return {
    ...data,
    points: Array.isArray(data.points) ? data.points : [],
    clusters: Array.isArray(data.clusters) ? data.clusters : [],
  };
}

export async function fetchPaperEnriched(doi: string): Promise<Record<string, unknown>> {
  const res = await corpusFetch(appUrl(`/paper/${encodeURIComponent(doi)}/enriched`));
  if (!res.ok) throw new Error('Failed to fetch paper details');
  return res.json();
}

// ── Status ───────────────────────────────────────────────────────────────────

export async function fetchStatus(): Promise<SystemStatus> {
  const res = await apiFetch(`${API}/status`);
  if (!res.ok) throw new Error('Failed to fetch status');
  return res.json();
}

// ── Streaming Chat ───────────────────────────────────────────────────────────

// Backoff schedule for SSE reconnects (P1 #10). Each entry is the delay
// before the corresponding attempt. After the last entry, give up and
// surface an error.
const RECONNECT_BACKOFF_MS = [1000, 2000, 4000, 8000, 16000, 30000];

// localStorage key for the active SSE stream (P1 #10 Phase 3; moved
// from sessionStorage for background turns so the pointer survives a
// closed tab, not just a refresh). Holds {stream_id, conversation_id,
// last_event_id}. It is only a navigation hint — the server's
// `active_stream` on GET /api/chats/{id} is the source of truth, so a
// stale entry costs one conversation load, nothing more. Ephemeral
// chats are deliberately not persisted: nothing exists in chat_store
// to restore, so the resume target would be meaningless.
const ACTIVE_STREAM_KEY = 'munin.active_stream';

export interface ActiveStreamPersist {
  stream_id: string;
  conversation_id: string;
  last_event_id?: string;
}

export function readActiveStream(): ActiveStreamPersist | null {
  try {
    const raw = localStorage.getItem(ACTIVE_STREAM_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && parsed.stream_id && parsed.conversation_id) return parsed;
  } catch { /* fall through */ }
  return null;
}

function writeActiveStream(value: ActiveStreamPersist): void {
  try { localStorage.setItem(ACTIVE_STREAM_KEY, JSON.stringify(value)); } catch { /* ignore */ }
}

export function clearActiveStream(): void {
  try { localStorage.removeItem(ACTIVE_STREAM_KEY); } catch { /* ignore */ }
}

/**
 * Consume a single SSE response body, dispatching events via onEvent.
 * Updates `state.lastEventId` and `state.streamId` from `id:` lines and
 * from the first `conversation` event respectively.
 *
 * Returns:
 *  - "done"  the server emitted a `done` SSE event (stream completed).
 *  - "drop"  the reader ended without a `done` event (connection lost).
 *  - "error" the server returned a body-level error event; treat as terminal.
 */
async function _consumeSSE(
  res: Response,
  state: { streamId?: string; lastEventId?: string; sawDone: boolean },
  onEvent: (event: SSEEvent) => void,
): Promise<'done' | 'drop' | 'error'> {
  const reader = res.body?.getReader();
  if (!reader) return 'drop';

  const decoder = new TextDecoder();
  let buffer = '';
  let currentEvent = '';
  let currentId = '';

  const flush = (line: string) => {
    if (line.startsWith('event: ')) {
      currentEvent = line.slice(7).trim();
    } else if (line.startsWith('id: ')) {
      currentId = line.slice(4).trim();
    } else if (line.startsWith('data: ') && currentEvent) {
      try {
        const data = JSON.parse(line.slice(6));
        // P1 #10: capture stream_id off the first conversation event;
        // capture lastEventId off every event with an id: line. Persist
        // to sessionStorage so a browser refresh can resume.
        if (currentEvent === 'conversation' && data?.stream_id && !state.streamId) {
          state.streamId = data.stream_id;
          // Skip persistence for ephemeral chats (nothing to restore on F5).
          if (!data.ephemeral && data?.id) {
            writeActiveStream({
              stream_id: data.stream_id,
              conversation_id: data.id,
              last_event_id: state.lastEventId,
            });
          }
        }
        if (currentId) {
          state.lastEventId = currentId;
          // Update the persisted last_event_id (best-effort; if the
          // chat was ephemeral, no entry exists and this is a no-op).
          const persisted = readActiveStream();
          if (persisted && persisted.stream_id === state.streamId) {
            writeActiveStream({ ...persisted, last_event_id: currentId });
          }
        }
        if (currentEvent === 'done') {
          state.sawDone = true;
          clearActiveStream();
        }
        if (currentEvent === 'error') {
          noteUserBlocked({ error: data });
          // A server-emitted error is terminal — don't try to resume
          // through a logical failure. Flip sawDone so the consumer
          // returns 'done' (not 'drop') and the caller's reconnect
          // loop exits.
          state.sawDone = true;
          clearActiveStream();
        }
        onEvent({ type: currentEvent, data } as SSEEvent);
      } catch {
        // skip malformed JSON
      }
      currentEvent = '';
      currentId = '';
    } else if (line.trim() === '') {
      currentEvent = '';
      currentId = '';
    }
  };

  while (true) {
    let chunk: ReadableStreamReadResult<Uint8Array>;
    try {
      chunk = await reader.read();
    } catch {
      return 'drop';
    }
    if (chunk.done) {
      return state.sawDone ? 'done' : 'drop';
    }
    buffer += decoder.decode(chunk.value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) flush(line);
  }
}

async function _attemptResume(
  state: { streamId?: string; lastEventId?: string; sawDone: boolean },
  onEvent: (event: SSEEvent) => void,
  signal?: AbortSignal,
): Promise<'done' | 'drop' | 'gone' | 'error'> {
  if (!state.streamId) return 'error';
  const headers: HeadersInit = { 'Accept': 'text/event-stream' };
  if (state.lastEventId) headers['Last-Event-ID'] = state.lastEventId;
  const url = `${API}/chat/completions/resume?stream_id=${encodeURIComponent(state.streamId)}`;
  let res: Response;
  try {
    res = await apiFetch(url, { method: 'GET', headers, signal });
  } catch {
    return 'drop';
  }
  if (await endedBy(res)) return 'drop';
  if (res.status === 410) return 'gone';
  if (!res.ok) return 'error';
  return _consumeSSE(res, state, onEvent);
}

function _sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    if (signal) {
      const onAbort = () => { clearTimeout(t); reject(new DOMException('Aborted', 'AbortError')); };
      if (signal.aborted) onAbort();
      else signal.addEventListener('abort', onAbort, { once: true });
    }
  });
}

/**
 * Ends a stream that no reconnect can bring back, because the user is blocked or
 * signed out. After signing in again the chat attaches to the turn by itself.
 */
function _shutOut(onEvent: (event: SSEEvent) => void): boolean {
  const blocked = blockedMessage();
  if (blocked === null && !isSessionEnded()) return false;
  if (blocked !== null) clearActiveStream();
  onEvent({ type: 'error', data: { message: blocked ?? 'Your session has ended.' } });
  return true;
}

// Of a message that did not get past the host application: it goes back to the composer.
const SESSION_ENDED = { message: 'Your session has ended.', code: 'session_ended' };

export async function streamChat(
  request: ChatRequest,
  onEvent: (event: SSEEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  let res: Response;
  try {
    res = await apiFetch(`${API}/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
      signal,
    });
  } catch (e) {
    // For a blocked user the request ends at the login page (lib/session.ts).
    // The message was not sent, so it is reported like the gateway's refusal.
    if (e instanceof TypeError) await sessionChecked();
    const blocked = blockedMessage();
    if (!accessLost() || signal?.aborted) throw e;
    onEvent({ type: 'error', data: blocked === null ? SESSION_ENDED : { message: blocked, code: 'user_blocked' } });
    return;
  }

  if (await endedBy(res)) {
    onEvent({ type: 'error', data: SESSION_ENDED });
    return;
  }

  if (!res.ok) {
    const err = await res.json().catch(() => ({ error: { message: 'Request failed' } }));
    onEvent({ type: 'error', data: { message: errorMessage(err) || `HTTP ${res.status}`, code: err?.detail?.error?.code ?? err?.error?.code } });
    return;
  }

  const state = { sawDone: false } as { streamId?: string; lastEventId?: string; sawDone: boolean };
  // Union widened so the loop body can reassign from _attemptResume
  // (which adds 'gone' to the possible outcomes). Without the
  // annotation TS narrows to _consumeSSE's return type and the
  // 'gone' / 'error' branches below become unreachable from its POV.
  let outcome: 'done' | 'drop' | 'error' | 'gone' =
    await _consumeSSE(res, state, onEvent);

  // Reconnect loop (P1 #10). A clean `done` ends the loop. Anything
  // else with a known stream_id retries with backoff until the server
  // says 410 (stream gone) or we exhaust the schedule.
  let attempt = 0;
  // The 'error' branch returns inside the loop body, so by the
  // time we re-check the condition outcome can only be 'done' or
  // 'drop'. TS sees this and rejects the redundant `!== 'error'`
  // guard that used to live here.
  while (outcome !== 'done' && state.streamId) {
    if (_shutOut(onEvent)) return;
    if (attempt >= RECONNECT_BACKOFF_MS.length) {
      clearActiveStream();
      onEvent({
        type: 'error',
        data: { message: 'Lost connection and could not resume after several attempts.' },
      });
      return;
    }
    const delay = RECONNECT_BACKOFF_MS[attempt++];
    onEvent({
      type: 'reconnecting',
      data: { attempt, max_attempts: RECONNECT_BACKOFF_MS.length, delay_s: delay / 1000 },
    });
    try {
      await _sleep(delay, signal);
    } catch {
      return;
    }
    if (_shutOut(onEvent)) return;
    outcome = await _attemptResume(state, onEvent, signal);
    if (outcome === 'drop') await sessionChecked();
    if (outcome === 'gone') {
      // A mid-stream 410 used to mean the turn was dead, so this raised a
      // banner. Background turns (a27b4d2) inverted that: grace expiry now
      // PROMOTES the stream, so the turn keeps running server-side and its
      // answer lands in chat_store regardless of whether we reconnect.
      //
      // Observed in production 2026-09-02: three users in six minutes, and
      // in every case the 410 arrived ~59s BEFORE the stream was promoted to
      // background, i.e. while it was still very much alive. The answer
      // persisted every time. The banner was telling users their work was
      // gone while it was being written.
      //
      // Same reaction as resumeChat's 410 path: reload the transcript. The
      // store's stream_gone handler resets streaming state and calls
      // loadConversation, and _attemptedResumes guards the re-attach loop.
      clearActiveStream();
      onEvent({ type: 'stream_gone', data: {} });
      return;
    }
    if (outcome === 'error') {
      // The resume GET came back as a non-2xx, non-410 status (e.g.
      // 500 from a wedged retrieval, 502 through the tunnel). Without
      // this branch the while-loop's `outcome !== 'error'` guard
      // would exit the function silently and the user would see the
      // partial bubble freeze with no banner. Surface a terminal
      // error so the hook can flip into its interrupted-message path.
      clearActiveStream();
      onEvent({
        type: 'error',
        data: { message: blockedMessage() ?? 'Stream resume failed; please retry.' },
      });
      return;
    }
  }
}

// Resume an existing stream after a page reload or a conversation
// (re)open. Returns the same resolution states as streamChat. Unlike
// streamChat's mid-stream reconnect loop (where 'gone' is an error —
// the user is watching a bubble that just died), a 410 here emits the
// synthetic `stream_gone` event: the turn's outcome is already
// persisted server-side, so the right reaction is to reload the
// transcript, not to show a banner.
export async function resumeChat(
  streamId: string,
  lastEventId: string | undefined,
  onEvent: (event: SSEEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const state = {
    streamId,
    lastEventId,
    sawDone: false,
  } as { streamId?: string; lastEventId?: string; sawDone: boolean };
  // Same widening as streamChat: subsequent reassignments narrow
  // to the loop body's reachable cases otherwise.
  let outcome: 'done' | 'drop' | 'error' | 'gone' =
    await _attemptResume(state, onEvent, signal);
  if (outcome === 'gone') {
    clearActiveStream();
    onEvent({ type: 'stream_gone', data: {} });
    return;
  }
  if (outcome === 'error') {
    // First-shot resume on mount hit a non-2xx, non-410 status.
    // Mirror the streamChat fix so the user sees a banner instead of
    // a frozen partial bubble.
    clearActiveStream();
    onEvent({
      type: 'error',
      data: { message: blockedMessage() ?? 'Stream resume failed; please retry.' },
    });
    return;
  }
  // Same backoff schedule as streamChat — a refresh that lands while
  // the server is mid-shutdown can still recover.
  let attempt = 0;
  // The 'error' branch returns inside the loop body, so by the
  // time we re-check the condition outcome can only be 'done' or
  // 'drop'. TS sees this and rejects the redundant `!== 'error'`
  // guard that used to live here.
  while (outcome !== 'done' && state.streamId) {
    if (_shutOut(onEvent)) return;
    if (attempt >= RECONNECT_BACKOFF_MS.length) {
      clearActiveStream();
      onEvent({
        type: 'error',
        data: { message: 'Lost connection and could not resume after several attempts.' },
      });
      return;
    }
    const delay = RECONNECT_BACKOFF_MS[attempt++];
    onEvent({
      type: 'reconnecting',
      data: { attempt, max_attempts: RECONNECT_BACKOFF_MS.length, delay_s: delay / 1000 },
    });
    try { await _sleep(delay, signal); } catch { return; }
    if (_shutOut(onEvent)) return;
    outcome = await _attemptResume(state, onEvent, signal);
    if (outcome === 'drop') await sessionChecked();
    if (outcome === 'gone') {
      clearActiveStream();
      onEvent({ type: 'stream_gone', data: {} });
      return;
    }
    if (outcome === 'error') {
      clearActiveStream();
      onEvent({
        type: 'error',
        data: { message: blockedMessage() ?? 'Stream resume failed; please retry.' },
      });
      return;
    }
  }
}

// Explicitly cancel an in-flight chat completion (background turns).
// Stop must signal the server: closing the SSE connection alone no
// longer cancels anything — the turn would just keep running in the
// background. Best-effort: a failed cancel only means the turn runs
// to completion, which is safe.
export async function cancelChat(streamId: string): Promise<void> {
  try {
    await apiFetch(
      `${API}/chat/completions/${encodeURIComponent(streamId)}/cancel`,
      { method: 'POST' },
    );
  } catch { /* best-effort */ }
}

// ── Memory proposals (P2 #25) ────────────────────────────────────────────────

export async function acceptMemoryProposal(proposalId: string): Promise<void> {
  const res = await apiFetch(
    `${API}/memories/proposed/${encodeURIComponent(proposalId)}/accept`,
    { method: 'POST' },
  );
  if (!res.ok) throw new Error('Failed to accept memory proposal');
}

export async function rejectMemoryProposal(proposalId: string): Promise<void> {
  const res = await apiFetch(
    `${API}/memories/proposed/${encodeURIComponent(proposalId)}/reject`,
    { method: 'POST' },
  );
  if (!res.ok) throw new Error('Failed to reject memory proposal');
}

// ── Plan-mode approval (P2 #24 Phase 2) ──────────────────────────────────────

export async function approvePlan(
  conversationId: string,
  mode: 'each' | 'auto' = 'each',
): Promise<void> {
  const res = await apiFetch(
    `${API}/chats/${encodeURIComponent(conversationId)}/plan/approve`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    },
  );
  if (!res.ok) throw new Error(`Failed to approve plan (${res.status})`);
}

export async function rejectPlan(conversationId: string): Promise<void> {
  const res = await apiFetch(
    `${API}/chats/${encodeURIComponent(conversationId)}/plan/reject`,
    { method: 'POST' },
  );
  if (!res.ok) throw new Error(`Failed to reject plan (${res.status})`);
}

export async function editPlan(
  conversationId: string,
  items: Array<{ id?: string; title: string; status?: string; notes?: string | null }>,
  mode: 'each' | 'auto' = 'each',
): Promise<void> {
  const res = await apiFetch(
    `${API}/chats/${encodeURIComponent(conversationId)}/plan`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items, mode }),
    },
  );
  if (!res.ok) throw new Error(`Failed to edit plan (${res.status})`);
}

// ── Actions: calls the user approves one by one ──────────────────────────────

/** A refused action request; `code` is the server's, empty when it gave none. */
export class ActionError extends Error {
  code: string;
  constructor(message: string, code = '') {
    super(message);
    this.name = 'ActionError';
    this.code = code;
  }
}

async function actionRequest(conversationId: string, path: string, init?: RequestInit): Promise<ActionList> {
  const res = await apiFetch(`${API}/chats/${encodeURIComponent(conversationId)}/actions${path}`, init);
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    throw new ActionError(errorMessage(body) || `Request failed (${res.status})`, body?.detail?.error?.code ?? '');
  }
  return body;
}

export function fetchActions(conversationId: string): Promise<ActionList> {
  return actionRequest(conversationId, '');
}

export function approveAction(conversationId: string, actionId: string): Promise<ActionList> {
  return actionRequest(conversationId, `/${encodeURIComponent(actionId)}/approve`, { method: 'POST' });
}

export function rejectAction(conversationId: string, actionId: string): Promise<ActionList> {
  return actionRequest(conversationId, `/${encodeURIComponent(actionId)}/reject`, { method: 'POST' });
}

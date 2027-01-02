/**
 * Chat store (P2 #26 Migration commit 1).
 *
 * Module-scoped Zustand store that owns every reactive slice the
 * chat domain needs: messages, streaming state, conversation
 * identity, errors, and artifact summaries. Replaces the seven
 * useState calls + two useRef cells previously held in
 * `hooks/useChat.ts`.
 *
 * The store EXPORT is `useChatStore`. Consumers (App.tsx, the
 * useChat.test.ts + useChat.error.test.ts suites) subscribe to
 * individual slices via the selector form
 * `useChatStore(s => s.X)`. Per-field selectors mean a token-
 * stream update (state.streaming.content += chunk) only re-renders
 * components subscribed to that exact slice, not every component
 * that destructured the whole tuple.
 *
 * The transitional `useChat()` wrapper that existed through
 * commits 1-3 of this migration is gone. Mount-time lifecycle
 * effects (the P1 #10 SSE resume) live in `hooks/useChatLifecycle.ts`
 * because Zustand stores can't host React effects.
 *
 * Why module-scoped over per-instance: components in distant
 * subtrees (PlanCard inside MessageBubble; ChatInput at the
 * footer; ArtifactPanel in a side drawer) all need to coordinate
 * on the same chat state. With React's per-instance useState
 * that required prop-drilling through every intermediate
 * component. A shared store is the explicit solution.
 *
 * Test isolation: tests that mutate the store must call
 * `_resetChatStoreForTests()` in their setup (one line per file
 * — see useChat.test.ts beforeEach). Without it, state from
 * test N would leak into test N+1.
 */

import { create } from 'zustand';
import { immer } from 'zustand/middleware/immer';

import {
  ActionError,
  approveAction,
  cancelChat,
  fetchActions,
  fetchArtifacts,
  fetchChat,
  readActiveStream,
  rejectAction,
  resumeChat,
  streamChat,
} from '../lib/api';
import type {
  Action,
  ActionList,
  ArtifactCreatedEvent,
  ArtifactSummary,
  ArtifactUpdatedEvent,
  Clarification,
  CompactBoundary,
  Conversation,
  MemoryProposal,
  Message,
  MessageContent,
  Plan,
  RagContext,
  SSEEvent,
  TagChip,
  ToolCall,
} from '../lib/types';
import { PRODUCT } from '../lib/product';


// ── Streaming state shape ──────────────────────────────────────────

interface RetryingState {
  attempt: number;
  maxAttempts: number;
  reason: string;
}

interface ReconnectingState {
  attempt: number;
  maxAttempts: number;
}

export interface StreamingState {
  content: string;
  thinking: string;
  toolCalls: ToolCall[];
  ragContext: RagContext | null;
  clarification: Clarification | null;
  // Profile the per-turn router selected for the in-flight stream
  // ("chat" / "code" / "research"). Set on the `routing` SSE event,
  // reset to null when a new turn starts. Drives the routed-profile
  // chip on the streaming assistant bubble.
  routedProfile: string | null;
  phase: 'idle' | 'thinking' | 'tool_call' | 'generating' | 'done' | 'error';
  // Set when the backend emits a `retrying` SSE because a vLLM call
  // hit a transient error (5xx / 429 / pre-first-byte drop). Cleared
  // as soon as any other event arrives (the call succeeded) or the
  // stream finishes.
  retrying: RetryingState | null;
  // Set by the SSE consumer when the connection drops and a
  // Last-Event-ID resume is being attempted (P1 #10). Cleared once
  // any event lands on the resumed connection.
  reconnecting: ReconnectingState | null;
  // Server-assigned id of the in-flight SSE stream, latched off the
  // `conversation` event. Lets Stop hit the explicit cancel endpoint
  // (background turns) — closing the connection alone no longer
  // cancels the turn.
  streamId: string | null;
}

export const INITIAL_STREAMING: StreamingState = {
  content: '',
  thinking: '',
  toolCalls: [],
  ragContext: null,
  clarification: null,
  routedProfile: null,
  phase: 'idle',
  retrying: null,
  reconnecting: null,
  streamId: null,
};


/**
 * Target rate (characters per second) at which the final assistant
 * answer is revealed in the UI.
 *
 * The local vLLM emits at 100+ tokens/sec, and it often packs several
 * tokens into one stream chunk, so flushing whole chunks dumps the
 * reply in a burst that's hard to read. The pacer in `sendMessage`
 * buffers incoming text and reveals it at a steady CHARACTER rate
 * (independent of vLLM's chunk sizes) so the user sees an even
 * typewriter while the network stream continues at full speed (the GPU
 * slot is released as soon as vLLM finishes, regardless of what the
 * user has seen). When the model generates slower than this rate the
 * pacer never throttles — it is a ceiling, not a forced speed.
 *
 * ~260 cps (~65 tok/s) reads as slightly-but-noticeably faster than
 * Claude. Set to `Infinity` in tests via `_resetChatStoreForTests` so
 * synchronous assertions on `streaming.content` see the full text
 * immediately. Only affects the 'token' event (final user-facing
 * content); 'thinking', tool events, and nested-agent streams are
 * unaffected because they have their own event types and are never
 * rate-limited.
 */
export const DEFAULT_CHARS_PER_SEC = 260;

// Repaint cadence of the pacer. Fixed at 60 Hz for smoothness; each
// tick reveals DEFAULT_CHARS_PER_SEC / PACER_REPAINT_HZ characters
// (with a fractional carry so the exact rate is hit).
const PACER_REPAINT_HZ = 60;


// ── Store shape ────────────────────────────────────────────────────

interface ChatState {
  // Reactive slices
  messages: Message[];
  conversationId: string | null;
  conversationPersona: string | null;
  // The open chat's title, for the phone header; null for a new or untitled chat.
  conversationTitle: string | null;
  streaming: StreamingState;
  error: string | null;
  // Whether `error` is about a chat that could not be read, not about a reply.
  loadFailed: boolean;
  artifacts: ArtifactSummary[];
  lastArtifactEvent: ArtifactCreatedEvent | ArtifactUpdatedEvent | null;
  // The open chat's calls that needed the user's approval, decided or not.
  actions: Action[];
  // An approved action runs, or the chat still has to be read again after it.
  // The server takes no message for the chat meanwhile.
  actionsPoll: boolean;
  // The action whose Approve or Reject request is under way.
  decidingAction: string | null;
  // A message the server refused before it was stored; the composer takes it back.
  unsent: MessageContent | null;
  /**
   * Per-store throttle target (characters/sec) for revealing the
   * final answer. See `DEFAULT_CHARS_PER_SEC`. Tests set this to
   * `Infinity` to bypass the pacer and keep synchronous assertions
   * working.
   */
  charsPerSec: number;

  // Actions
  setArtifacts: (next: ArtifactSummary[]) => void;
  // `refresh` reads the open chat again in the background: the result is
  // dropped if the user has moved on to another chat or a turn streams.
  loadConversation: (id: string, opts?: { refresh?: boolean }) => Promise<Conversation | null>;
  applyActionList: (conversationId: string, list: ActionList) => void;
  /** Approve or reject one action. Resolves to what to tell the user when it
   *  did not work and the action still waits, else null. */
  decideAction: (conversationId: string, actionId: string, decision: 'approve' | 'reject') => Promise<string | null>;
  clearConversation: () => void;
  sendMessage: (
    content: string,
    persona: string,
    ephemeral?: boolean,
    multimodalContent?: MessageContent,
    projectId?: string,
    tags?: TagChip[],
    // P1 #10 Phase 3: when set, skip the optimistic user message +
    // POST and resume an existing stream via Last-Event-ID. The
    // content/persona/etc args are ignored on the resume path; the
    // entire event handler downstream is identical.
    resumeOpts?: { streamId: string; lastEventId?: string },
    // Retry and Edit: the saved user message this one takes the place of.
    // It and everything after it go, here and on the server (replace_from).
    replaceFrom?: string,
    // Call mode: send the turn with voice: true, and hand every stream event
    // to `onEvent` as well (the call speaks the answer as it streams).
    voiceTurn?: { onEvent?: (event: SSEEvent) => void },
  ) => Promise<void>;
  stopGenerating: () => void;
  dismissMemoryProposal: (proposalId: string) => void;
}


// Ids of messages the server has not named yet. lib/resend.ts knows them by their
// beginning. With a number, because two can be made in the same millisecond, and
// then the second answer took the place of the first.
let _standIns = 0;
const standInId = (kind: 'temp' | 'msg'): string => `${kind}-${Date.now()}-${++_standIns}`;

// Module-level abort handle. Not part of reactive state (it's a
// mutable resource, not data), but tied to the store's lifetime
// (which equals the app's lifetime since the store is module-
// scoped). Each new sendMessage replaces it; stopGenerating aborts
// via this handle.
let _abortController: AbortController | null = null;

// Background turns: stream ids this session has already tried to
// re-attach to via loadConversation's auto-resume. Guards against a
// loop where a truncated-but-live stream 410s on resume, stream_gone
// reloads the conversation, and the reload sees the same
// `active_stream` again.
const _attemptedResumes = new Set<string>();


/**
 * Clone the turn-scoped toolCalls accumulator before handing it
 * to immer.
 *
 * Why: immer auto-freezes every value that lands in store state.
 * The handleEvent function holds a LOCAL `toolCalls: ToolCall[]`
 * accumulator and mutates it in place (`tc.result = ...` on
 * tool_result). If we passed the live references into immer via
 * `state.streaming.toolCalls = toolCalls`, immer would freeze our
 * accumulator and subsequent in-place mutations would silently
 * fail. The fix is to snapshot the array and each call before
 * each set() so immer's copy is independent of the live
 * accumulator.
 *
 * Identified via useChat.test.ts "populates streaming.toolCalls
 * from tool_call and tool_result events" — the test sequence was
 * tool_call → tool_result → token → done, and `tool_result` set
 * tc.result on a frozen reference so the final assistant message
 * had `tool_calls[0].result === undefined`.
 */
function _snapshotToolCalls(tcs: ToolCall[]): ToolCall[] {
  return tcs.map(t => ({ ...t }));
}


// ── Actions waiting for approval ───────────────────────────────────

// Counts every change to the action list. A GET that was sent before the last
// change is out of date when it arrives, and is asked for again.
let _actionsEpoch = 0;
let _pollTimer: ReturnType<typeof setTimeout> | null = null;

function _isStreaming(): boolean {
  const { phase } = useChatStore.getState().streaming;
  return phase === 'thinking' || phase === 'tool_call' || phase === 'generating';
}

function _stopActionPolling(): void {
  if (_pollTimer !== null) clearTimeout(_pollTimer);
  _pollTimer = null;
}

/** Ask for the chat's actions until the server says nothing runs any more. */
function _pollActions(cid: string): void {
  _stopActionPolling();
  const started = Date.now();
  const next = (ms: number) => {
    const timer = setTimeout(async () => {
      await _refreshActions(cid);
      // Unless the poll ended, or another chat's took its place, meanwhile.
      if (_pollTimer === timer) next(Date.now() - started > 30_000 ? 5000 : 2000);
    }, ms);
    _pollTimer = timer;
  };
  next(1000);
}

async function _refreshActions(cid: string): Promise<void> {
  try {
    let epoch: number;
    let list: ActionList;
    do {
      epoch = _actionsEpoch;
      list = await fetchActions(cid);
    } while (epoch !== _actionsEpoch && useChatStore.getState().conversationId === cid);
    useChatStore.getState().applyActionList(cid, list);
  } catch (e) {
    // The chat is gone, so there is nothing to wait for. After any other
    // failure a running poll asks again.
    const store = useChatStore;
    if (e instanceof ActionError && e.code === 'not_found' && store.getState().conversationId === cid) {
      _stopActionPolling();
      store.setState({ actionsPoll: false });
    }
  }
}

/** Read the chat again after an action: the server may have added the result
 *  and started a turn, which loadConversation attaches to. */
async function _reloadAfterAction(cid: string): Promise<void> {
  const store = useChatStore;
  if (!_isStreaming()) {
    // Stop leaves the phase at 'done', where loadConversation would not attach.
    store.setState({ streaming: INITIAL_STREAMING });
    await store.getState().loadConversation(cid, { refresh: true });
  }
  if (store.getState().conversationId !== cid) return;
  // Set by the load when another action already runs; then the poll goes on.
  if (_pollTimer === null) store.setState({ actionsPoll: false });
  try {
    const res = await fetchArtifacts(cid);
    if (store.getState().conversationId === cid) store.getState().setArtifacts(res.artifacts);
  } catch { /* the list stays as it was */ }
}


// ── Store implementation ───────────────────────────────────────────

export const useChatStore = create<ChatState>()(
  immer((set, get) => ({
    messages: [],
    conversationId: null,
    conversationPersona: null,
    conversationTitle: null,
    streaming: INITIAL_STREAMING,
    error: null,
    loadFailed: false,
    artifacts: [],
    lastArtifactEvent: null,
    actions: [],
    actionsPoll: false,
    decidingAction: null,
    unsent: null,
    charsPerSec: DEFAULT_CHARS_PER_SEC,

    setArtifacts: (next) =>
      set(state => {
        state.artifacts = next;
      }),

    applyActionList: (cid, list) => {
      if (get().conversationId !== cid) return;
      _actionsEpoch++;
      const ended = get().actionsPoll && !list.poll;
      set(state => {
        state.actions = list.actions;
        // Once it ended, this stays on until the chat has been read again.
        if (list.poll) state.actionsPoll = true;
      });
      if (list.poll) {
        if (_pollTimer === null) _pollActions(cid);
      } else if (ended && _pollTimer !== null) {
        _stopActionPolling();
        void _reloadAfterAction(cid);
      }
    },

    decideAction: async (cid, actionId, decision) => {
      // A second click, or one on another card, while a request is under way.
      if (get().decidingAction !== null) return null;
      set(state => { state.decidingAction = actionId; });
      try {
        const list = await (decision === 'approve' ? approveAction : rejectAction)(cid, actionId);
        get().applyActionList(cid, list);
        if (!list.poll && get().conversationId === cid) await _reloadAfterAction(cid);
        return null;
      } catch (e) {
        // The card may be out of date, or the request arrived and only its
        // answer was lost: the server's list says which.
        await _refreshActions(cid);
        const waits = get().actions.some(a => a.id === actionId && a.status === 'pending');
        if (!waits) {
          if (get().conversationId === cid && !get().actionsPoll) await _reloadAfterAction(cid);
          return null;
        }
        if (e instanceof ActionError && e.code === 'action_running' && !get().actionsPoll) {
          // It ended before the list was asked for, so no poll will notice.
          await _reloadAfterAction(cid);
          return 'Another action was still running. It has finished, so you can try again.';
        }
        return e instanceof ActionError ? e.message : `Could not reach ${PRODUCT}. Try again.`;
      } finally {
        set(state => {
          if (state.decidingAction === actionId) state.decidingAction = null;
        });
      }
    },

    loadConversation: async (id: string, opts) => {
      const epoch = _actionsEpoch;
      // Whether what comes back is about a chat the user has left meanwhile.
      const outdated = () => !!opts?.refresh && (get().conversationId !== id || _isStreaming());
      set(state => {
        state.error = null;
        state.loadFailed = false;
      });
      try {
        const chat = await fetchChat(id);
        if (outdated()) return null;
        // P2 #24 Phase 1: backend embeds the current plan under
        // `chat.plan` (null if no plan). Attach the snapshot to
        // the most recent assistant message whose tool_calls
        // touched the plan, so the inline PlanCard re-renders
        // above the right bubble. Fallback to the last assistant
        // message if no tool_calls match (defensive: shouldn't
        // happen if a plan row exists, but keeps the UX robust).
        const messagesIn = chat.messages as Message[];
        const planRow = (chat as { plan?: Plan | null }).plan ?? null;
        if (planRow) {
          const PLAN_TOOL_NAMES = new Set(['set_plan', 'update_plan_item']);
          let attachedAt = -1;
          for (let i = messagesIn.length - 1; i >= 0; i--) {
            const m = messagesIn[i];
            if (m.role !== 'assistant' || !m.tool_calls) continue;
            if (m.tool_calls.some(tc => PLAN_TOOL_NAMES.has(tc.name))) {
              messagesIn[i] = { ...m, plan_snapshot: planRow };
              attachedAt = i;
              break;
            }
          }
          if (attachedAt === -1) {
            for (let i = messagesIn.length - 1; i >= 0; i--) {
              if (messagesIn[i].role === 'assistant') {
                messagesIn[i] = { ...messagesIn[i], plan_snapshot: planRow };
                break;
              }
            }
          }
        }
        const switched = get().conversationId !== chat.id;
        // The list changed while this was on its way: what is there is newer.
        const takeActions = switched || epoch === _actionsEpoch;
        set(state => {
          state.messages = messagesIn;
          state.conversationId = chat.id;
          state.conversationPersona = chat.persona || null;
          state.conversationTitle = chat.title || null;
          if (switched) state.decidingAction = null;
          if (takeActions) {
            state.actions = chat.actions ?? [];
            state.actionsPoll = !!chat.actions_poll;
          }
        });
        if (takeActions) {
          _actionsEpoch++;
          if (chat.actions_poll) _pollActions(chat.id);
          else _stopActionPolling();
        }
        // Background turns: the server says a stream is still
        // generating for this conversation — re-attach and watch it
        // live. lastEventId is deliberately omitted: the transcript
        // above only holds persisted turns, so the in-flight bubble
        // must reconstruct from a full replay (seq 0), not from
        // wherever some earlier tab left off. Skipped when another
        // stream is already being consumed (the streaming slice is
        // global — one live turn at a time) and for streams we
        // already tried (see _attemptedResumes).
        const active = chat.active_stream;
        if (
          active &&
          !active.done &&
          !_attemptedResumes.has(active.stream_id) &&
          get().streaming.phase === 'idle'
        ) {
          _attemptedResumes.add(active.stream_id);
          void get().sendMessage(
            '', chat.persona || 'munin', false,
            undefined, undefined, undefined,
            { streamId: active.stream_id },
          );
        }
        return chat;
      } catch (e) {
        if (outdated()) return null;
        set(state => {
          state.error = opts?.refresh
            ? 'The chat could not be updated. Reload the page to see what is new.'
            : e instanceof Error ? e.message : 'Failed to load conversation';
          state.loadFailed = !opts?.refresh;
        });
        return null;
      }
    },

    clearConversation: () => {
      _stopActionPolling();
      _actionsEpoch++;
      set(state => {
        state.actions = [];
        state.actionsPoll = false;
        state.decidingAction = null;
        state.messages = [];
        state.conversationId = null;
        state.conversationPersona = null;
        state.conversationTitle = null;
        state.streaming = INITIAL_STREAMING;
        state.error = null;
        state.loadFailed = false;
        state.artifacts = [];
        state.lastArtifactEvent = null;
      });
    },

    sendMessage: async (
      content,
      persona,
      ephemeral,
      multimodalContent,
      projectId,
      tags,
      resumeOpts,
      replaceFrom,
      voiceTurn,
    ) => {
      set(state => {
        state.error = null;
        state.loadFailed = false;
      });

      // The stand-in id of this turn's user message, swapped for the saved
      // one when `done` brings it.
      let sentUserId: string | null = null;
      // What a Retry or Edit takes away, to put back if the server refuses it.
      let replaced: Message[] = [];
      if (!resumeOpts) {
        if (replaceFrom) {
          const at = get().messages.findIndex(m => m.id === replaceFrom);
          if (at >= 0) {
            replaced = get().messages.slice(at);
            set(state => { state.messages.splice(at); });
          }
        }
        const userMessage: Message = {
          id: standInId('temp'),
          role: 'user',
          content,
          // Persona this turn is addressed to ("munin"). The per-turn
          // router decides the actual profile, which lands on the
          // assistant message via the `routing` SSE event.
          persona,
          created_at: new Date().toISOString(),
        };
        sentUserId = userMessage.id;
        set(state => {
          state.messages.push(userMessage);
        });
      }
      set(state => {
        state.streaming = { ...INITIAL_STREAMING, phase: 'thinking' };
      });

      const abort = new AbortController();
      _abortController = abort;

      // Turn-scoped accumulators. These are local to this call so
      // a re-entrant sendMessage (impossible in practice but
      // defensive) wouldn't cross-contaminate.
      const toolCalls: ToolCall[] = [];
      // Per-turn router decision. Latched on the `routing` SSE event and
      // attached to the assistant message as its `persona` (routed
      // profile) so the chip renders identically live and after reload.
      let routedProfile: string | null = null;
      // P2 #25: memory proposals fire from a `stop` hook AFTER the
      // `done` event in most paths, so we collect them in a turn-
      // scoped accumulator and attach to the most recent assistant
      // message when each one lands.
      const memoryProposals: MemoryProposal[] = [];
      // P2 #22: compact_boundary fires once per turn (or not at
      // all) when the backend used a summary. Latched on the
      // assistant bubble so a transcript reload still shows the
      // divider.
      let compactBoundary: CompactBoundary | null = null;
      // The server's corrected answer (citation check, audit warnings):
      // replaces the streamed text on `done` so the bubble matches the
      // saved message without a reload.
      let revisedContent: string | null = null;
      // P2 #24 Phase 1: plan_updated fires zero or more times per
      // turn (once per set_plan or update_plan_item call). We
      // latch the LATEST plan and attach it to the assistant
      // message that closes the turn — that's the bubble the
      // PlanCard renders above.
      let planSnapshot: Plan | null = null;
      // The chat this turn belongs to, for its actions.
      let turnChatId: string | null = ephemeral ? null : get().conversationId;
      // The user's message withdrew the actions that still waited.
      const refreshWithdrawn = () => {
        if (resumeOpts || !turnChatId) return;
        if (get().actions.some(a => a.status === 'pending')) void _refreshActions(turnChatId);
      };
      let thinkingText = '';
      let contentText = '';
      // All of the turn's text, narration put back in front of the answer,
      // for the cases where the server keeps it in the message (interrupted
      // turns, a thin final answer, older servers). Clears step_text.
      const takeAllText = (): string => {
        const all = toolCalls.map(t => t.step_text ?? '').join('') + contentText;
        for (const t of toolCalls) delete t.step_text;
        return all;
      };
      let ragCtx: RagContext | null = null;
      let clarification: Clarification | null = null;

      // Answer pacer (DEFAULT_CHARS_PER_SEC). Buffers 'token' text and
      // reveals it at a steady CHARACTER rate so the typewriter is even
      // regardless of how many tokens vLLM packs per stream chunk. The
      // network read and `contentText` accumulator are NOT paced — vLLM
      // finishes at full speed and the GPU slot is released as soon as
      // `done` arrives, even if the user is still watching characters
      // land. When the pacer is still draining at the time `done`
      // arrives, the assistant Message push is deferred until the
      // buffer is empty so the bubble doesn't snap to the full text
      // mid-typewriter.
      //
      // `sendMessage` awaits `pacerDrained` before returning so the
      // post-drain processDoneInline (or an explicit stop) is the last
      // action — without this the finally block would clearTimeout
      // before the deferred 'done' got a chance to run.
      const charsPerSec = get().charsPerSec;
      const pacerEnabled = Number.isFinite(charsPerSec) && charsPerSec > 0;
      const pacerTickMs = pacerEnabled ? 1000 / PACER_REPAINT_HZ : 0;
      const nowMs = (): number =>
        typeof performance !== 'undefined' ? performance.now() : Date.now();
      // Unrevealed buffered text + fractional-character carry.
      let pendingText = '';
      let charCarry = 0;
      let displayedContent = '';
      let pacerTimer: ReturnType<typeof setTimeout> | null = null;
      let nextEmitAt = 0;
      // Timestamp of the last drain tick, or null when the pacer is
      // idle (buffer empty, nothing armed). The reveal is measured
      // against ELAPSED TIME, not tick count. Browsers clamp
      // setTimeout in a hidden tab to >= 1000ms, and to roughly once a
      // minute once it has been hidden five minutes, so a per-tick
      // reveal collapses to a 60th of its rate (or far less) the
      // moment the user switches tabs, while the SSE body keeps
      // arriving at full speed. That read as generation stopping and
      // only resuming on return. Measuring elapsed time makes a late
      // tick reveal exactly the backlog the wall clock earned, so the
      // typewriter stays true whether or not anyone is watching it.
      let lastEmitAt: number | null = null;
      // Detaches the visibilitychange listener; null once detached.
      let detachVisibility: (() => void) | null = null;
      let pendingDoneEvent: SSEEvent | null = null;
      let pacerStopped = false;
      let pacerDrainedResolve: (() => void) | null = null;
      const pacerDrained: Promise<void> = pacerEnabled
        ? new Promise(resolve => {
            pacerDrainedResolve = resolve;
          })
        : Promise.resolve();
      const resolvePacerDrained = (): void => {
        if (pacerDrainedResolve !== null) {
          const r = pacerDrainedResolve;
          pacerDrainedResolve = null;
          r();
        }
      };

      const stopPacer = (): void => {
        pacerStopped = true;
        if (pacerTimer !== null) {
          clearTimeout(pacerTimer);
          pacerTimer = null;
        }
        lastEmitAt = null;
        detachVisibility?.();
        detachVisibility = null;
        resolvePacerDrained();
      };

      const processDoneInline = (event: SSEEvent): void => {
        if (event.type !== 'done') return;
        // The saved ids of this turn's two messages, so a later Retry or
        // Edit can name them. Absent on ephemeral chats and older servers.
        const savedIds = (event.data.message_ids ?? {}) as { user?: string; assistant?: string };
        // The server kept all of the turn's text in the message (a thin final
        // answer, an older server): put the narration back the same way, so
        // the bubble matches what a reload shows.
        const finalContent = event.data.narration_in_log === true ? contentText : takeAllText();
        if (event.data.finish_reason === 'action_approval') {
          // The server sent the last step's text again as the answer; it kept
          // it only there.
          const step = toolCalls.findLast(t => t.step_text?.trim());
          if (step && contentText.startsWith(step.step_text!.trim())) delete step.step_text;
        }
        const assistantMessage: Message = {
          id: savedIds.assistant ?? standInId('msg'),
          role: 'assistant',
          content: revisedContent ?? finalContent,
          thinking: thinkingText || null,
          tool_calls:
            toolCalls.length > 0 ? _snapshotToolCalls(toolCalls) : null,
          rag_context: ragCtx,
          clarification: clarification,
          memory_proposals:
            memoryProposals.length > 0 ? [...memoryProposals] : null,
          compact_boundary: compactBoundary,
          plan_snapshot: planSnapshot,
          // Routed profile for this turn ("chat" / "code" / "research"),
          // as decided by the per-turn router. Stored on `persona` so the
          // routed-profile chip renders identically live and after reload.
          // Falls back to the persona the turn was sent under.
          persona: routedProfile ?? persona,
          // Budget-cap turns finish with terminal_reason "max_turns" even
          // though finish_reason is "stop"; flag the bubble so the UI can
          // offer a Continue button instead of leaving the user to guess
          // whether the model stopped on purpose (rpt_20260702).
          paused_at_budget: event.data.terminal_reason === 'max_turns',
          created_at: new Date().toISOString(),
        };
        set(state => {
          if (savedIds.user && sentUserId) {
            const sent = state.messages.find(m => m.id === sentUserId);
            if (sent) sent.id = savedIds.user;
          }
          // The chat may have been read after the answer was saved but before
          // its stream ended; then the answer is there already.
          const saved = state.messages.findIndex(m => m.id === assistantMessage.id);
          if (saved >= 0) state.messages[saved] = assistantMessage;
          else state.messages.push(assistantMessage);
          state.streaming = INITIAL_STREAMING;
        });
      };

      const drainPacer = (): void => {
        pacerTimer = null;
        if (pacerStopped) {
          resolvePacerDrained();
          return;
        }
        const now = nowMs();
        const elapsedMs = lastEmitAt === null ? 0 : now - lastEmitAt;
        lastEmitAt = now;
        if (pendingText.length > 0) {
          charCarry += (charsPerSec * elapsedMs) / 1000;
          const n = Math.min(Math.floor(charCarry), pendingText.length);
          if (n > 0) {
            displayedContent += pendingText.slice(0, n);
            pendingText = pendingText.slice(n);
            charCarry -= n;
            set(state => {
              state.streaming.content = displayedContent;
              state.streaming.phase = 'generating';
            });
          }
        }
        if (pendingText.length > 0) {
          schedulePacer();
          return;
        }
        // Buffer drained: drop the fractional carry AND the elapsed
        // clock so a later pause (a long tool call, say) can't bank a
        // burst of characters when text resumes. `schedulePacer`
        // restarts the clock when it arms again from idle.
        charCarry = 0;
        lastEmitAt = null;
        if (pendingDoneEvent !== null) {
          const evt = pendingDoneEvent;
          pendingDoneEvent = null;
          processDoneInline(evt);
          resolvePacerDrained();
          return;
        }
        // Queue empty, no done pending. The pacer naturally pauses
        // and the 'token' case will re-schedule when more arrive.
        // We do NOT resolve pacerDrained here — sendMessage's finally
        // is the gatekeeper and resolves it via stopPacer if nothing
        // more arrives.
      };

      const schedulePacer = (): void => {
        if (pacerTimer !== null || pacerStopped) return;
        const now = nowMs();
        // Arming from idle: start the elapsed clock here so the first
        // tick measures from the arm and not from a stale timestamp.
        if (lastEmitAt === null) lastEmitAt = now;
        const delay = Math.max(0, nextEmitAt - now);
        nextEmitAt = now + delay + pacerTickMs;
        pacerTimer = setTimeout(drainPacer, delay);
      };

      const handleEvent = (event: SSEEvent) => {
        voiceTurn?.onEvent?.(event);
        // Any event other than `retrying` itself means the backend
        // has resumed forward progress — clear the indicator.
        if (event.type !== 'retrying') {
          set(state => {
            if (state.streaming.retrying) state.streaming.retrying = null;
          });
        }
        // Same pattern for the SSE-level reconnect indicator
        // (P1 #10): any other event means a fresh connection is
        // delivering data.
        if (event.type !== 'reconnecting') {
          set(state => {
            if (state.streaming.reconnecting) state.streaming.reconnecting = null;
          });
        }
        switch (event.type) {
          case 'conversation':
            // May fire twice: first with null title, second with
            // generated title. Skip for ephemeral chats — don't
            // track the synthetic ID. The stream_id is latched for
            // every chat (ephemeral included) so Stop can hit the
            // explicit cancel endpoint.
            set(state => {
              if (!ephemeral && !state.conversationId) {
                state.conversationId = event.data.id;
              }
              // The second event of a new chat carries its generated title.
              if (!ephemeral && event.data.title && state.conversationId === event.data.id) {
                state.conversationTitle = event.data.title;
              }
              if (event.data.stream_id) {
                state.streaming.streamId = event.data.stream_id;
              }
            });
            if (!ephemeral) turnChatId = event.data.id;
            refreshWithdrawn();
            break;
          case 'rag_context':
            ragCtx = event.data;
            set(state => {
              state.streaming.ragContext = event.data;
            });
            break;
          case 'thinking':
            thinkingText += event.data.content;
            set(state => {
              state.streaming.thinking = thinkingText;
              state.streaming.phase = 'thinking';
            });
            break;
          case 'token':
            contentText += event.data.content;
            if (pacerEnabled) {
              pendingText += event.data.content;
              schedulePacer();
            } else {
              displayedContent = contentText;
              set(state => {
                state.streaming.content = contentText;
                state.streaming.phase = 'generating';
              });
            }
            break;
          case 'tool_call': {
            // The text so far was written before this step's tool calls: it
            // is narration, not the answer. Move it into the work log on the
            // step's first call, so the live view matches the saved message
            // (TURN-RESULTS-PLAN.md). Includes text the pacer has not shown.
            const stepText = contentText;
            const call: ToolCall = {
              id: event.data.id,
              name: event.data.name,
              arguments: event.data.arguments,
            };
            if (stepText.trim()) call.step_text = stepText;
            toolCalls.push(call);
            contentText = '';
            displayedContent = '';
            pendingText = '';
            charCarry = 0;
            set(state => {
              state.streaming.toolCalls = _snapshotToolCalls(toolCalls);
              state.streaming.phase = 'tool_call';
              state.streaming.content = '';
            });
            break;
          }
          case 'artifact_superseded': {
            // A later call replaced this result: it leaves the inline
            // results and shows in the log as an earlier attempt.
            const owner = toolCalls.find(t => t.id === event.data.tool_call_id);
            if (owner) {
              owner.superseded_by = { ...(owner.superseded_by ?? {}), [event.data.artifact_id]: event.data.superseded_by };
            }
            set(state => {
              state.streaming.toolCalls = _snapshotToolCalls(toolCalls);
            });
            break;
          }
          case 'tool_result': {
            const tc = toolCalls.find(t => t.id === event.data.id);
            if (tc) {
              tc.result = event.data.result;
              tc.duration_ms = event.data.duration_ms;
            }
            set(state => {
              state.streaming.toolCalls = _snapshotToolCalls(toolCalls);
            });
            break;
          }
          case 'clarification':
            // Discard any in-progress prose — the backend retried
            // with forced tool_choice after detecting a prose
            // clarification, so the streamed tokens are stale.
            // Same logic applies to anything sitting in the pacer
            // queue: drop it, since it's stale prose the user
            // shouldn't see.
            contentText = '';
            displayedContent = '';
            pendingText = '';
            charCarry = 0;
            lastEmitAt = null;
            clarification = event.data;
            set(state => {
              state.streaming.content = '';
              state.streaming.clarification = event.data;
            });
            break;
          case 'artifact_created':
            set(state => {
              const exists = state.artifacts.find(a => a.id === event.data.id);
              if (exists) return;
              state.artifacts.unshift({
                id: event.data.id,
                title: event.data.title,
                content_type: event.data.content_type,
                language: event.data.language,
                latest_version: event.data.version,
                word_count: 0,
                byte_size: event.data.size_bytes || 0,
                source: event.data.source,
                filename: event.data.filename,
                size_bytes: event.data.size_bytes,
                external_url: event.data.external_url,
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString(),
              });
              state.lastArtifactEvent = event.data;
            });
            break;
          case 'artifact_updated':
            set(state => {
              for (const a of state.artifacts) {
                if (a.id === event.data.id) {
                  a.title = event.data.title;
                  a.latest_version = event.data.version;
                  a.updated_at = new Date().toISOString();
                }
              }
              state.lastArtifactEvent = event.data;
            });
            break;
          case 'routing':
            // Per-turn router picked an internal profile
            // ("chat" / "code" / "research") for this turn. Latch it
            // so the assistant message carries it as its routed
            // profile, and expose it on the streaming state to drive
            // the in-progress routed-profile chip.
            routedProfile = event.data.profile;
            set(state => {
              state.streaming.routedProfile = event.data.profile;
            });
            break;
          case 'retrying':
            // A vLLM call hit a transient error and is about to
            // retry. Show a "reconnecting" indicator until any
            // other event arrives.
            set(state => {
              state.streaming.retrying = {
                attempt: event.data.attempt,
                maxAttempts: event.data.max_attempts,
                reason: event.data.reason,
              };
            });
            break;
          case 'reconnecting':
            // SSE connection to the server dropped; the client is
            // resuming via Last-Event-ID. The in-flight turn
            // keeps running server-side during the grace window
            // (P1 #10).
            set(state => {
              state.streaming.reconnecting = {
                attempt: event.data.attempt,
                maxAttempts: event.data.max_attempts,
              };
            });
            break;
          case 'action_pending': {
            // Calls of this turn that wait for the user. The cards show under
            // the answer once `done` brings its saved id. A replay may repeat
            // the event, and must not undo what was decided since.
            const { actions } = event.data;
            if (get().conversationId !== turnChatId) break;
            _actionsEpoch++;
            set(state => {
              const known = new Set(state.actions.map(a => a.id));
              state.actions.push(...actions.filter(a => !known.has(a.id)));
            });
            break;
          }
          case 'plan_approval_required':
            // Without this a persona that gates a tool shows no buttons when
            // the plan itself was made without requires_approval.
            planSnapshot = event.data.plan ?? planSnapshot;
            break;
          case 'plan_updated':
            // P2 #24 Phase 1: backend confirmed a set_plan or
            // update_plan_item call landed. Latch the freshest
            // plan; the closing `done` / `error` branch attaches
            // the snapshot to the assistant message.
            planSnapshot = event.data;
            // ensure render — immer turns this into a no-op if
            // nothing else changed, which is fine: planSnapshot
            // is a turn-scoped variable, the visible store state
            // hasn't changed yet.
            set(state => {
              state.streaming = { ...state.streaming };
            });
            break;
          case 'answer_revised':
            revisedContent = event.data.content;
            break;
          case 'compact_boundary':
            // P2 #22: backend used (or just generated) a summary
            // for the earlier conversation. The divider is
            // rendered above the assistant message that this turn
            // produces, so we latch the boundary into a turn-
            // scoped variable and attach it on `done`.
            compactBoundary = event.data;
            set(state => {
              state.streaming = { ...state.streaming };
            });
            break;
          case 'memory_proposed': {
            // P2 #25: stop-hook produced an auto-extracted memory
            // candidate. The hook fires AFTER 'done' in the
            // typical path, so the assistant message is already
            // persisted — we attach the proposal retroactively to
            // the last assistant message. If 'done' hasn't
            // happened yet, we keep the proposal in the turn-
            // scoped buffer and the 'done' / 'error' branch
            // attaches it on initial creation.
            memoryProposals.push(event.data);
            set(state => {
              for (let i = state.messages.length - 1; i >= 0; i--) {
                if (state.messages[i].role === 'assistant') {
                  const m = state.messages[i];
                  m.memory_proposals = [
                    ...(m.memory_proposals || []),
                    event.data,
                  ];
                  return;
                }
              }
            });
            break;
          }
          case 'error': {
            // Stop the pacer up front so its queued ticks can't write
            // into `streaming` after we replace it with the
            // interrupted bubble below.
            stopPacer();
            const actionRunning = event.data.code === 'action_running';
            // The message of somebody who has no access (any more), unless its turn
            // had begun: then the server has it, and the partial answer below stays.
            const refusedBlocked = ['user_blocked', 'unknown_user', 'session_ended'].includes(event.data.code ?? '') && !resumeOpts && !get().streaming.streamId;
            if (actionRunning || refusedBlocked) {
              // Refused before anything was stored: the transcript goes back
              // to what it was and the text to the composer. The poll reads
              // the chat again when the action has ended.
              const cid = get().conversationId;
              set(state => {
                const at = state.messages.findIndex(m => m.id === sentUserId);
                if (at >= 0) state.messages.splice(at, 1, ...replaced);
                // A Retry sends a saved message again: that one is back already.
                if (replaced[0]?.content !== content) state.unsent = multimodalContent ?? content;
                state.error = event.data.message;
                state.loadFailed = false;
                state.streaming = INITIAL_STREAMING;
                if (actionRunning && cid === turnChatId) state.actionsPoll = true;
              });
              if (actionRunning && cid && cid === turnChatId) _pollActions(cid);
              break;
            }
            // Save-always parity with the backend (chat 3951063c,
            // 2026-05-08): append a Message carrying whatever
            // partial state we accumulated, with the same
            // `_(stream interrupted: <reason>)_` marker the
            // backend's apply_stream_error_marker produces.
            // Without this, the user would see the streamed
            // prose, hit the error, and watch the entire bubble
            // vanish (MessageList gates the streaming view on
            // phase !== 'error'). The error banner still shows
            // for top-level visibility; the bubble preserves the
            // partial content + marker inline.
            // A refused message may mean that an action was decided elsewhere.
            refreshWithdrawn();
            const reason = (event.data.message || '').trim() || 'vLLM stream error';
            const marker = `_(stream interrupted: ${reason})_`;
            const sofar = takeAllText();
            const interruptedContent = sofar
              ? `${sofar.replace(/\s+$/, '')}\n\n${marker}`
              : marker;
            const interruptedMessage: Message = {
              id: standInId('msg'),
              role: 'assistant',
              content: interruptedContent,
              thinking: thinkingText || null,
              tool_calls: toolCalls.length > 0 ? _snapshotToolCalls(toolCalls) : null,
              rag_context: ragCtx,
              clarification: clarification,
              compact_boundary: compactBoundary,
              plan_snapshot: planSnapshot,
              persona: routedProfile ?? persona,
              interrupted: true,
              created_at: new Date().toISOString(),
            };
            set(state => {
              state.messages.push(interruptedMessage);
              state.error = event.data.message;
              state.loadFailed = false;
              state.streaming = INITIAL_STREAMING;
            });
            break;
          }
          case 'stream_gone': {
            // Background turns: a resume GET got 410 — the stream is
            // evicted (finished more than DONE_RETENTION_S ago) or
            // its replay log truncated. Either way the turn's
            // outcome — complete answer or save-always partial with
            // marker — is already in chat_store, so reload the
            // transcript instead of surfacing an error banner.
            // _attemptedResumes stops the reload from re-attaching
            // the same stream.
            stopPacer();
            const cid = get().conversationId;
            set(state => {
              state.streaming = INITIAL_STREAMING;
            });
            if (cid) void get().loadConversation(cid);
            break;
          }
          case 'done': {
            // If the pacer still has tokens queued, defer the bubble
            // push until the queue drains so the user sees the
            // typewriter complete instead of the bubble snapping to
            // the full text mid-animation. `drainPacer` will call
            // `processDoneInline` when the queue empties.
            if (pacerEnabled && (pendingText.length > 0 || pacerTimer !== null)) {
              pendingDoneEvent = event;
            } else {
              processDoneInline(event);
            }
            break;
          }
        }
      };

      // Build request body. Ephemeral: send full history
      // (stateless). Persistent: only last message.
      // multimodalContent is used for the last user message when
      // images are attached.
      const lastContent: MessageContent = multimodalContent || content;
      let chatMessages: { role: string; content: MessageContent }[];
      if (ephemeral) {
        const prevMessages = get().messages;
        chatMessages = [
          ...prevMessages.map(m => ({ role: m.role, content: m.content })),
          { role: 'user', content: lastContent },
        ];
      } else {
        chatMessages = [{ role: 'user', content: lastContent }];
      }

      try {
        // Elapsed-time pacing keeps a hidden tab honest on its own, but
        // the tick that is already armed when the user comes back can
        // still be up to a minute out under intensive throttling, which
        // would leave the typewriter sitting still for a beat after the
        // tab is visible again. Re-arm it immediately instead. The
        // catch-up amount is unchanged, since drainPacer bases it on
        // elapsed time either way; this only moves it earlier.
        if (pacerEnabled && typeof document !== 'undefined') {
          const onVisibilityChange = (): void => {
            if (pacerStopped || document.visibilityState !== 'visible') return;
            if (pacerTimer === null) return;
            clearTimeout(pacerTimer);
            pacerTimer = null;
            nextEmitAt = 0;
            schedulePacer();
          };
          document.addEventListener('visibilitychange', onVisibilityChange);
          detachVisibility = () =>
            document.removeEventListener('visibilitychange', onVisibilityChange);
        }

        if (resumeOpts) {
          await resumeChat(
            resumeOpts.streamId,
            resumeOpts.lastEventId,
            handleEvent,
            abort.signal,
          );
        } else {
          await streamChat(
            {
              persona,
              conversation_id: ephemeral ? undefined : get().conversationId,
              project_id: projectId,
              messages: chatMessages,
              rag: { enabled: true },
              tags: tags && tags.length > 0 ? tags : undefined,
              ephemeral: ephemeral || undefined,
              replace_from: replaceFrom,
              voice: voiceTurn ? true : undefined,
              stream: true,
            },
            handleEvent,
            abort.signal,
          );
        }
      } catch (e) {
        if ((e as Error).name !== 'AbortError') {
          // Network-level failure (DNS, connection drop, non-
          // streaming 5xx). Preserve whatever partial state we
          // accumulated as an interrupted Message so the user
          // does not lose the prose they already saw, mirroring
          // the SSE 'error' branch above.
          const reason = e instanceof Error ? e.message : 'Stream failed';
          const marker = `_(stream interrupted: ${reason})_`;
          const sofar = takeAllText();
          const interruptedContent = sofar
            ? `${sofar.replace(/\s+$/, '')}\n\n${marker}`
            : marker;
          const interruptedMessage: Message = {
            id: standInId('msg'),
            role: 'assistant',
            content: interruptedContent,
            thinking: thinkingText || null,
            tool_calls: toolCalls.length > 0 ? toolCalls : null,
            rag_context: ragCtx,
            clarification: clarification,
            persona: routedProfile ?? persona,
            interrupted: true,
            created_at: new Date().toISOString(),
          };
          set(state => {
            state.messages.push(interruptedMessage);
            state.error = reason;
            state.loadFailed = false;
            state.streaming = INITIAL_STREAMING;
          });
        }
      } finally {
        // If the SSE stream completed cleanly but the pacer still has
        // queued tokens + a pendingDoneEvent, wait for drainPacer to
        // process them and push the assistant Message. If the stream
        // aborted or errored, the corresponding handler already
        // stopped the pacer (resolving pacerDrained immediately).
        // Either way, await is safe.
        if (pacerEnabled && (pendingText.length > 0 || pendingDoneEvent !== null)) {
          await pacerDrained;
        }
        stopPacer();
        _abortController = null;
      }
    },

    stopGenerating: () => {
      // Background turns: signal the server first — aborting the
      // fetch alone only detaches the listener, after which the turn
      // would be promoted to background and run to completion. The
      // latched streamId covers the common case; the localStorage
      // pointer is the fallback for a turn resumed before the
      // `conversation` event replayed.
      const sid =
        get().streaming.streamId ?? readActiveStream()?.stream_id;
      if (sid) void cancelChat(sid);
      _abortController?.abort();
      set(state => {
        state.streaming.phase = 'done';
      });
    },

    dismissMemoryProposal: (proposalId: string) =>
      set(state => {
        // Remove the proposal from whichever assistant message
        // carries it. Optimistic — no rollback on REST failure;
        // the proposal will simply re-appear on next reload if
        // the server side rejected it. Matches the design-doc
        // choice for the pill behaviour.
        for (const m of state.messages) {
          if (!m.memory_proposals) continue;
          const next = m.memory_proposals.filter(p => p.id !== proposalId);
          if (next.length !== m.memory_proposals.length) {
            m.memory_proposals = next.length > 0 ? next : null;
          }
        }
      }),
  })),
);


// ── Test helpers ───────────────────────────────────────────────────

/**
 * Reset every reactive slice back to the initial state. Call from
 * `beforeEach` in any test file that mutates the store, so state
 * from test N doesn't leak into test N+1. The store is module-
 * scoped so without this, two consecutive tests share state.
 *
 * Actions are NOT reassigned — they're stable references defined
 * at store creation. Only the state slices get reset.
 */
export function _resetChatStoreForTests(): void {
  useChatStore.setState({
    messages: [],
    conversationId: null,
    conversationPersona: null,
    conversationTitle: null,
    streaming: INITIAL_STREAMING,
    error: null,
    loadFailed: false,
    artifacts: [],
    lastArtifactEvent: null,
    actions: [],
    actionsPoll: false,
    decidingAction: null,
    unsent: null,
    // Tests assert on streaming.content synchronously after dispatching
    // 'token' events, so disable the pacer by default. Individual tests
    // that exercise the pacer can override to 60 (or any finite rate).
    charsPerSec: Infinity,
  });
  _abortController?.abort();
  _abortController = null;
  _stopActionPolling();
}

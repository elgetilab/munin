import { useId, useLayoutEffect, useRef, useState } from 'react';
import type { Action } from '../lib/types';
import { useChatStore } from '../stores/chatStore';
import { ErrorNotice } from './ui/ErrorNotice';
import { BTN_PRIMARY, BTN_QUIET, BTN_SECONDARY } from './ui/cardButton';
import { PRODUCT } from '../lib/product';

/**
 * One call that changes something outside Munin, for the user to approve or
 * reject. The server keeps the call and runs exactly what is shown here.
 *
 * Every value can come from the model or from outside, so all of them are
 * plain text nodes: never Markdown, HTML or a link.
 */
interface Props {
  action: Action;
  conversationId: string;
  // A turn streams, or another decision or action is under way.
  disabled: boolean;
  // Whether other actions of this chat are not finished either.
  othersOpen: boolean;
}

/** Text as it is, scrolling inside the card when it is long. */
function Value({ label, text }: { label: string; text: string | null }) {
  const ref = useRef<HTMLPreElement>(null);
  const [scrolls, setScrolls] = useState(false);
  // Nobody should approve a long value without knowing that there is more of
  // it, and the keyboard can only scroll what it can reach.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setScrolls(el.scrollHeight > el.clientHeight + 1);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [text]);

  return (
    <div>
      <dt className="text-xs text-text-secondary mb-0.5">{label}</dt>
      <dd>
        {text === null || text === '' ? (
          <span className="italic text-text-secondary">{text === null ? 'nothing' : 'empty text'}</span>
        ) : (
          <pre
            ref={ref}
            {...(scrolls ? { tabIndex: 0, role: 'region', 'aria-label': label } : {})}
            className="max-h-48 overflow-y-auto rounded bg-bg-tertiary px-2 py-1.5 font-mono text-xs text-text-primary whitespace-pre-wrap wrap-anywhere"
          >
            {text}
          </pre>
        )}
        {scrolls && <p className="mt-0.5 text-xs text-text-secondary">Long value. Scroll inside the box to see all of it.</p>}
      </dd>
    </div>
  );
}

function statusLine(action: Action, othersOpen: boolean): string {
  switch (action.status) {
    case 'pending': return othersOpen ? `${PRODUCT} continues when you have decided on all of them.` : '';
    case 'running': return 'Running...';
    case 'done': return 'Done.';
    case 'failed': return `It did not work. ${action.error ?? ''}`.trim();
    case 'changed': return 'Not run: it changed since you were asked.';
    case 'unknown': return 'Outcome unknown. It may have taken effect. Check there before you try again.';
    case 'rejected': return 'Rejected.';
    case 'expired': return 'Expired, not run. Write a message to go on.';
    case 'withdrawn': return 'Not run: you wrote something else instead.';
  }
}

export function ActionCard({ action, conversationId, disabled, othersOpen }: Props) {
  const decideAction = useChatStore(s => s.decideAction);
  const [sending, setSending] = useState<'approve' | 'reject' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showResult, setShowResult] = useState(false);
  const cardRef = useRef<HTMLDivElement>(null);
  const id = useId();

  // Something else runs in this chat now, so the reason has had its time: the
  // composer says to wait, and afterwards the buttons work again.
  if (error && disabled && !sending) setError(null);

  const pending = action.status === 'pending';
  const line = statusLine(action, othersOpen);

  const decide = async (decision: 'approve' | 'reject') => {
    if (disabled || sending) return;
    setSending(decision);
    setError(null);
    const problem = await decideAction(conversationId, action.id, decision);
    setSending(null);
    setError(problem);
    // The buttons are gone or were disabled, which drops the focus. Give it
    // back unless the user has put it somewhere else.
    const at = document.activeElement;
    if (at && at !== document.body && !cardRef.current?.contains(at)) return;
    const now = useChatStore.getState().actions.find(a => a.id === action.id)?.status;
    // The next step after Reject is the user's: say what to do instead.
    if (now === 'rejected') document.getElementById('composer-textarea')?.focus();
    else cardRef.current?.focus({ preventScroll: true });
  };

  return (
    <div
      ref={cardRef}
      role="group"
      tabIndex={-1}
      aria-labelledby={`${id}-title ${id}-tool`}
      data-testid="action-card"
      data-status={action.status}
      className="my-3 rounded-md border border-border bg-bg-secondary px-3 py-2 text-[13px]"
    >
      <p id={`${id}-title`} className="text-sm font-medium text-text-primary mb-2">
        {pending ? 'Approve this action?' : 'Action'}
      </p>
      <dl className="space-y-2">
        <div>
          <dt className="text-xs text-text-secondary mb-0.5">Tool</dt>
          <dd id={`${id}-tool`} className="font-mono text-xs text-text-primary wrap-anywhere">{action.tool}</dd>
        </div>
        <div>
          <dt className="text-xs text-text-secondary mb-0.5">Target</dt>
          <dd id={`${id}-target`} className="text-text-primary whitespace-pre-wrap wrap-anywhere">{action.target}</dd>
        </div>
        <Value label="Now" text={action.old_text} />
        <Value label="After" text={action.new_text} />
        <Value label="Exact arguments" text={action.arguments_text} />
        {action.status === 'changed' && action.result_text !== null && (
          <Value label="What it would change now" text={action.result_text} />
        )}
      </dl>

      {pending && (
        <p className="mt-2 text-xs text-text-secondary">
          Expires {new Date(action.expires_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}
        </p>
      )}

      {/* Always there, so that a screen reader announces what changes in it. */}
      <p
        role="status"
        data-testid="action-status"
        className={`wrap-anywhere text-xs ${line ? 'mt-2' : ''} ${action.status === 'failed' || action.status === 'unknown' ? 'text-warning' : 'text-text-secondary'}`}
      >
        {line}
      </p>

      {pending && (
        <div className="mt-2 pt-2 border-t border-border flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => decide('approve')}
            disabled={disabled || !!sending}
            aria-describedby={`${id}-tool ${id}-target`}
            className={BTN_PRIMARY}
          >
            {sending === 'approve' ? 'Approving...' : 'Approve'}
          </button>
          <button
            type="button"
            onClick={() => decide('reject')}
            disabled={disabled || !!sending}
            aria-describedby={`${id}-tool ${id}-target`}
            className={`${BTN_SECONDARY} ml-auto`}
          >
            {sending === 'reject' ? 'Rejecting...' : 'Reject'}
          </button>
        </div>
      )}

      {action.status === 'done' && action.result_text !== null && (
        <div className="mt-1">
          <button type="button" aria-expanded={showResult} onClick={() => setShowResult(!showResult)} className={`${BTN_QUIET} -ml-3`}>
            {showResult ? 'Hide result' : 'Show result'}
          </button>
          {showResult && <dl><Value label="Result" text={action.result_text} /></dl>}
        </div>
      )}

      {pending && error && <ErrorNotice message={error} className="mt-2" />}
    </div>
  );
}

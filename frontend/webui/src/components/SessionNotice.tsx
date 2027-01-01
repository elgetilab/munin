import { useSyncExternalStore } from 'react';
import { HAS } from '../lib/installation';
import { keepUnsentText } from '../lib/unsentText';
import { useUserStore } from '../stores/userStore';
import { blockedMessage, isSessionEnded, signInAgainUrl, subscribeSession } from '../lib/session';

const NOTICE = 'fixed top-3 left-1/2 -translate-x-1/2 z-[70] w-[calc(100%-2rem)] max-w-lg px-4 py-3 bg-bg-secondary border border-warning rounded-lg shadow-lg text-sm text-text-primary flex flex-wrap items-center gap-x-3 gap-y-2';

const ACTION = 'flex-shrink-0 px-3 py-1 bg-accent text-bg-primary rounded-md text-xs font-medium no-underline hover:bg-accent-hover transition-colors cursor-pointer';

/**
 * Says that the sign-in session has ended (lib/session.ts) and links to the
 * login page, which brings the user back here. It stays until the page is left,
 * and never navigates on its own: there may be a draft still to copy.
 *
 * For a user an admin has blocked it says that instead, without a link: signing
 * in again would not help.
 *
 * In a host application nobody here knows where to sign in. Loading the page again
 * leads there, and what was typed is kept for it.
 */
export function SessionNotice() {
  const ended = useSyncExternalStore(subscribeSession, isSessionEnded);
  const blocked = useSyncExternalStore(subscribeSession, blockedMessage);
  if (blocked) {
    return (
      <div role="alert" data-testid="blocked-notice" className={NOTICE}>
        <span className="flex-1 min-w-0 wrap-anywhere">
          {blocked} You can still copy anything you have not sent.
        </span>
      </div>
    );
  }
  if (!ended) return null;
  if (!HAS.ownAccounts) {
    return (
      <div role="alert" data-testid="session-notice" className={NOTICE}>
        <span className="flex-1 min-w-0">
          Your session has ended. Reload to sign in again. Text you have not sent is kept.
        </span>
        <button
          type="button"
          onClick={() => {
            keepUnsentText(useUserStore.getState().userProfile?.user);
            window.location.reload();
          }}
          className={ACTION}
        >
          Reload
        </button>
      </div>
    );
  }
  return (
    <div role="alert" data-testid="session-notice" className={NOTICE}>
      <span className="flex-1 min-w-0">
        Your session has ended. Copy anything you have not sent, then sign in again.
      </span>
      <a
        href={signInAgainUrl()}
        // The address may have changed since this rendered.
        onClick={(e) => { e.currentTarget.href = signInAgainUrl(); }}
        className={ACTION}
      >
        Sign in again
      </a>
    </div>
  );
}

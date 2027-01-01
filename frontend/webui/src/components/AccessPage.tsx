import { useSyncExternalStore } from 'react';
import { blockedMessage, subscribeSession } from '../lib/session';
import { PRIMARY_BUTTON } from './settingsUi';
import { PRODUCT } from '../lib/product';

/**
 * In a host application, in place of the whole page: the session was over before the
 * page had loaded, or this person has no access. Nothing loads by itself, so a host
 * that keeps saying no is not asked again and again.
 */
export function AccessPage() {
  const refused = useSyncExternalStore(subscribeSession, blockedMessage);
  return (
    <main data-testid="access-page" className="h-dvh flex flex-col items-center justify-center gap-4 px-6 text-center">
      <h1 className="text-2xl font-semibold text-text-primary">{refused ? `${PRODUCT} cannot be opened` : 'Your session has ended'}</h1>
      <p role="alert" className="max-w-md text-sm text-text-secondary wrap-anywhere">
        {refused ?? `Sign in again in the application that ${PRODUCT} is part of, then reload this page.`}
      </p>
      <button type="button" onClick={() => window.location.reload()} className={PRIMARY_BUTTON}>Reload</button>
    </main>
  );
}

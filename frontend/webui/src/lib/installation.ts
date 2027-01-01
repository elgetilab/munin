/**
 * What this installation has, and the only place that decides it.
 *
 * In a host application (docs/adr/0016-embedded-mode.md, D7) the login, the accounts
 * and the site around the page are the host's. Components ask HAS for the thing they
 * show, not for the mode. The gateway refuses each of these as well.
 */
import { EMBEDDED } from './base';

export function installationOf(embedded: boolean) {
  const own = !embedded;
  return {
    /** Munin's other pages: Home, Search, Docs, Upload and the Cite page. */
    siteLinks: own,
    /** Accounts people and admins can change: the login page, sign-out, name, picture,
     *  sign-in addresses, users and groups. Without them, they come from the host. */
    ownAccounts: own,
    /** API keys, their limits, and Munin Code, which works with one. */
    apiKeys: own,
    /** The support button and form. */
    support: own,
    /** An app of its own: service worker, manifest, install banner. */
    installable: own,
  };
}

export const HAS = installationOf(EMBEDDED);

import { PRODUCT } from '../product';

/** Why the microphone did not open, in a sentence. `purpose`: "dictate". */
export function micErrorText(e: unknown, purpose: string): string {
  if (!(e instanceof DOMException && e.name === 'NotAllowedError')) return 'The microphone could not be started.';
  // The browser says the same when the page around a frame does not pass the
  // microphone on, and then no site setting helps.
  return window.self !== window.top
    ? `Microphone access was denied. Allow it in the site settings to ${purpose}. If that does not help, the page around ${PRODUCT} does not allow it: open ${PRODUCT} on its own.`
    : `Microphone access was denied. Allow it in the site settings to ${purpose}.`;
}

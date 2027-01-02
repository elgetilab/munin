import { doiUrl } from './doi';
import { currentPacks } from './installation';
import { isOwnAddress } from './knownAddresses';

/**
 * Where a link in an answer leads. Answers from a time with a paper collection link to
 * its files (/paper/<doi>/pdf). Without the collection that address only refuses, so the
 * link goes to the paper's page at its publisher. Every other address stays as it is.
 */
export function withoutOwnPapers(href: string, corpus = currentPacks().corpus): string {
  if (corpus) return href;
  try {
    const doi = new URL(href, window.location.href).pathname.match(/\/paper\/(.+)\/pdf$/)?.[1];
    return (doi && isOwnAddress(href) && doiUrl(decodeURIComponent(doi))) || href;
  } catch {
    return href;
  }
}

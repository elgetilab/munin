/**
 * What this installation is called, its logo and its links (docs/PRODUCT-NAME.md).
 *
 * They are in <meta> tags of index.html, written when the page is published or by the
 * gateway, so they are there before anything is drawn and one build fits every name.
 * Text that people read says PRODUCT. "Munin" stays where the software itself is meant:
 * Munin Code, and the lines about its origin (components/AboutMunin.tsx).
 * src/productName.test.ts fails for any other.
 */
import { appUrl } from './base';

export interface Product {
  name: string;
  /** Address of the installation's own logo, or null for Munin's. */
  logo: string | null;
  /** Only those that are set. */
  links: { label: string; url: string }[];
}

export function productFrom(meta: (name: string) => string): Product {
  const logo = meta('munin-logo');
  return {
    name: meta('munin-product') || 'Munin',
    logo: /^[\w-][\w.-]*$/.test(logo) ? appUrl(`/brand/${logo}`) : null,
    links: [
      { label: 'Contact', url: meta('munin-contact') },
      { label: 'Imprint', url: meta('munin-imprint') },
      { label: 'Privacy', url: meta('munin-privacy') },
    ].filter(l => /^(?:https?:\/\/|mailto:)/.test(l.url)),
  };
}

const product = productFrom(name =>
  (typeof document === 'undefined' ? '' : document.querySelector(`meta[name="${name}"]`)?.getAttribute('content')?.trim()) ?? '');

export const { name: PRODUCT, logo: OWN_LOGO, links: PRODUCT_LINKS } = product;

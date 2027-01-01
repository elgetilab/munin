import { PRODUCT, PRODUCT_LINKS } from '../lib/product';

const LINK = 'text-accent hover:underline';

/**
 * Where this software comes from: Munin, its licence, its source and its paper. Always
 * shown and the same under every name (docs/adr/0017-product-name.md).
 */
export function AboutMunin() {
  return (
    <section aria-labelledby="about-munin-h" data-testid="about-munin" className="mt-8 pt-6 border-t border-border">
      <h3 id="about-munin-h" className="text-lg font-semibold text-text-primary mb-2">About {PRODUCT}</h3>
      <p className="text-sm text-text-secondary mb-3">
        Based on Munin, free software under the{' '}
        <a href="https://www.apache.org/licenses/LICENSE-2.0" target="_blank" rel="noopener noreferrer" className={LINK}>Apache License 2.0</a>.
        The source code is at{' '}
        <a href="https://github.com/elgetilab/munin" target="_blank" rel="noopener noreferrer" className={LINK}>github.com/elgetilab/munin</a>.
      </p>
      <p className="text-sm text-text-secondary">
        To cite it: Fischer, M., Meiler, J., &amp; Elgeti, M. (2026). MuninAI: A Self-Hosted Agentic Framework for
        independent Research Groups.{' '}
        <a href="https://arxiv.org/abs/2610.23480" target="_blank" rel="noopener noreferrer" className={LINK}>arXiv:2610.23480</a>.
      </p>
      {PRODUCT_LINKS.length > 0 && (
        <p className="text-sm mt-3 flex flex-wrap gap-x-4">
          {PRODUCT_LINKS.map(l => (
            <a key={l.label} href={l.url} target="_blank" rel="noopener noreferrer" className={LINK}>{l.label}</a>
          ))}
        </p>
      )}
    </section>
  );
}

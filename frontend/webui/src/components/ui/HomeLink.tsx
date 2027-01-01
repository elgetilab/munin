import type { ReactNode } from 'react';
import { HAS } from '../../lib/installation';
import { SITE_HOME } from '../../lib/urls';

/** Munin's logo, which leads to the site's home page where there is one. */
export function HomeLink({ className, children }: { className: string; children: ReactNode }) {
  return HAS.siteLinks ? <a href={SITE_HOME} className={className}>{children}</a> : <span className={className}>{children}</span>;
}

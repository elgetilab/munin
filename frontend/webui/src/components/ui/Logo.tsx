import { appUrl } from '../../lib/base';
import { OWN_LOGO, PRODUCT } from '../../lib/product';
import { LOGO_FILTER } from './themeClasses';

/** The logo beside the name. Munin's is a black shape that dark pages turn white; an
 *  installation's own is shown as it is. */
export function Logo() {
  return OWN_LOGO
    ? <img src={OWN_LOGO} alt={PRODUCT} className="h-7" />
    : <img src={appUrl('/shared/munin_logo_horizon_moon.svg')} alt={PRODUCT} className={`h-7 ${LOGO_FILTER}`} />;
}

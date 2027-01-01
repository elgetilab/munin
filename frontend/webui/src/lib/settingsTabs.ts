// The Settings page's tabs, and the URL hash each one has while it is open
// (#general, #personalization, #documents, #api, #credit). A link to /#api opens Settings
// on that tab; App.tsx reads the hash once on load.

import { HAS } from './installation';

const ALL_TABS = ['general', 'personalization', 'documents', 'api', 'credit'] as const;

export type SettingsTab = typeof ALL_TABS[number];

/** The tabs this installation shows, in order. */
export const SETTINGS_TABS: readonly SettingsTab[] = ALL_TABS.filter(t => t !== 'api' || HAS.apiKeys);

export const SETTINGS_TAB_LABELS: Record<SettingsTab, string> = {
  general: 'General',
  personalization: 'Personalization',
  documents: 'Documents',
  api: 'API & tools',
  credit: 'Credit',
};

export function isSettingsTab(value: unknown): value is SettingsTab {
  return typeof value === 'string' && (ALL_TABS as readonly string[]).includes(value);
}

/** The tab a hash such as "#api" names, the first one for a tab that is not shown here,
 *  or null for any other hash. */
export function settingsTabFromHash(hash: string): SettingsTab | null {
  const name = hash.replace(/^#/, '');
  if (!isSettingsTab(name)) return null;
  return SETTINGS_TABS.includes(name) ? name : SETTINGS_TABS[0];
}

/** Element ids tying each tab to its panel, from one useId() base. */
export function settingsTabId(base: string, tab: SettingsTab): string {
  return `${base}-tab-${tab}`;
}

export function settingsPanelId(base: string, tab: SettingsTab): string {
  return `${base}-panel-${tab}`;
}

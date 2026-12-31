// The Settings page's tabs, and the URL hash each one has while it is open
// (#general, #personalization, #documents, #api, #credit). A link to /#api opens Settings
// on that tab; App.tsx reads the hash once on load.

export const SETTINGS_TABS = ['general', 'personalization', 'documents', 'api', 'credit'] as const;

export type SettingsTab = typeof SETTINGS_TABS[number];

export const SETTINGS_TAB_LABELS: Record<SettingsTab, string> = {
  general: 'General',
  personalization: 'Personalization',
  documents: 'Documents',
  api: 'API & tools',
  credit: 'Credit',
};

export function isSettingsTab(value: unknown): value is SettingsTab {
  return typeof value === 'string' && (SETTINGS_TABS as readonly string[]).includes(value);
}

/** The tab a hash such as "#api" names, or null for any other hash. */
export function settingsTabFromHash(hash: string): SettingsTab | null {
  const name = hash.replace(/^#/, '');
  return isSettingsTab(name) ? name : null;
}

/** Element ids tying each tab to its panel, from one useId() base. */
export function settingsTabId(base: string, tab: SettingsTab): string {
  return `${base}-tab-${tab}`;
}

export function settingsPanelId(base: string, tab: SettingsTab): string {
  return `${base}-panel-${tab}`;
}

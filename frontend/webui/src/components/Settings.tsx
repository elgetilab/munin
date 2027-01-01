import { useCallback, useId, useMemo, useState } from 'react';
import type { UserProfile } from '../lib/api';
import { useUiStore } from '../stores/uiStore';
import { HAS } from '../lib/installation';
import { SETTINGS_TABS, settingsPanelId, settingsTabId, type SettingsTab } from '../lib/settingsTabs';
import { PageHeader } from './ui/PageHeader';
import { CreditMunin } from './CreditMunin';
import { SettingsTabs } from './SettingsTabs';
import { SettingsGeneral } from './SettingsGeneral';
import { SettingsPersonalization } from './SettingsPersonalization';
import { SettingsDocuments } from './SettingsDocuments';
import { SettingsApi } from './SettingsApi';

interface SettingsProps {
  profile: UserProfile;
  onUpdate: (profile: UserProfile) => void;
  // P2 #26 commit 2: onClose dropped; pulled from uiStore directly.
  // P2 #26 commit 3: isAdmin + personas dropped; pulled from userStore.
}

// The page in tabs: General, Personalization, Documents, API & tools (where there are
// API keys, lib/installation.ts), Credit. The tab
// showing lives in uiStore (settingsTab), so a link can open any of them, and
// App.tsx puts it in the URL hash (#api) while Settings is open.
//
// Every panel stays mounted and the others are hidden, so a half-edited form, a
// key shown once, or a usage table survives a look at another tab. Each tab
// with personal data saves on its own; a dot on a tab marks changes not saved.
export function Settings({ profile, onUpdate }: SettingsProps) {
  const idBase = useId();
  const setShowSettings = useUiStore(s => s.setShowSettings);
  const tab = useUiStore(s => s.settingsTab);
  const setTab = useUiStore(s => s.setSettingsTab);
  const onClose = () => setShowSettings(false);

  const [unsaved, setUnsaved] = useState<Partial<Record<SettingsTab, boolean>>>({});
  const generalUnsaved = useCallback((v: boolean) => setUnsaved(u => (u.general === v ? u : { ...u, general: v })), []);
  const personalUnsaved = useCallback((v: boolean) => setUnsaved(u => (u.personalization === v ? u : { ...u, personalization: v })), []);

  const panels = useMemo<Record<SettingsTab, React.ReactNode>>(() => ({
    general: <SettingsGeneral profile={profile} onUpdate={onUpdate} onUnsavedChange={generalUnsaved} />,
    personalization: <SettingsPersonalization onUnsavedChange={personalUnsaved} />,
    documents: <SettingsDocuments active={tab === 'documents'} />,
    api: HAS.apiKeys ? <SettingsApi /> : null,
    credit: <CreditMunin />,
  }), [profile, onUpdate, generalUnsaved, personalUnsaved, tab]);

  return (
    <div className="flex-1 overflow-y-auto">
      <PageHeader title="Settings" onBack={onClose} />
      <div className="max-w-xl mx-auto px-6 pb-10">
        <div className="sticky top-0 z-10 bg-bg-primary pt-4 pb-2 md:pt-2 md:pb-0 mb-8">
          <SettingsTabs idBase={idBase} selected={tab} onSelect={setTab} unsaved={unsaved} />
        </div>
        {SETTINGS_TABS.map(t => (
          <div
            key={t}
            role="tabpanel"
            id={settingsPanelId(idBase, t)}
            aria-labelledby={settingsTabId(idBase, t)}
            hidden={t !== tab}
            tabIndex={0}
          >
            {panels[t]}
          </div>
        ))}
      </div>
    </div>
  );
}

import { useRef } from 'react';
import { SETTINGS_TABS, SETTINGS_TAB_LABELS, settingsPanelId, settingsTabId, type SettingsTab } from '../lib/settingsTabs';

// The Settings page's tab row: ARIA tabs with a roving tabindex. Arrow keys move
// between tabs and select them at once, Home and End go to the ends. From md up
// it is an underlined row; on a phone a segmented control that scrolls sideways.

interface SettingsTabsProps {
  idBase: string;
  selected: SettingsTab;
  onSelect: (tab: SettingsTab) => void;
  // Tabs holding changes that have not been saved get a dot.
  unsaved: Partial<Record<SettingsTab, boolean>>;
}

export function SettingsTabs({ idBase, selected, onSelect, unsaved }: SettingsTabsProps) {
  const refs = useRef<Partial<Record<SettingsTab, HTMLButtonElement | null>>>({});

  const move = (tab: SettingsTab) => {
    onSelect(tab);
    const el = refs.current[tab];
    el?.focus();
    el?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    const i = SETTINGS_TABS.indexOf(selected);
    const last = SETTINGS_TABS.length - 1;
    let next: number | null = null;
    if (e.key === 'ArrowRight') next = i === last ? 0 : i + 1;
    else if (e.key === 'ArrowLeft') next = i === 0 ? last : i - 1;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = last;
    if (next === null) return;
    e.preventDefault();
    move(SETTINGS_TABS[next]);
  };

  return (
    <div
      role="tablist"
      aria-label="Settings sections"
      onKeyDown={onKeyDown}
      className="flex overflow-x-auto rounded-lg border border-border p-0.5 bg-bg-secondary md:gap-6 md:rounded-none md:border-0 md:border-b md:p-0 md:bg-transparent"
    >
      {SETTINGS_TABS.map(tab => {
        const isSelected = tab === selected;
        return (
          <button
            key={tab}
            ref={el => { refs.current[tab] = el; }}
            type="button"
            role="tab"
            id={settingsTabId(idBase, tab)}
            aria-selected={isSelected}
            aria-controls={settingsPanelId(idBase, tab)}
            tabIndex={isSelected ? 0 : -1}
            onClick={() => onSelect(tab)}
            className={`shrink-0 flex-1 md:flex-none whitespace-nowrap px-2 py-1.5 max-md:min-h-11 rounded-md text-sm cursor-pointer transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus-ring md:rounded-none md:px-0 md:py-3 md:-mb-px md:border-b-2 ${
              isSelected
                ? 'bg-bg-tertiary text-text-primary font-medium md:bg-transparent md:border-accent'
                : 'text-text-secondary hover:text-text-primary md:border-transparent'
            }`}
          >
            {SETTINGS_TAB_LABELS[tab]}
            {unsaved[tab] && (
              <>
                <span aria-hidden="true" className="ml-1.5 inline-block w-1.5 h-1.5 rounded-full bg-warning align-middle" />
                <span className="sr-only"> (unsaved changes)</span>
              </>
            )}
          </button>
        );
      })}
    </div>
  );
}

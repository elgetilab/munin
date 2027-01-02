import { useEffect, useId, useState } from 'react';
import { fetchMuninProfile, updateMuninProfile, deleteMuninProfile } from '../lib/api';
import { ErrorNotice } from './ui/ErrorNotice';
import { FIELD_LABEL, PRIMARY_BUTTON, SECTION_HEADING, SECTION_INTRO, TEXT_INPUT, UNSAVED_NOTE } from './settingsUi';
import { PRODUCT } from '../lib/product';

// Only for browsers without Intl.supportedValuesOf.
const COMMON_TIMEZONES = [
  'Europe/Berlin', 'Europe/London', 'Europe/Paris', 'Europe/Amsterdam',
  'Europe/Zurich', 'Europe/Vienna', 'Europe/Rome', 'Europe/Madrid',
  'Europe/Stockholm', 'Europe/Helsinki', 'Europe/Warsaw', 'Europe/Prague',
  'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles',
  'Asia/Tokyo', 'Asia/Shanghai', 'Asia/Singapore', 'Asia/Kolkata',
  'Australia/Sydney', 'Pacific/Auckland',
];

// Chrome leaves UTC out of supportedValuesOf.
const TIMEZONES = [...new Set([
  'UTC',
  ...(typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : COMMON_TIMEZONES),
])];

function deviceTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch {
    return '';
  }
}

interface Fields {
  aboutMe: string;
  responseFormat: string;
  timezone: string;
}

const EMPTY: Fields = { aboutMe: '', responseFormat: '', timezone: '' };

/** Settings > Personalization: what Munin reads at the start of every chat. */
export function SettingsPersonalization({ onUnsavedChange }: { onUnsavedChange: (unsaved: boolean) => void }) {
  const fieldId = useId();
  const [fields, setFields] = useState<Fields>(EMPTY);
  // What the server holds, to tell a change that still needs Save.
  const [saved, setSaved] = useState<Fields>(EMPTY);
  // Whether a stored profile exists, which is when Reset has anything to clear.
  const [hasProfile, setHasProfile] = useState(false);
  const [saving, setSaving] = useState(false);
  const [justSaved, setJustSaved] = useState(false);
  const [error, setError] = useState('');
  // Saving stays off until the fields hold what the server has: saving a form
  // that never loaded would wipe the profile.
  const [load, setLoad] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [reloadKey, setReloadKey] = useState(0);

  // The read lives in the effect, so no setState runs synchronously when it
  // fires, and a response arriving after unmount is dropped.
  useEffect(() => {
    let cancelled = false;
    fetchMuninProfile()
      .then(p => {
        if (cancelled) return;
        setLoad('ready');
        if (!p) return;  // No profile yet: the empty form is correct.
        const stored = { aboutMe: p.about_me || '', responseFormat: p.response_format || '', timezone: p.timezone || '' };
        setHasProfile(true);
        setFields(stored);
        setSaved(stored);
      })
      .catch(() => { if (!cancelled) setLoad('failed'); });
    return () => { cancelled = true; };
  }, [reloadKey]);

  const unsaved = load === 'ready' && (
    fields.aboutMe !== saved.aboutMe || fields.responseFormat !== saved.responseFormat || fields.timezone !== saved.timezone
  );
  useEffect(() => { onUnsavedChange(unsaved); }, [unsaved, onUnsavedChange]);

  const set = (key: keyof Fields) => (e: React.ChangeEvent<HTMLTextAreaElement | HTMLSelectElement>) =>
    setFields(f => ({ ...f, [key]: e.target.value }));

  const retryLoad = () => {
    setLoad('loading');
    setReloadKey(k => k + 1);
  };

  // PUT /api/profile writes only the keys sent, so this tab's three fields go
  // and anything else stored (the old default persona) is left as it is.
  const handleSave = async () => {
    setSaving(true);
    setJustSaved(false);
    setError('');
    try {
      await updateMuninProfile({
        about_me: fields.aboutMe || null,
        response_format: fields.responseFormat || null,
        timezone: fields.timezone || null,
      });
      setSaved(fields);
      setHasProfile(true);
      setJustSaved(true);
      setTimeout(() => setJustSaved(false), 2000);
    } catch {
      setError('Could not save your preferences. Please try again.');
    }
    setSaving(false);
  };

  const handleReset = async () => {
    if (!confirm(`Reset your ${PRODUCT} profile? This clears all preferences.`)) return;
    setError('');
    try {
      await deleteMuninProfile();
      setFields(EMPTY);
      setSaved(EMPTY);
      setHasProfile(false);
    } catch {
      setError('Could not reset your profile. Please try again.');
    }
  };

  const deviceZone = deviceTimezone();
  const off = load !== 'ready';

  return (
    <section aria-labelledby={`${fieldId}-h`}>
      <h3 id={`${fieldId}-h`} className={SECTION_HEADING}>How {PRODUCT} works with you</h3>
      <p className={SECTION_INTRO}>
        Tell {PRODUCT} about yourself and how you'd like it to respond. {PRODUCT} reads this at the start of every chat.
      </p>

      {load === 'failed' && (
        <ErrorNotice
          message={`Could not load your ${PRODUCT} profile. Saving is off until it loads, so your saved preferences can't be overwritten.`}
          onRetry={retryLoad}
          className="mb-6"
        />
      )}

      <div className="mb-6">
        <label htmlFor={`${fieldId}-about`} className={FIELD_LABEL}>About you</label>
        <textarea
          id={`${fieldId}-about`}
          value={fields.aboutMe}
          onChange={set('aboutMe')}
          disabled={off}
          placeholder="e.g. I'm a biophysics PhD candidate working on lipid bilayers. I use molecular dynamics simulations."
          rows={3}
          maxLength={1500}
          className={`${TEXT_INPUT} resize-none`}
        />
        <p className="text-[11px] text-text-secondary mt-1 text-right">{fields.aboutMe.length} / 1500</p>
      </div>

      <div className="mb-6">
        <label htmlFor={`${fieldId}-response`} className={FIELD_LABEL}>How should {PRODUCT} respond?</label>
        <textarea
          id={`${fieldId}-response`}
          value={fields.responseFormat}
          onChange={set('responseFormat')}
          disabled={off}
          placeholder="e.g. Always cite DOIs. Use British spelling. Keep answers concise. Prefer equations over prose."
          rows={3}
          maxLength={1500}
          className={`${TEXT_INPUT} resize-none`}
        />
        <p className="text-[11px] text-text-secondary mt-1 text-right">{fields.responseFormat.length} / 1500</p>
      </div>

      <div className="mb-8">
        <label htmlFor={`${fieldId}-timezone`} className={FIELD_LABEL}>Timezone</label>
        <select
          id={`${fieldId}-timezone`}
          value={fields.timezone}
          onChange={set('timezone')}
          disabled={off}
          className={`${TEXT_INPUT} cursor-pointer`}
        >
          <option value="">Not set</option>
          {deviceZone && <option value={deviceZone}>{deviceZone} (this device)</option>}
          {/* A stored zone the list doesn't have, so the control still shows it. */}
          {fields.timezone && fields.timezone !== deviceZone && !TIMEZONES.includes(fields.timezone) && (
            <option value={fields.timezone}>{fields.timezone}</option>
          )}
          {TIMEZONES.filter(tz => tz !== deviceZone).map(tz => (
            <option key={tz} value={tz}>{tz}</option>
          ))}
        </select>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <button type="button" onClick={handleSave} disabled={off || saving} className={PRIMARY_BUTTON}>
          {saving ? 'Saving…' : justSaved ? 'Saved' : 'Save'}
        </button>
        {hasProfile && (
          <button
            type="button"
            onClick={handleReset}
            className="px-4 py-2 text-sm text-text-secondary hover:text-error transition-colors cursor-pointer"
          >
            Reset
          </button>
        )}
        {unsaved && !saving && <span className={UNSAVED_NOTE}>Unsaved changes</span>}
      </div>
      {error && <ErrorNotice message={error} className="mt-3" />}
    </section>
  );
}

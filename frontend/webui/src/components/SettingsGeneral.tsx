import { useEffect, useId, useRef, useState } from 'react';
import { updateProfile } from '../lib/api';
import type { UserProfile } from '../lib/api';
import { HAS } from '../lib/installation';
import { useUiStore } from '../stores/uiStore';
import { ErrorNotice } from './ui/ErrorNotice';
import { EmailAddresses } from './EmailAddresses';
import { ThemePicker } from './ThemePicker';
import { FIELD_LABEL, PRIMARY_BUTTON, SECTION_DIVIDER, SECTION_HEADING, TEXT_INPUT, UNSAVED_NOTE } from './settingsUi';
import { PRODUCT } from '../lib/product';

// The picture is stored as a data URL in the profile, so it has to stay small.
const AVATAR_LIMIT_BYTES = 150_000;

interface Account {
  fullName: string;
  nickname: string;
  avatar: string;
}

interface SettingsGeneralProps {
  profile: UserProfile;
  onUpdate: (profile: UserProfile) => void;
  onUnsavedChange: (unsaved: boolean) => void;
}

/** Settings > General: Appearance, then the account (picture, names, addresses). */
export function SettingsGeneral(props: SettingsGeneralProps) {
  const fieldId = useId();
  return (
    <>
      <section aria-labelledby={`${fieldId}-appearance`}>
        <h3 id={`${fieldId}-appearance`} className={`${SECTION_HEADING} mb-6`}>Appearance</h3>
        <div className="mb-6">
          <ThemePicker />
        </div>
        <PreviewsSetting />
      </section>

      <div className={SECTION_DIVIDER} />

      {HAS.ownAccounts ? <AccountForm {...props} /> : <HostAccount profile={props.profile} />}
    </>
  );
}

/** Who somebody is, where the host application decides that. */
function HostAccount({ profile }: { profile: UserProfile }) {
  const id = useId();
  const rows = [['Name', profile.full_name || profile.name], ['E-mail address', profile.email]].filter(([, value]) => value);
  return (
    <section aria-labelledby={id}>
      <h3 id={id} className={`${SECTION_HEADING} mb-6`}>Account</h3>
      <dl className="space-y-4 mb-4">
        {rows.map(([label, value]) => (
          <div key={label}>
            <dt className={FIELD_LABEL}>{label}</dt>
            <dd className="text-sm text-text-primary wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-text-secondary">These come from the application that {PRODUCT} is part of, and can only be changed there.</p>
    </section>
  );
}

function AccountForm({ profile, onUpdate, onUnsavedChange }: SettingsGeneralProps) {
  const fieldId = useId();
  const [fullName, setFullName] = useState(profile.full_name);
  const [nickname, setNickname] = useState(profile.nickname);
  const [avatar, setAvatar] = useState(profile.avatar);
  // The account as last saved, to tell a change that still needs Save.
  const [saved, setSaved] = useState<Account>({ fullName: profile.full_name, nickname: profile.nickname, avatar: profile.avatar });
  const [avatarError, setAvatarError] = useState('');
  const [saving, setSaving] = useState(false);
  const [justSaved, setJustSaved] = useState(false);
  const [saveError, setSaveError] = useState('');
  const fileRef = useRef<HTMLInputElement>(null);

  const unsaved = fullName !== saved.fullName || nickname !== saved.nickname || avatar !== saved.avatar;
  useEffect(() => { onUnsavedChange(unsaved); }, [unsaved, onUnsavedChange]);

  const handleAvatarChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    // Cleared so that choosing the same file again still fires a change.
    e.target.value = '';
    if (!file) return;
    if (file.size > AVATAR_LIMIT_BYTES) {
      setAvatarError(`That image is ${Math.ceil(file.size / 1000)} KB. Choose one up to 150 KB.`);
      return;
    }
    setAvatarError('');
    const reader = new FileReader();
    reader.onload = () => {
      setAvatar(reader.result as string);
    };
    reader.readAsDataURL(file);
  };

  // Sends the account fields only; the address list saves itself.
  const handleSave = async () => {
    setSaving(true);
    setJustSaved(false);
    setSaveError('');
    try {
      const updated = await updateProfile({ full_name: fullName, nickname, avatar });
      onUpdate(updated);
      setSaved({ fullName, nickname, avatar });
      setJustSaved(true);
      setTimeout(() => setJustSaved(false), 2000);
    } catch {
      setSaveError('Could not save your changes. Please try again.');
    }
    setSaving(false);
  };

  const initials = (fullName || profile.email)[0].toUpperCase();

  return (
    <section aria-labelledby={`${fieldId}-account`}>
      <h3 id={`${fieldId}-account`} className={`${SECTION_HEADING} mb-6`}>Account</h3>

      <fieldset className="mb-8">
        <legend className="text-sm text-text-secondary mb-3">Profile picture</legend>
        <div className="flex items-center gap-4">
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            aria-label="Change profile picture"
            className="relative w-16 h-16 rounded-full overflow-hidden bg-accent/20 flex items-center justify-center cursor-pointer hover:opacity-80 transition-opacity"
          >
            {avatar ? (
              <img src={avatar} alt="" className="w-full h-full object-cover" />
            ) : (
              <span className="text-accent text-xl font-semibold">{initials}</span>
            )}
          </button>
          <div>
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              className="text-sm text-accent hover:text-accent-hover transition-colors cursor-pointer"
            >
              Upload photo
            </button>
            <p className="text-[11px] text-text-secondary mt-1">Image up to 150 KB</p>
            {avatar && (
              <button
                type="button"
                onClick={() => { setAvatar(''); setAvatarError(''); }}
                aria-label="Remove profile picture"
                className="block text-xs text-text-secondary hover:text-error transition-colors cursor-pointer mt-1"
              >
                Remove
              </button>
            )}
          </div>
          <input
            ref={fileRef}
            type="file"
            accept="image/*"
            onChange={handleAvatarChange}
            className="hidden"
          />
        </div>
        {avatarError && <p role="alert" className="text-xs text-error mt-2">{avatarError}</p>}
      </fieldset>

      <div className="mb-6">
        <label htmlFor={`${fieldId}-full-name`} className={FIELD_LABEL}>Full name</label>
        <input
          id={`${fieldId}-full-name`}
          type="text"
          value={fullName}
          onChange={e => setFullName(e.target.value)}
          placeholder="Your full name"
          className={TEXT_INPUT}
        />
      </div>

      <div className="mb-8">
        <label htmlFor={`${fieldId}-nickname`} className={FIELD_LABEL}>What should {PRODUCT} call you?</label>
        <input
          id={`${fieldId}-nickname`}
          type="text"
          value={nickname}
          onChange={e => setNickname(e.target.value)}
          placeholder="A name, nickname, whatever you like"
          className={TEXT_INPUT}
        />
        <p className="text-[11px] text-text-secondary mt-1.5">
          This is used in greetings like "Good morning, {nickname || fullName || 'you'}"
        </p>
      </div>

      <div className="mb-8">
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" onClick={handleSave} disabled={saving} className={PRIMARY_BUTTON}>
            {saving ? 'Saving…' : justSaved ? 'Saved' : 'Save'}
          </button>
          {unsaved && !saving && <span className={UNSAVED_NOTE}>Unsaved changes</span>}
        </div>
        {saveError && <ErrorNotice message={saveError} className="mt-3" />}
      </div>

      <EmailAddresses fallbackEmail={profile.email} />
    </section>
  );
}

// Whether a document or page the model makes opens in the side panel by itself
// (on a phone: a "preview ready" bar). ARTIFACT-PREVIEW-PLAN.md Q7.
function PreviewsSetting() {
  const on = useUiStore(s => s.autoOpenPreviews);
  const setOn = useUiStore(s => s.setAutoOpenPreviews);
  const id = useId();
  return (
    <div className="flex items-start gap-3">
      <div className="flex-1 min-w-0">
        <label htmlFor={id} className="block text-sm text-text-primary">Open previews automatically</label>
        <p className="text-xs text-text-secondary mt-1">
          When {PRODUCT} writes a document or a web page, show it in the side panel. On a phone, a bar above the message box says it is ready instead.
        </p>
      </div>
      <button
        id={id}
        type="button"
        role="switch"
        aria-checked={on}
        onClick={() => setOn(!on)}
        className={`relative shrink-0 w-11 h-6 mt-0.5 rounded-full transition-colors cursor-pointer ${on ? 'bg-accent' : 'bg-bg-tertiary border border-border'}`}
      >
        <span aria-hidden="true" className={`absolute top-0.5 left-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform motion-reduce:transition-none ${on ? 'translate-x-5' : ''}`} />
      </button>
    </div>
  );
}

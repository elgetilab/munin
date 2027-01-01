import { useEffect, useId, useRef } from 'react';
import { createPortal } from 'react-dom';
import { DIALOG_BACKDROP } from './ui/themeClasses';
import type { AddressOrigin } from '../lib/knownAddresses';
import { PRODUCT } from '../lib/product';

/** Asks before a link opens that neither the user nor a search brought in. */
export function OpenLinkDialog({ href, origin, onClose }: { href: string; origin: AddressOrigin; onClose: () => void }) {
  const titleId = useId();
  const textId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    cancelRef.current?.focus();
    return () => before?.focus?.();
  }, []);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') { e.stopPropagation(); onClose(); return; }
    if (e.key !== 'Tab') return;
    const buttons = [...(panelRef.current?.querySelectorAll('button') ?? [])];
    const at = buttons.indexOf(document.activeElement as HTMLButtonElement);
    e.preventDefault();
    buttons[(at + (e.shiftKey ? -1 : 1) + buttons.length) % buttons.length]?.focus();
  };

  // In the body, not in the reply: a reply is prose, and its styles would apply.
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" onKeyDown={onKeyDown}>
      <div className={`absolute inset-0 ${DIALOG_BACKDROP}`} onClick={onClose} />
      <div ref={panelRef} role="alertdialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={textId}
        className="relative w-full max-w-md bg-bg-secondary border border-border rounded-xl shadow-2xl p-5 space-y-3">
        <h3 id={titleId} className="text-sm font-semibold text-text-primary">Open this address?</h3>
        <p id={textId} className="text-sm text-text-secondary">
          {origin === 'file'
            ? 'This address comes from a file, not from you or a search.'
            : `${PRODUCT} wrote this address itself. It is not in your messages or in anything it looked up.`}
          {' '}Check that it leads where you expect and contains nothing private.
        </p>
        <p data-testid="open-link-address" className="max-h-40 overflow-y-auto rounded border border-border bg-bg-tertiary px-3 py-2 text-xs text-text-primary wrap-anywhere select-text">{href}</p>
        <div className="flex justify-end gap-2">
          <button ref={cancelRef} type="button" onClick={onClose}
            className="px-3 py-1.5 text-sm text-text-secondary hover:text-text-primary cursor-pointer">Cancel</button>
          <button type="button"
            onClick={() => { window.open(href, '_blank', 'noopener,noreferrer'); onClose(); }}
            className="px-3 py-1.5 text-sm bg-accent text-bg-primary rounded font-medium hover:bg-accent-hover cursor-pointer">Open in new tab</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

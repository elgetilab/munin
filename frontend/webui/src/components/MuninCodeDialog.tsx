import { DOCS_URL } from '../lib/urls';
import { useUiStore } from '../stores/uiStore';
import { MuninCodeSetup } from './MuninCodeSetup';
import { Dialog } from './ui/Dialog';

// The header's way into Munin Code: the same install panel as on the Settings
// page, in a dialog so nobody has to find it there first.
export function MuninCodeDialog() {
  const setShowMuninCode = useUiStore(s => s.setShowMuninCode);
  const close = () => setShowMuninCode(false);

  return (
    <Dialog
      title="Munin Code"
      onClose={close}
      footer={
        <>
          <a
            href={`${DOCS_URL}/guide.html#munin-code`}
            className="mr-auto self-center text-sm text-accent hover:underline"
          >
            How it works
          </a>
          <button
            type="button"
            onClick={close}
            className="px-4 py-2 text-sm text-text-secondary hover:text-text-primary transition-colors cursor-pointer"
          >
            Close
          </button>
        </>
      }
    >
      <p className="text-sm text-text-secondary mb-4">
        A coding assistant in your terminal, on Windows or Linux. It works on the files on your own
        computer and is connected to Munin. Powered by Qwen Code.
      </p>
      <MuninCodeSetup variant="dialog" />
    </Dialog>
  );
}

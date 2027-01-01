import { DOCS_URL } from '../lib/urls';
import { appUrl } from '../lib/base';
import { isModifiedClick } from '../lib/nav';
import { useHistoryLayer } from '../hooks/useHistoryLayer';
import { useBelowMd } from '../hooks/useModal';
import { useUiStore } from '../stores/uiStore';
import { useWorkspaceStore } from '../stores/workspaceStore';
import { MuninCodeSetup } from './MuninCodeSetup';
import { Dialog } from './ui/Dialog';
import { PRODUCT } from '../lib/product';

// The header's way into Munin Code: the same install panel as on the Settings
// page, in a dialog so nobody has to find it there first.
export function MuninCodeDialog() {
  const setShowMuninCode = useUiStore(s => s.setShowMuninCode);
  const close = () => setShowMuninCode(false);
  // On a phone the dialog covers the page, so Back closes it rather than leaving it.
  useHistoryLayer(useBelowMd(), close);

  // Each install's key is listed in Settings > API & tools, under "Your keys".
  // A real link (/#api), so a modified click opens it in a new tab.
  const openKeys = (e: React.MouseEvent<HTMLAnchorElement>) => {
    if (isModifiedClick(e)) return;
    e.preventDefault();
    const ui = useUiStore.getState();
    close();
    ui.setShowAdmin(false);
    useWorkspaceStore.getState().setEditingProject(null);
    ui.setShowSettings(true, 'api');
  };

  return (
    <Dialog
      title="Munin Code"
      onClose={close}
      footer={
        <>
          <span className="mr-auto self-center flex flex-wrap gap-x-4 gap-y-1 text-sm">
            <a
              href={`${DOCS_URL}/guide.html#munin-code`}
              className="text-accent hover:underline"
            >
              How it works
            </a>
            <a href={appUrl('/#api')} onClick={openKeys} className="text-accent hover:underline">
              Your keys
            </a>
          </span>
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
        computer and is connected to {PRODUCT}. Powered by Qwen Code.
      </p>
      <MuninCodeSetup variant="dialog" />
    </Dialog>
  );
}

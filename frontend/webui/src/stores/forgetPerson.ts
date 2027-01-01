/**
 * What happens when /auth/me names somebody other than before (lib/person.ts).
 *
 * As the page starts, all it has of the other person is what the browser kept: what
 * it has fetched so far came with this person's cookie. That is taken out, and the
 * page goes on, with what this person has typed or opened meanwhile.
 *
 * A page that has been open is emptied and loaded again. The stores come first,
 * because the workspace store writes itself back to the browser. The reload takes
 * what no store holds: lists on screen, an unsent question, cached answers about what
 * the other person may use.
 */

import { replaceUrl } from '../lib/base';
import { onOtherPerson } from '../lib/person';
import { useChatStore } from './chatStore';
import { useDeepResearchStore } from './deepResearchStore';
import { useUiStore } from './uiStore';
import { useUserStore } from './userStore';
import { stopSavingWorkspace, useWorkspaceStore } from './workspaceStore';

/** Call before the page is drawn. `reload` is for tests. */
export function forgetOtherPeople(reload: () => void = () => window.location.reload()): void {
  const wasEphemeral = useWorkspaceStore.getState().isEphemeral;
  onOtherPerson(({ notesAreOld, atStart }, deleteNotes) => {
    if (atStart) {
      // A temporary chat that this person has switched on stays on.
      const isEphemeral = useWorkspaceStore.getState().isEphemeral && !wasEphemeral;
      // A store that saves itself throws when the browser's storage is full, after it
      // has changed.
      try { useWorkspaceStore.setState({ reportedChats: new Set(), isEphemeral }); } catch { /* changed, not saved */ }
      deleteNotes();
      return;
    }
    // The notes in the browser may be the new person's by now.
    if (!notesAreOld) stopSavingWorkspace();
    const resets = [
      () => useChatStore.getState().clearConversation(),
      () => useChatStore.setState({ unsent: null }),
      () => useDeepResearchStore.getState().clear(),
      () => useUserStore.setState({ userProfile: null, isAdmin: false, greeting: '' }),
      // A draft would make the browser ask whether to leave. It is not this person's.
      () => useUiStore.setState({ artifactDraftChanged: false, selectedArtifactId: null, adminLink: null }),
      () => useWorkspaceStore.setState({
        activeProjectId: null, editingProject: null, activeTags: [], reportedChats: new Set(), isEphemeral: false,
      }),
    ];
    for (const reset of resets) {
      // That must not keep the rest from going.
      try { reset(); } catch { /* changed, not saved */ }
    }
    deleteNotes();
    replaceUrl(null, '/');
    reload();
  });
}

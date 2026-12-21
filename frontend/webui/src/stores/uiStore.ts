/**
 * UI shell store (P2 #26 Migration commit 2).
 *
 * Owns transient UI flags that are independent of chat / user /
 * workspace state: which modal is open, whether the sidebar is
 * showing, whether a toast is up, etc.
 *
 * `sidebarOpen` persists as the WIDE-screen preference: users expect an
 * inline sidebar to survive a reload. Below lg the sidebar is a drawer over
 * the chat, so a phone always starts with it closed. Modal-open flags
 * deliberately do NOT persist: opening Settings, refreshing the
 * page, and finding Settings still open would be jarring.
 *
 * Components that previously took `onClose` props purely to flip
 * a boolean in App.tsx now pull the close action directly from
 * this store. App.tsx becomes the place that *defines* the UI
 * state, not the place every panel has to route its `onClose`
 * call through.
 */

import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';
import { immer } from 'zustand/middleware/immer';

import type { Announcement } from '../lib/api';
import type { SettingsTab } from '../lib/settingsTabs';


/** The reply a report is about, when it came from that reply's own button. */
export interface ReportReplyTarget {
  /** 1-based position among the conversation's replies. */
  number: number;
  /** The opening of the reply, to recognise it by. */
  excerpt: string;
}

export type ArtifactView = 'preview' | 'source';

interface UiState {
  // Modals / panels
  showSettings: boolean;
  // The Settings tab showing. Opening Settings picks General unless the caller
  // names a tab (a deep link such as /#api, or "Your keys" in Munin Code).
  settingsTab: SettingsTab;
  showAdmin: boolean;
  // Where the admin dashboard opens next time, set by a deep link
  // (?admin=review&week=2026-W50 from the weekly review e-mail). Taken once.
  adminLink: { tab: string; week: string | null } | null;
  showReportDialog: boolean;
  // Set while the report dialog is about one reply; null for the whole chat.
  reportReply: ReportReplyTarget | null;
  // The Munin Code install dialog, opened from the header nav or the account menu.
  showMuninCode: boolean;
  showInstallBanner: boolean;
  artifactPanelOpen: boolean;
  selectedArtifactId: string | null;
  // The artifact editor holds a change that has not been saved.
  artifactDraftChanged: boolean;
  // Open the panel by itself when a turn makes a document or a page (xl and
  // up), or show a "preview ready" bar on narrower screens. Persisted.
  autoOpenPreviews: boolean;
  // Preview or Source, last chosen per content type. Persisted.
  artifactViews: Record<string, ArtifactView>;
  // The "preview ready" bar shown above the composer below xl.
  previewNotice: { id: string; title: string } | null;
  knowledgePanelOpen: boolean;
  // True/string opens the knowledge page (string = initial route);
  // false hides it. Same triple-shape the original useState had.
  showKnowledgePage: string | true | false;
  // The Jobs page, the same way: a string is the route after /jobs/.
  showJobsPage: string | true | false;

  // Sidebar
  sidebarOpen: boolean;
  sidebarRefreshKey: number;

  // Top-level announcement banner
  announcement: Announcement | null;
  announcementDismissed: boolean;

  // Toast (transient string shown at the top, or null)
  toast: string | null;

  // Actions — written as direct setters because the call sites
  // (App.tsx side-effects, panel close buttons) are simple boolean
  // flips that don't benefit from a custom-named action.
  setShowSettings: (open: boolean, tab?: SettingsTab) => void;
  setSettingsTab: (tab: SettingsTab) => void;
  setShowAdmin: (open: boolean) => void;
  setAdminLink: (link: { tab: string; week: string | null } | null) => void;
  setShowReportDialog: (open: boolean) => void;
  openReportForReply: (target: ReportReplyTarget) => void;
  setShowMuninCode: (open: boolean) => void;
  setShowInstallBanner: (open: boolean) => void;
  // The two side panels share one place on screen, so opening either closes the
  // other. That keeps a header pill's state in step with what is showing.
  setArtifactPanelOpen: (open: boolean) => void;
  setSelectedArtifactId: (id: string | null) => void;
  setArtifactDraftChanged: (changed: boolean) => void;
  setAutoOpenPreviews: (on: boolean) => void;
  setArtifactView: (contentType: string, view: ArtifactView) => void;
  setPreviewNotice: (notice: { id: string; title: string } | null) => void;
  setKnowledgePanelOpen: (open: boolean) => void;
  setShowKnowledgePage: (value: string | true | false) => void;
  setShowJobsPage: (value: string | true | false) => void;
  setSidebarOpen: (open: boolean) => void;
  /** The window crossed lg: close the drawer below it, restore the inline
   *  sidebar the user chose above it. */
  syncSidebarToWidth: (belowLg: boolean) => void;
  bumpSidebarRefresh: () => void;
  setAnnouncement: (a: Announcement | null) => void;
  setAnnouncementDismissed: (dismissed: boolean) => void;
  setToast: (msg: string | null) => void;
  // A toast that takes itself away.
  showToast: (msg: string, durationMs?: number) => void;
}


// Defaulted in two places: the initial mount picks based on
// viewport width if persist returns no stored value; otherwise
// the stored value wins. The persist hydrate happens before the
// first render so there's no flash of the wrong state.
const _defaultSidebarOpen = (): boolean => {
  // SSR / jsdom fallback — window may not exist or innerWidth
  // may be zero. Default to open on "desktop-ish" widths.
  try {
    // Open inline from lg; below it the sidebar is a drawer, closed at start.
    return typeof window !== 'undefined' && window.innerWidth >= 1024;
  } catch {
    return true;
  }
};


let toastTimer: ReturnType<typeof setTimeout> | undefined;

const isNarrow = (): boolean => typeof window !== 'undefined' && window.innerWidth > 0 && window.innerWidth < 1024;

// The sidebar the user wants on a wide screen, which is what persists. A
// drawer opened on a phone says nothing about it, and a session saved on a
// wide screen with the sidebar open must not start a phone with the drawer
// over the chat (2026-12).
let wideSidebarOpen = true;


export const useUiStore = create<UiState>()(
  persist(
    immer((set) => ({
      showSettings: false,
      settingsTab: 'general',
      showAdmin: false,
      adminLink: null,
      showReportDialog: false,
      reportReply: null,
      showMuninCode: false,
      showInstallBanner: false,
      artifactPanelOpen: false,
      selectedArtifactId: null,
      artifactDraftChanged: false,
      autoOpenPreviews: true,
      artifactViews: {},
      previewNotice: null,
      knowledgePanelOpen: false,
      showKnowledgePage: false,
      showJobsPage: false,

      sidebarOpen: _defaultSidebarOpen(),
      sidebarRefreshKey: 0,

      announcement: null,
      announcementDismissed: false,

      toast: null,

      setShowSettings: (open, tab = 'general') => set(state => {
        state.showSettings = open;
        if (open) state.settingsTab = tab;
      }),
      setSettingsTab: (tab) => set(state => { state.settingsTab = tab; }),
      setShowAdmin: (open) => set(state => { state.showAdmin = open; }),
      setAdminLink: (link) => set(state => { state.adminLink = link; }),
      // Opening from the header, or closing, is about the whole chat again.
      setShowReportDialog: (open) => set(state => { state.showReportDialog = open; state.reportReply = null; }),
      openReportForReply: (target) => set(state => { state.showReportDialog = true; state.reportReply = target; }),
      setShowMuninCode: (open) => set(state => { state.showMuninCode = open; }),
      setShowInstallBanner: (open) => set(state => { state.showInstallBanner = open; }),
      setArtifactPanelOpen: (open) => set(state => {
        state.artifactPanelOpen = open;
        if (open) state.knowledgePanelOpen = false;
      }),
      setSelectedArtifactId: (id) => set(state => { state.selectedArtifactId = id; }),
      setArtifactDraftChanged: (changed) => set(state => { state.artifactDraftChanged = changed; }),
      setAutoOpenPreviews: (on) => set(state => { state.autoOpenPreviews = on; }),
      setArtifactView: (contentType, view) => set(state => { state.artifactViews[contentType] = view; }),
      setPreviewNotice: (notice) => set(state => { state.previewNotice = notice; }),
      setKnowledgePanelOpen: (open) => set(state => {
        state.knowledgePanelOpen = open;
        if (open) state.artifactPanelOpen = false;
      }),
      setShowKnowledgePage: (value) => set(state => { state.showKnowledgePage = value; }),
      setShowJobsPage: (value) => set(state => { state.showJobsPage = value; }),
      setSidebarOpen: (open) => {
        if (!isNarrow()) wideSidebarOpen = open;
        set(state => { state.sidebarOpen = open; });
      },
      syncSidebarToWidth: (belowLg) => set(state => { state.sidebarOpen = belowLg ? false : wideSidebarOpen; }),
      bumpSidebarRefresh: () => set(state => { state.sidebarRefreshKey += 1; }),
      setAnnouncement: (a) => set(state => { state.announcement = a; }),
      setAnnouncementDismissed: (dismissed) => set(state => { state.announcementDismissed = dismissed; }),
      setToast: (msg) => {
        clearTimeout(toastTimer);
        set(state => { state.toast = msg; });
      },
      showToast: (msg, durationMs = 6000) => {
        clearTimeout(toastTimer);
        set(state => { state.toast = msg; });
        toastTimer = setTimeout(() => set(state => { state.toast = null; }), durationMs);
      },
    })),
    {
      // localStorage key — namespaced so it doesn't collide with
      // the existing munin_reported_chats key or the SSE-resume
      // sessionStorage entry from P1 #10.
      name: 'munin-ui',
      storage: createJSONStorage(() => localStorage),
      // Persist only preferences: sidebarOpen, autoOpenPreviews and
      // artifactViews. The rest are transient: a stale toast or open modal
      // restored after reload would be jarring.
      partialize: (state) => ({
        sidebarOpen: isNarrow() ? wideSidebarOpen : state.sidebarOpen,
        autoOpenPreviews: state.autoOpenPreviews,
        artifactViews: state.artifactViews,
      }),
      merge: (persisted, current) => {
        const saved = (persisted ?? {}) as Partial<UiState>;
        if (typeof saved.sidebarOpen === 'boolean') wideSidebarOpen = saved.sidebarOpen;
        return { ...current, ...saved, sidebarOpen: isNarrow() ? false : wideSidebarOpen };
      },
    },
  ),
);


// Test helper — see chatStore.ts for the same pattern + rationale.
export function _resetUiStoreForTests(): void {
  wideSidebarOpen = true;
  useUiStore.setState({
    showSettings: false,
    settingsTab: 'general',
    showAdmin: false,
    adminLink: null,
    showReportDialog: false,
    reportReply: null,
    showMuninCode: false,
    showInstallBanner: false,
    artifactPanelOpen: false,
    selectedArtifactId: null,
    artifactDraftChanged: false,
    autoOpenPreviews: true,
    artifactViews: {},
    previewNotice: null,
    knowledgePanelOpen: false,
    showKnowledgePage: false,
    showJobsPage: false,
    sidebarOpen: _defaultSidebarOpen(),
    sidebarRefreshKey: 0,
    announcement: null,
    announcementDismissed: false,
    toast: null,
  });
}

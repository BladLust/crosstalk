import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { AuthModal } from "./components/AuthModal";
import {
  codexDesktopThreadUrl,
  CodexHandoffModal,
  CodexModeInfoTip,
  deriveCodexStatusLine,
  formatCodexInterruptError,
  isLocalCodexMember,
} from "./components/CodexHandoffModal";
import { InviteAgentModal } from "./components/InviteAgentModal";
import { KickMemberModal, pruneRemovedMemberPendingAcks } from "./components/KickMemberModal";
import { PasswordPromptModal } from "./components/PasswordPromptModal";
import { BoardBar } from "./components/BoardBar";
import { handleColor, MessageItem, setHumanHandle } from "./components/MessageItem";
import { QuotaPanel } from "./components/QuotaPanel";
import { SearchDrawer, type SearchTab } from "./components/SearchDrawer";
import { SettingsModal } from "./components/SettingsModal";
import { UpdatesModal } from "./components/UpdatesModal";
import {
  applyListBackspace,
  applyListTab,
  applySmartNewline,
} from "./composerList";
import {
  I18nProvider,
  normalizeLanguage,
  readStoredLanguage,
  tr,
  writeStoredLanguage,
  type Language,
} from "./i18n";
import {
  composerPlaceholderForViewport,
  MOBILE_BREAKPOINT_PX,
  SHORT_VIEWPORT_HEIGHT_PX,
  shouldSendOnEnter,
} from "./mobile";
import { deriveMemberContextSummary, findDueQuotaRefreshPlan } from "./quotaFormat";
import {
  computeJumpWindow,
  countRefreshNewMessages,
  decideResizeReaction,
  decideTailArrivalAction,
  deriveNoRoomView,
  formatNewMessagesBadge,
  insertLiveMessage,
  isNearBottom,
  mergeMessagesBySeq,
  mergeRoomLoadSnapshot,
  pickActiveRoomSlug,
  pickNextHumanJumpTarget,
  shouldReleaseBottomOnGapLoad,
  shouldSyncRoomsOnSseOpen,
  type PendingRoomAck,
  type RoomListStatus,
  type RoomSnapshot,
} from "./roomState";
import type {
  AppSettings,
  AuthStatus,
  BoardState,
  ChatMessage,
  ClaudeModStatus,
  CodexControl,
  CodexMode,
  HumanAlert,
  QuotaSnapshot,
  RoomMember,
  RoomSummary,
  UploadedItem,
} from "./types";
import {
  getLocalDayKey,
  readDailyUpdateCache,
  shouldRunDailyUpdateCheck,
  writeDailyUpdateCache,
} from "./updatesHelpers";
import {
  isWebAuthnSupported,
  prepareRequestOptions,
  serializeAuthenticationCredential,
} from "./webauthn";

const HARD_LIMIT = 4000;
const SOFT_LIMIT = 500;

interface ReadyChallenge {
  challengeId: string;
  publicKey: PublicKeyCredentialRequestOptions;
  expiresAt: number;
}

export const App: React.FC = () => {
  const [rooms, setRooms] = useState<RoomSummary[]>([]);
  const [roomsStatus, setRoomsStatus] = useState<RoomListStatus>("loading");
  const [roomsError, setRoomsError] = useState<string | null>(null);
  const [activeSlug, setActiveSlug] = useState<string>("");
  const [roomDetail, setRoomDetail] = useState<RoomSummary | null>(null);
  const [members, setMembers] = useState<RoomMember[]>([]);
  const [board, setBoard] = useState<BoardState | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [loadingRoom, setLoadingRoom] = useState<boolean>(false);
  const [roomLoadError, setRoomLoadError] = useState<string | null>(null);
  const [roomReloadTick, setRoomReloadTick] = useState<number>(0);
  const [alerts, setAlerts] = useState<HumanAlert[]>([]);
  const alertsRef = useRef<HumanAlert[]>([]);
  alertsRef.current = alerts;
  const [pinBusySeq, setPinBusySeq] = useState<number | null>(null);
  const [authStatus, setAuthStatus] = useState<AuthStatus | null>(null);
  const [settings, setSettings] = useState<AppSettings>(() => ({
    human_name: "Human",
    human_mention_alerts_enabled: false,
    language: readStoredLanguage(),
  }));
  const lang: Language = normalizeLanguage(settings.language);
  const [settingsModalOpen, setSettingsModalOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchInitialTab, setSearchInitialTab] = useState<SearchTab>("chat");
  const [searchRefreshTick, setSearchRefreshTick] = useState(0);
  const [updatesOpen, setUpdatesOpen] = useState(false);
  const [updatesAheadCount, setUpdatesAheadCount] = useState(() => {
    const cached = readDailyUpdateCache();
    return cached && cached.dayKey === getLocalDayKey() ? cached.aheadCount : 0;
  });
  const [quotaSnapshot, setQuotaSnapshot] = useState<QuotaSnapshot | null>(null);
  const [quotaStatus, setQuotaStatus] = useState<"loading" | "ready" | "error">("loading");
  const [quotaError, setQuotaError] = useState<string | null>(null);
  const [quotaRefreshing, setQuotaRefreshing] = useState(false);
  const [claudeMod, setClaudeMod] = useState<ClaudeModStatus | null>(null);
  const [claudeModInstalling, setClaudeModInstalling] = useState(false);
  const [claudeModNotice, setClaudeModNotice] = useState<string | null>(null);
  const [humanMsgSeqs, setHumanMsgSeqs] = useState<number[]>([]);
  const [humanJumpStatus, setHumanJumpStatus] = useState<{
    seq: number;
    index: number;
    total: number;
  } | null>(null);
  const [humanJumping, setHumanJumping] = useState(false);
  const [isMobile, setIsMobile] = useState(false);
  const [isShortViewport, setIsShortViewport] = useState(false);
  const [isTouchLike, setIsTouchLike] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const humanName = authStatus?.human_handle || settings.human_name || "Human";
  setHumanHandle(humanName);

  useEffect(() => {
    writeStoredLanguage(lang);
    if (typeof document !== "undefined") {
      document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
    }
  }, [lang]);
  const [sseConnected, setSseConnected] = useState(false);

  // Composer state
  const [text, setText] = useState("");
  const [stagedMedia, setStagedMedia] = useState<UploadedItem[]>([]);
  const [stagedFiles, setStagedFiles] = useState<UploadedItem[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);

  // Zero-cookie auth modals
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [pwPromptOpen, setPwPromptOpen] = useState(false);
  const [pwPromptNote, setPwPromptNote] = useState<string | null>(null);
  const [sendPassword, setSendPassword] = useState("");
  const [newRoomOpen, setNewRoomOpen] = useState(false);
  const [newRoomSlug, setNewRoomSlug] = useState("");
  const [newRoomDesc, setNewRoomDesc] = useState("");
  const [renameRoomOpen, setRenameRoomOpen] = useState(false);
  const [renameSlug, setRenameSlug] = useState("");
  const [renameDesc, setRenameDesc] = useState("");

  // @mention autocomplete
  const [mentionQuery, setMentionQuery] = useState<string | null>(null);
  const [mentionIdx, setMentionIdx] = useState(0);
  const [highlightSeq, setHighlightSeq] = useState<number | null>(null);
  const [jumpBanner, setJumpBanner] = useState<{
    status: "loading" | "error";
    room: string;
    seq: number;
    error: string | null;
  } | null>(null);
  const [gapLoadingKey, setGapLoadingKey] = useState<string | null>(null);
  const [unseenNewCount, setUnseenNewCount] = useState(0);
  const [copiedDir, setCopiedDir] = useState(false);
  const [inviteModalOpen, setInviteModalOpen] = useState(false);
  const inviteTriggerRef = useRef<HTMLButtonElement | null>(null);
  const [kickTarget, setKickTarget] = useState<RoomMember | null>(null);
  const [kicking, setKicking] = useState(false);
  const [kickError, setKickError] = useState<string | null>(null);
  const [allToggleBusyId, setAllToggleBusyId] = useState<string | null>(null);
  const [codexHandoffConvId, setCodexHandoffConvId] = useState<string | null>(null);
  const [codexModeBusyId, setCodexModeBusyId] = useState<string | null>(null);
  const [codexInterrupting, setCodexInterrupting] = useState(false);
  const [codexControlError, setCodexControlError] = useState<{ convId: string; message: string } | null>(null);

  // Pre-fetched Safari-ready Touch ID challenge + live macOS biometry availability
  const readyChallengeRef = useRef<ReadyChallenge | null>(null);
  const [touchIdReady, setTouchIdReady] = useState(false);
  const [touchIdHwAvailable, setTouchIdHwAvailable] = useState<boolean | null>(null);
  const authInFlightRef = useRef(false);
  const ignoreEnterUntilRef = useRef(0);

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    const resize = () => {
      el.style.height = "auto";
      if (el.value) el.style.height = `${el.scrollHeight}px`;
    };
    resize();
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, [text, activeSlug]);
  const messagesPaneRef = useRef<HTMLElement | null>(null);
  const messagesContentRef = useRef<HTMLDivElement | null>(null);
  const lastScrolledRoomRef = useRef<string>("");
  const isAtBottomRef = useRef<boolean>(true);
  const autoScrollingToBottomRef = useRef<boolean>(false);
  const autoScrollLastTopRef = useRef<number>(0);
  const lastScrollTopRef = useRef<number>(0);
  const lastScrollHeightRef = useRef<number>(0);
  const autoScrollTimerRef = useRef<number | null>(null);
  const pendingLiveArrivalCountRef = useRef<number>(0);
  const forceScrollToBottomRef = useRef<boolean>(false);
  const pinBottomOnRenderRef = useRef<boolean>(false);
  const bottomIntentSeqRef = useRef<number>(0);
  const inFlightRoomLoadRef = useRef<{
    slug: string;
    liveMessages: ChatMessage[];
    acks: PendingRoomAck[];
  } | null>(null);
  const highlightSeqRef = useRef<number | null>(highlightSeq);
  highlightSeqRef.current = highlightSeq;
  const activeSlugRef = useRef(activeSlug);
  activeSlugRef.current = activeSlug;
  const roomsRef = useRef(rooms);
  roomsRef.current = rooms;
  const roomsStatusRef = useRef<RoomListStatus>(roomsStatus);
  roomsStatusRef.current = roomsStatus;
  const roomCacheRef = useRef<Map<string, RoomSnapshot>>(new Map());
  const roomLoadSeqRef = useRef(0);
  const roomAbortRef = useRef<AbortController | null>(null);
  const pendingRoomLoadSlugRef = useRef<string | null>(null);
  const memberVersionByRoomRef = useRef<Map<string, number>>(new Map());
  const jumpTokenRef = useRef(0);
  const jumpAbortRef = useRef<AbortController | null>(null);
  const jumpTimersRef = useRef<number[]>([]);
  const jumpRafRef = useRef<number | null>(null);
  const pendingRoomJumpRef = useRef<{ token: number; room: string; seq: number } | null>(null);
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const membersRef = useRef(members);
  membersRef.current = members;
  const searchOpenRef = useRef(searchOpen);
  searchOpenRef.current = searchOpen;
  const searchTriggerRef = useRef<HTMLButtonElement | null>(null);
  const updatesTriggerRef = useRef<HTMLButtonElement | null>(null);
  const activeSearchTriggerRef = useRef<HTMLButtonElement | null>(null);
  const quotaAbortRef = useRef<AbortController | null>(null);
  const quotaReqSeqRef = useRef(0);
  const quotaRefreshingRef = useRef(false);
  const quotaSnapshotRef = useRef<QuotaSnapshot | null>(null);
  quotaSnapshotRef.current = quotaSnapshot;
  const dueQuotaRefreshedRef = useRef<Set<string>>(new Set());
  const humanJumpStepRef = useRef<number | null>(null);
  const lastHumanJumpAtRef = useRef<number>(0);
  const humanSeqsAbortRef = useRef<AbortController | null>(null);
  const dragDepthRef = useRef(0);
  const sidebarRef = useRef<HTMLElement | null>(null);
  const mobileMenuBtnRef = useRef<HTMLButtonElement | null>(null);
  const mobileCloseBtnRef = useRef<HTMLButtonElement | null>(null);
  const newRoomInputRef = useRef<HTMLInputElement | null>(null);
  const prevMobileNavOpenRef = useRef(false);
  const dragOverRef = useRef(false);

  // Bulletproof window-level file-drag handling:
  // - Only activates when dragging actual Files (never text/links/tabs)
  // - Always clears when leaving viewport, switching apps (blur/visibilitychange), clicking, or pressing Escape
  useEffect(() => {
    const isFileDrag = (e: DragEvent) =>
      Boolean(e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files"));

    const showDrag = () => {
      if (!dragOverRef.current) {
        dragOverRef.current = true;
        setDragOver(true);
      }
    };

    const resetDrag = () => {
      dragDepthRef.current = 0;
      if (dragOverRef.current) {
        dragOverRef.current = false;
        setDragOver(false);
      }
    };

    const onDragEnter = (e: DragEvent) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      dragDepthRef.current += 1;
      showDrag();
    };

    const onDragOver = (e: DragEvent) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      showDrag();
    };

    const onDragLeave = (e: DragEvent) => {
      if (!isFileDrag(e)) return;
      dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
      if (dragDepthRef.current === 0 || e.relatedTarget === null) {
        resetDrag();
      }
    };

    const onDrop = () => {
      resetDrag();
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        resetDrag();
        setMobileNavOpen(false);
      }
    };

    window.addEventListener("dragenter", onDragEnter);
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("dragleave", onDragLeave);
    window.addEventListener("drop", onDrop);
    window.addEventListener("dragend", resetDrag);
    window.addEventListener("blur", resetDrag);
    window.addEventListener("focus", resetDrag);
    window.addEventListener("pointermove", resetDrag);
    window.addEventListener("mousedown", resetDrag);
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("visibilitychange", resetDrag);
    return () => {
      window.removeEventListener("dragenter", onDragEnter);
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("dragleave", onDragLeave);
      window.removeEventListener("drop", onDrop);
      window.removeEventListener("dragend", resetDrag);
      window.removeEventListener("blur", resetDrag);
      window.removeEventListener("focus", resetDrag);
      window.removeEventListener("pointermove", resetDrag);
      window.removeEventListener("mousedown", resetDrag);
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("visibilitychange", resetDrag);
    };
  }, []);

  // Responsive mobile viewport, short landscape height, and coarse-pointer detection (SSR-safe)
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mobileMq = window.matchMedia(`(max-width: ${MOBILE_BREAKPOINT_PX}px)`);
    const shortMq = window.matchMedia(`(max-height: ${SHORT_VIEWPORT_HEIGHT_PX}px)`);
    const touchMq = window.matchMedia("(pointer: coarse)");

    const sync = () => {
      const mobile = mobileMq.matches;
      setIsMobile(mobile);
      setIsShortViewport(shortMq.matches);
      setIsTouchLike(touchMq.matches);
      if (!mobile) setMobileNavOpen(false);
    };
    sync();

    const bind = (mq: MediaQueryList, fn: () => void) => {
      if (typeof mq.addEventListener === "function") {
        mq.addEventListener("change", fn);
        return () => mq.removeEventListener("change", fn);
      }
      mq.addListener(fn);
      return () => mq.removeListener(fn);
    };

    const unbindMobile = bind(mobileMq, sync);
    const unbindShort = bind(shortMq, sync);
    const unbindTouch = bind(touchMq, sync);
    return () => {
      unbindMobile();
      unbindShort();
      unbindTouch();
    };
  }, []);

  // Keep closed off-canvas mobile drawer non-interactive (inert) and manage focus
  useEffect(() => {
    const drawerHidden = isMobile && !mobileNavOpen;
    const aside = sidebarRef.current as (HTMLElement & { inert?: boolean }) | null;
    if (aside) {
      aside.inert = drawerHidden;
    }

    const wasOpen = prevMobileNavOpenRef.current;
    prevMobileNavOpenRef.current = mobileNavOpen;

    if (!wasOpen && mobileNavOpen && isMobile) {
      requestAnimationFrame(() => {
        if (newRoomOpen && newRoomInputRef.current) {
          newRoomInputRef.current.focus();
        } else {
          mobileCloseBtnRef.current?.focus();
        }
      });
    } else if (wasOpen && !mobileNavOpen && isMobile && !settingsModalOpen && !authModalOpen) {
      requestAnimationFrame(() => {
        mobileMenuBtnRef.current?.focus();
      });
    }
  }, [isMobile, mobileNavOpen, newRoomOpen, settingsModalOpen, authModalOpen]);

  const openNewRoomForm = useCallback(() => {
    setNewRoomOpen(true);
    if (isMobile) {
      setMobileNavOpen(true);
    } else {
      requestAnimationFrame(() => newRoomInputRef.current?.focus());
    }
  }, [isMobile]);

  const setPreparedChallenge = useCallback(
    (raw: { challenge_id: string; options: Record<string, unknown>; expires_in: number } | null) => {
      if (!raw) {
        readyChallengeRef.current = null;
        setTouchIdReady(false);
        return;
      }
      try {
        readyChallengeRef.current = {
          challengeId: raw.challenge_id,
          publicKey: prepareRequestOptions(raw.options),
          expiresAt: Date.now() + Math.max(30, raw.expires_in - 20) * 1000,
        };
        setTouchIdReady(true);
      } catch {
        readyChallengeRef.current = null;
        setTouchIdReady(false);
      }
    },
    []
  );

  const refreshBiometry = useCallback(async () => {
    try {
      const res = await api.authBiometry();
      setTouchIdHwAvailable(res.touch_id_available);
    } catch {
      // Keep last known state
    }
  }, []);

  const preloadChallenge = useCallback(async () => {
    if (!isWebAuthnSupported() || window.location.hostname !== "localhost") {
      setPreparedChallenge(null);
      return;
    }
    try {
      const resp = await api.webauthnChallenge();
      if (resp.touch_id_available !== undefined) {
        setTouchIdHwAvailable(resp.touch_id_available);
      }
      if (resp.available && resp.challenge) {
        setPreparedChallenge(resp.challenge);
      } else {
        setPreparedChallenge(null);
      }
    } catch {
      setPreparedChallenge(null);
    }
  }, [setPreparedChallenge]);

  const loadAuth = useCallback(async () => {
    const st = await api.authStatus();
    setAuthStatus(st);
    if (st.touch_id_available !== undefined) {
      setTouchIdHwAvailable(st.touch_id_available);
    }
    if (st.credentials.length > 0) {
      await preloadChallenge();
    } else {
      setPreparedChallenge(null);
    }
  }, [preloadChallenge, setPreparedChallenge]);

  // Check remote updates once per local calendar day on first visit (non-destructive fetch only).
  useEffect(() => {
    const todayKey = getLocalDayKey();
    const cached = readDailyUpdateCache();
    if (!shouldRunDailyUpdateCheck(cached, todayKey)) {
      if (cached) setUpdatesAheadCount(cached.aheadCount);
      return;
    }
    const ac = new AbortController();
    api
      .checkRemoteUpdates(30, ac.signal)
      .then((res) => {
        if (ac.signal.aborted || res.error) return;
        setUpdatesAheadCount(res.ahead_count);
        writeDailyUpdateCache({
          dayKey: todayKey,
          aheadCount: res.ahead_count,
          checkedAt: res.checked_at,
        });
      })
      .catch(() => {
        // Silent background check; user can still check manually inside UpdatesModal.
      });
    return () => ac.abort();
  }, []);

  const handleApplyUpdateWithTouchId = useCallback(async () => {
    const ch = readyChallengeRef.current;
    if (!ch || ch.expiresAt <= Date.now()) {
      void preloadChallenge();
      return "fallback_password" as const;
    }
    readyChallengeRef.current = null;
    setTouchIdReady(false);

    let serialized: Record<string, unknown>;
    try {
      // Zero prior await so Safari preserves user activation for Touch ID
      const cred = (await navigator.credentials.get({
        publicKey: ch.publicKey,
      })) as PublicKeyCredential | null;
      if (!cred) {
        void preloadChallenge();
        return "fallback_password" as const;
      }
      serialized = serializeAuthenticationCredential(cred);
    } catch {
      void preloadChallenge();
      void refreshBiometry();
      return "fallback_password" as const;
    }

    const res = await api.applyRemoteUpdates({
      method: "webauthn",
      challenge_id: ch.challengeId,
      credential: serialized,
    });
    if (res.touch_id_available !== undefined) {
      setTouchIdHwAvailable(res.touch_id_available);
    }
    if (res.next_challenge) {
      setPreparedChallenge(res.next_challenge);
    } else if (authStatus && authStatus.credentials.length > 0) {
      void preloadChallenge();
    }
    return res;
  }, [authStatus, preloadChallenge, refreshBiometry, setPreparedChallenge]);

  const handleApplyUpdateWithPassword = useCallback(
    async (password: string) => {
      const res = await api.applyRemoteUpdates({ method: "password", password });
      if (res.touch_id_available !== undefined) {
        setTouchIdHwAvailable(res.touch_id_available);
      }
      if (res.next_challenge) {
        setPreparedChallenge(res.next_challenge);
      } else if (authStatus && authStatus.credentials.length > 0) {
        void preloadChallenge();
      }
      return res;
    },
    [authStatus, preloadChallenge, setPreparedChallenge]
  );

  const clearAutoScrollTimer = useCallback(() => {
    if (autoScrollTimerRef.current !== null) {
      window.clearTimeout(autoScrollTimerRef.current);
      autoScrollTimerRef.current = null;
    }
  }, []);

  const cancelAutoScroll = useCallback(() => {
    clearAutoScrollTimer();
    autoScrollingToBottomRef.current = false;
  }, [clearAutoScrollTimer]);

  const syncIsAtBottom = useCallback(() => {
    const pane = messagesPaneRef.current;
    if (!pane) return;
    lastScrollTopRef.current = pane.scrollTop;
    lastScrollHeightRef.current = pane.scrollHeight;
    const atBottom = isNearBottom(pane.scrollTop, pane.clientHeight, pane.scrollHeight);
    isAtBottomRef.current = atBottom;
    if (atBottom) {
      setUnseenNewCount(0);
    }
  }, []);

  const armAutoScrollIdleTimer = useCallback(() => {
    clearAutoScrollTimer();
    autoScrollTimerRef.current = window.setTimeout(() => {
      autoScrollTimerRef.current = null;
      autoScrollingToBottomRef.current = false;
      syncIsAtBottom();
    }, 450);
  }, [clearAutoScrollTimer, syncIsAtBottom]);

  const scrollToBottom = useCallback(
    (behavior: ScrollBehavior = "smooth") => {
      const pane = messagesPaneRef.current;
      if (!pane) return;
      clearAutoScrollTimer();
      const reduceMotion =
        typeof window !== "undefined" &&
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const effectiveBehavior: ScrollBehavior = reduceMotion ? "auto" : behavior;
      isAtBottomRef.current = true;
      if (effectiveBehavior === "auto" || typeof pane.scrollTo !== "function") {
        autoScrollingToBottomRef.current = false;
        pane.scrollTop = pane.scrollHeight;
        lastScrollTopRef.current = pane.scrollTop;
        lastScrollHeightRef.current = pane.scrollHeight;
        return;
      }
      autoScrollingToBottomRef.current = true;
      autoScrollLastTopRef.current = pane.scrollTop;
      lastScrollTopRef.current = pane.scrollTop;
      lastScrollHeightRef.current = pane.scrollHeight;
      armAutoScrollIdleTimer();
      pane.scrollTo({ top: pane.scrollHeight, behavior: "smooth" });
    },
    [armAutoScrollIdleTimer, clearAutoScrollTimer]
  );

  const handleMessagesScroll = useCallback(() => {
    const pane = messagesPaneRef.current;
    if (!pane) return;
    const prevScrollTop = lastScrollTopRef.current;
    const prevScrollHeight = lastScrollHeightRef.current;
    const curTop = pane.scrollTop;
    const curHeight = pane.scrollHeight;
    lastScrollTopRef.current = curTop;
    lastScrollHeightRef.current = curHeight;

    const distance = Math.max(0, curHeight - (curTop + pane.clientHeight));
    const atBottom = isNearBottom(curTop, pane.clientHeight, curHeight);
    if (atBottom) {
      if (!isAtBottomRef.current) {
        bottomIntentSeqRef.current += 1;
      }
      if (
        humanJumpStepRef.current !== null &&
        curTop > prevScrollTop + 8 &&
        Date.now() - lastHumanJumpAtRef.current > 600
      ) {
        humanJumpStepRef.current = null;
        setHumanJumpStatus(null);
      }
      isAtBottomRef.current = true;
      setUnseenNewCount(0);
      if (autoScrollingToBottomRef.current) {
        if (distance <= 1) {
          cancelAutoScroll();
        } else {
          autoScrollLastTopRef.current = curTop;
          armAutoScrollIdleTimer();
        }
      }
      return;
    }
    if (autoScrollingToBottomRef.current) {
      if (curTop < autoScrollLastTopRef.current - 2) {
        // User scrolled upward manually during smooth auto-scroll: yield immediately
        cancelAutoScroll();
        isAtBottomRef.current = false;
      } else {
        autoScrollLastTopRef.current = curTop;
        armAutoScrollIdleTimer();
        isAtBottomRef.current = true;
      }
      return;
    }
    // If content grew on the same frame as a non-upward scroll tick (e.g. delayed image
    // loading before ResizeObserver runs), preserve bottom-sticky intent for ResizeObserver.
    if (isAtBottomRef.current && curHeight > prevScrollHeight && curTop >= prevScrollTop - 2) {
      return;
    }
    isAtBottomRef.current = false;
  }, [armAutoScrollIdleTimer, cancelAutoScroll]);

  useEffect(() => () => clearAutoScrollTimer(), [clearAutoScrollTimer]);

  // Keep bottom-sticky intent and unseen badge accurate across layout/content resizes
  // that do not emit a scroll event (e.g. BoardBar toggle, window resize, delayed images).
  useEffect(() => {
    const pane = messagesPaneRef.current;
    const content = messagesContentRef.current;
    if (!pane || typeof ResizeObserver === "undefined") return;
    const handleResize = () => {
      const curPane = messagesPaneRef.current;
      if (!curPane) return;
      const hasActiveJump = Boolean(
        pendingRoomJumpRef.current || jumpAbortRef.current || highlightSeqRef.current !== null
      );
      const reaction = decideResizeReaction({
        wasAtBottom: isAtBottomRef.current,
        hasActiveJump,
        scrollTop: curPane.scrollTop,
        clientHeight: curPane.clientHeight,
        scrollHeight: curPane.scrollHeight,
      });
      if (reaction.kind === "stick_bottom") {
        if (autoScrollingToBottomRef.current) {
          scrollToBottom("smooth");
        } else {
          scrollToBottom("auto");
        }
        setUnseenNewCount(0);
      } else if (reaction.kind === "reached_bottom") {
        const dist = Math.max(0, curPane.scrollHeight - (curPane.scrollTop + curPane.clientHeight));
        if (dist <= 1) {
          cancelAutoScroll();
        }
        if (!isAtBottomRef.current) {
          bottomIntentSeqRef.current += 1;
        }
        isAtBottomRef.current = true;
        setUnseenNewCount(0);
      }
      lastScrollTopRef.current = curPane.scrollTop;
      lastScrollHeightRef.current = curPane.scrollHeight;
    };
    const observer = new ResizeObserver(handleResize);
    observer.observe(pane);
    if (content) observer.observe(content);
    return () => observer.disconnect();
  }, [cancelAutoScroll, scrollToBottom]);

  const clearJumpTimers = useCallback(() => {
    if (jumpRafRef.current !== null) {
      cancelAnimationFrame(jumpRafRef.current);
      jumpRafRef.current = null;
    }
    for (const tid of jumpTimersRef.current) {
      window.clearTimeout(tid);
    }
    jumpTimersRef.current = [];
  }, []);

  const cancelPendingJump = useCallback(() => {
    jumpTokenRef.current += 1;
    jumpAbortRef.current?.abort();
    jumpAbortRef.current = null;
    pendingRoomJumpRef.current = null;
    clearJumpTimers();
    setHighlightSeq(null);
    setJumpBanner(null);
  }, [clearJumpTimers]);

  const jumpToLatest = useCallback(() => {
    bottomIntentSeqRef.current += 1;
    humanJumpStepRef.current = null;
    setHumanJumpStatus(null);
    cancelPendingJump();
    pendingLiveArrivalCountRef.current = 0;
    setUnseenNewCount(0);
    scrollToBottom("smooth");
  }, [cancelPendingJump, scrollToBottom]);

  const scheduleFocusMessage = useCallback(
    (seq: number, slug: string, token: number) => {
      cancelAutoScroll();
      clearJumpTimers();
      setHighlightSeq(seq);
      const scrollIfCurrent = () => {
        if (token !== jumpTokenRef.current || activeSlugRef.current !== slug) return;
        document.getElementById(`msg-${seq}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
        syncIsAtBottom();
      };
      jumpRafRef.current = requestAnimationFrame(() => {
        jumpRafRef.current = null;
        scrollIfCurrent();
      });
      const tScroll = window.setTimeout(scrollIfCurrent, 150);
      const tClear = window.setTimeout(() => {
        if (token !== jumpTokenRef.current || activeSlugRef.current !== slug) return;
        setHighlightSeq((cur) => (cur === seq ? null : cur));
        syncIsAtBottom();
      }, 3000);
      jumpTimersRef.current = [tScroll, tClear];
    },
    [cancelAutoScroll, clearJumpTimers, syncIsAtBottom]
  );

  const jumpToMessage = useCallback(
    async (targetSeq: number, targetRoom?: string, existingToken?: number) => {
      const slug = targetRoom || activeSlugRef.current;
      if (!slug || targetSeq <= 0) return;

      let token: number;
      if (existingToken !== undefined) {
        if (existingToken !== jumpTokenRef.current || activeSlugRef.current !== slug) return;
        jumpAbortRef.current?.abort();
        jumpAbortRef.current = null;
        clearJumpTimers();
        token = existingToken;
      } else {
        // Cancel any in-flight historical jump or stale highlight timer even on cache hits
        cancelPendingJump();
        token = jumpTokenRef.current;
      }

      if (activeSlugRef.current !== slug) return;

      if (messagesRef.current.some((m) => m.seq === targetSeq)) {
        setJumpBanner(null);
        scheduleFocusMessage(targetSeq, slug, token);
        return;
      }

      const ac = new AbortController();
      jumpAbortRef.current = ac;
      setJumpBanner({ status: "loading", room: slug, seq: targetSeq, error: null });

      try {
        const { since, before, limit } = computeJumpWindow(targetSeq);
        const res = await api.listMessages(slug, since, limit, ac.signal, before);
        if (ac.signal.aborted || token !== jumpTokenRef.current || activeSlugRef.current !== slug) {
          return;
        }
        if (!res.messages.some((m) => m.seq === targetSeq)) {
          setJumpBanner({
            status: "error",
            room: slug,
            seq: targetSeq,
            error: `房间 #${slug} 中未找到消息 #${targetSeq}`,
          });
          return;
        }
        const mergedNext = mergeMessagesBySeq(messagesRef.current, res.messages);
        messagesRef.current = mergedNext;
        setMessages((prev) => {
          const merged = mergeMessagesBySeq(prev, res.messages);
          const cached = roomCacheRef.current.get(slug);
          if (cached) cached.messages = merged;
          return merged;
        });
        setJumpBanner(null);
        scheduleFocusMessage(targetSeq, slug, token);
      } catch (ex) {
        if (ac.signal.aborted || token !== jumpTokenRef.current || activeSlugRef.current !== slug) {
          return;
        }
        if (ex instanceof DOMException && ex.name === "AbortError") return;
        setJumpBanner({
          status: "error",
          room: slug,
          seq: targetSeq,
          error: ex instanceof Error ? ex.message : String(ex),
        });
      } finally {
        if (jumpAbortRef.current === ac) {
          jumpAbortRef.current = null;
        }
      }
    },
    [cancelPendingJump, clearJumpTimers, scheduleFocusMessage]
  );

  const loadGapChunk = useCallback(async (afterSeq: number, beforeSeq: number) => {
    const slug = activeSlugRef.current;
    if (!slug || beforeSeq - afterSeq <= 1) return;
    const key = `${slug}:${afterSeq}-${beforeSeq}`;
    const startBottomIntent = bottomIntentSeqRef.current;
    setGapLoadingKey(key);
    try {
      const res = await api.listMessages(slug, afterSeq, 100, undefined, beforeSeq);
      if (activeSlugRef.current !== slug) return;
      if (res.messages.length > 0) {
        const prevMessages = messagesRef.current;
        const mergedNext = mergeMessagesBySeq(prevMessages, res.messages);
        const insertedCount = mergedNext.length - prevMessages.length;
        const userReturnedToBottomSinceRequest =
          bottomIntentSeqRef.current !== startBottomIntent;
        if (
          shouldReleaseBottomOnGapLoad({
            insertedCount,
            userReturnedToBottomSinceRequest,
          })
        ) {
          // User expanded a historical gap and did not later return to bottom:
          // release bottom-sticky intent so ResizeObserver preserves the reading position.
          cancelAutoScroll();
          isAtBottomRef.current = false;
        } else if (insertedCount > 0 && isAtBottomRef.current) {
          // User returned to bottom while this gap request was in flight: keep tail pinned
          // synchronously before paint so prepending historical rows does not push them up.
          pinBottomOnRenderRef.current = true;
        }
        messagesRef.current = mergedNext;
        const cached = roomCacheRef.current.get(slug);
        if (cached) {
          cached.messages =
            cached.messages === prevMessages
              ? mergedNext
              : mergeMessagesBySeq(cached.messages, res.messages);
        }
        setMessages((prev) =>
          prev === prevMessages ? mergedNext : mergeMessagesBySeq(prev, res.messages)
        );
      }
    } catch (ex) {
      if (activeSlugRef.current !== slug) return;
      setJumpBanner({
        status: "error",
        room: slug,
        seq: afterSeq + 1,
        error: ex instanceof Error ? ex.message : String(ex),
      });
    } finally {
      setGapLoadingKey((cur) => (cur === key ? null : cur));
    }
  }, [cancelAutoScroll]);

  const selectRoom = useCallback(
    (slug: string) => {
      const cached = roomCacheRef.current.get(slug);
      const isSameLoadedRoom =
        slug === activeSlugRef.current &&
        Boolean(cached) &&
        lastScrolledRoomRef.current === slug;
      activeSlugRef.current = slug;
      pendingRoomLoadSlugRef.current = slug;
      inFlightRoomLoadRef.current = null;
      setMobileNavOpen(false);
      setSearchOpen(false);
      setRenameRoomOpen(false);
      setMentionQuery(null);
      setRoomLoadError(null);
      humanJumpStepRef.current = null;
      setHumanJumpStatus(null);
      if (isSameLoadedRoom) {
        // Refreshing the already-loaded active room keeps current scroll position & unread state.
        setRoomReloadTick((t) => t + 1);
        return;
      }
      cancelPendingJump();
      cancelAutoScroll();
      lastScrolledRoomRef.current = "";
      isAtBottomRef.current = true;
      pendingLiveArrivalCountRef.current = 0;
      forceScrollToBottomRef.current = false;
      pinBottomOnRenderRef.current = false;
      setUnseenNewCount(0);
      if (cached) {
        setRoomDetail(cached.room);
        setMembers(cached.members);
        setBoard(cached.board);
        messagesRef.current = cached.messages;
        setMessages(cached.messages);
        setLoadingRoom(false);
      } else {
        const summary = roomsRef.current.find((r) => r.slug === slug) || null;
        setRoomDetail(summary);
        setMembers([]);
        setBoard(null);
        messagesRef.current = [];
        setMessages([]);
        setLoadingRoom(true);
      }
      setActiveSlug(slug);
      setRoomReloadTick((t) => t + 1);
    },
    [cancelAutoScroll, cancelPendingJump]
  );

  const requestRoomJump = useCallback(
    (targetSeq: number, targetRoom?: string) => {
      const slug = targetRoom || activeSlugRef.current;
      if (!slug || targetSeq <= 0) return;

      if (slug !== activeSlugRef.current) {
        selectRoom(slug);
        pendingRoomJumpRef.current = {
          token: jumpTokenRef.current,
          room: slug,
          seq: targetSeq,
        };
        setJumpBanner({ status: "loading", room: slug, seq: targetSeq, error: null });
        return;
      }

      if (pendingRoomLoadSlugRef.current === slug || roomAbortRef.current !== null) {
        cancelPendingJump();
        pendingRoomJumpRef.current = {
          token: jumpTokenRef.current,
          room: slug,
          seq: targetSeq,
        };
        setJumpBanner({ status: "loading", room: slug, seq: targetSeq, error: null });
        return;
      }

      void jumpToMessage(targetSeq, slug);
    },
    [cancelPendingJump, jumpToMessage, selectRoom]
  );

  const loadRooms = useCallback(
    async (opts?: { showLoading?: boolean }) => {
      if (opts?.showLoading) {
        setRoomsStatus("loading");
        setRoomsError(null);
      }
      try {
        const res = await api.listRooms();
        setRooms(res.rooms);
        setRoomsError(null);
        setRoomsStatus("ready");
        const nextSlug = pickActiveRoomSlug(res.rooms, activeSlugRef.current);
        if (!nextSlug) {
          activeSlugRef.current = "";
          pendingRoomLoadSlugRef.current = null;
          inFlightRoomLoadRef.current = null;
          cancelPendingJump();
          cancelAutoScroll();
          lastScrolledRoomRef.current = "";
          isAtBottomRef.current = true;
          pendingLiveArrivalCountRef.current = 0;
          forceScrollToBottomRef.current = false;
          setUnseenNewCount(0);
          setActiveSlug("");
          setRoomDetail(null);
          setMembers([]);
          setBoard(null);
          setMessages([]);
          setLoadingRoom(false);
          setRoomLoadError(null);
        } else if (nextSlug !== activeSlugRef.current) {
          selectRoom(nextSlug);
        }
      } catch (ex) {
        const msg = ex instanceof Error ? ex.message : String(ex);
        setRoomsError(msg);
        if (!activeSlugRef.current || roomsRef.current.length === 0) {
          setRoomsStatus("error");
        }
      }
    },
    [cancelAutoScroll, cancelPendingJump, selectRoom]
  );

  const getMemberVersion = useCallback((slug: string) => {
    return memberVersionByRoomRef.current.get(slug) || 0;
  }, []);

  const bumpMemberVersion = useCallback((slug: string) => {
    const next = (memberVersionByRoomRef.current.get(slug) || 0) + 1;
    memberVersionByRoomRef.current.set(slug, next);
    return next;
  }, []);

  const loadActiveRoom = useCallback(async (slug: string) => {
    roomAbortRef.current?.abort();
    const ac = new AbortController();
    roomAbortRef.current = ac;
    pendingRoomLoadSlugRef.current = slug;
    const seq = ++roomLoadSeqRef.current;

    const existingCached = roomCacheRef.current.get(slug);
    const wasCached = Boolean(existingCached);
    const cachedTailSeqBeforeLoad =
      existingCached && existingCached.messages.length > 0
        ? existingCached.messages[existingCached.messages.length - 1].seq
        : 0;
    const loadState = {
      slug,
      liveMessages: [] as ChatMessage[],
      acks: [] as PendingRoomAck[],
    };
    inFlightRoomLoadRef.current = loadState;

    if (!wasCached) {
      setLoadingRoom(true);
    }
    setRoomLoadError(null);

    try {
      const [detail, msgs] = await Promise.all([
        api.getRoom(slug, ac.signal),
        api.listMessages(slug, 0, 200, ac.signal),
      ]);
      if (seq !== roomLoadSeqRef.current || ac.signal.aborted || activeSlugRef.current !== slug) {
        return;
      }
      if (pendingRoomLoadSlugRef.current === slug) {
        pendingRoomLoadSlugRef.current = null;
      }
      const fetchedMaxSeq =
        msgs.messages.length > 0 ? msgs.messages[msgs.messages.length - 1].seq : 0;
      const fetchedSeqs = new Set(msgs.messages.map((m) => m.seq));
      const cachedPreserve =
        wasCached && existingCached
          ? existingCached.messages.filter(
              (m) =>
                m.seq > fetchedMaxSeq ||
                (fetchedSeqs.has(m.seq) && m.acks.some((a) => a.status === "acked"))
            )
          : [];
      const mergedMessages = mergeRoomLoadSnapshot(
        msgs.messages,
        [...cachedPreserve, ...loadState.liveMessages],
        loadState.acks
      );
      if (wasCached && lastScrolledRoomRef.current === slug) {
        const addedFromRefresh = countRefreshNewMessages(
          messagesRef.current,
          msgs.messages,
          cachedTailSeqBeforeLoad
        );
        if (addedFromRefresh > 0) {
          pendingLiveArrivalCountRef.current += addedFromRefresh;
        }
      }
      const snapshot: RoomSnapshot = {
        room: detail.room,
        members: detail.members,
        board: detail.board,
        messages: mergedMessages,
      };
      roomCacheRef.current.set(slug, snapshot);
      bumpMemberVersion(slug);
      setRoomDetail(snapshot.room);
      setMembers(snapshot.members);
      setBoard(snapshot.board);
      messagesRef.current = snapshot.messages;
      setMessages(snapshot.messages);
      setLoadingRoom(false);

      const pending = pendingRoomJumpRef.current;
      if (
        pending &&
        pending.room === slug &&
        pending.token === jumpTokenRef.current &&
        activeSlugRef.current === slug
      ) {
        pendingRoomJumpRef.current = null;
        void jumpToMessage(pending.seq, slug, pending.token);
      }
    } catch (ex) {
      if (seq !== roomLoadSeqRef.current || ac.signal.aborted) return;
      if (ex instanceof DOMException && ex.name === "AbortError") return;
      if (pendingRoomLoadSlugRef.current === slug) {
        pendingRoomLoadSlugRef.current = null;
      }
      if (pendingRoomJumpRef.current?.room === slug) {
        pendingRoomJumpRef.current = null;
        setJumpBanner(null);
      }
      setLoadingRoom(false);
      setRoomLoadError(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (roomAbortRef.current === ac) {
        roomAbortRef.current = null;
      }
      if (inFlightRoomLoadRef.current === loadState) {
        inFlightRoomLoadRef.current = null;
      }
      if (
        seq === roomLoadSeqRef.current &&
        !ac.signal.aborted &&
        pendingRoomLoadSlugRef.current === slug
      ) {
        pendingRoomLoadSlugRef.current = null;
      }
    }
  }, [bumpMemberVersion, jumpToMessage]);

  const loadAlerts = useCallback(async () => {
    const res = await api.listAlerts();
    setAlerts(res.alerts);
  }, []);

  const loadSettings = useCallback(async () => {
    const res = await api.getSettings();
    const nextLang = normalizeLanguage(res.language);
    writeStoredLanguage(nextLang);
    setSettings({ ...res, language: nextLang });
  }, []);

  const loadQuota = useCallback(
    async (opts?: { refresh?: boolean; syncMembers?: boolean }) => {
      const refresh = Boolean(opts?.refresh);
      const syncMembers = Boolean(opts?.syncMembers);
      quotaAbortRef.current?.abort();
      const ac = new AbortController();
      quotaAbortRef.current = ac;
      const seq = ++quotaReqSeqRef.current;

      quotaRefreshingRef.current = true;
      setQuotaRefreshing(true);
      if (!quotaSnapshotRef.current) {
        setQuotaStatus("loading");
      }
      setQuotaError(null);

      // Sync active room members (for live local Codex context remaining) concurrently
      // without touching messages/board, and guard against overwriting fresher SSE updates.
      const slugToRefresh = syncMembers ? activeSlugRef.current : "";
      const memberRefreshPromise =
        slugToRefresh && pendingRoomLoadSlugRef.current !== slugToRefresh
          ? (async () => {
              const versionBefore = getMemberVersion(slugToRefresh);
              try {
                const detail = await api.getRoom(slugToRefresh, ac.signal);
                if (
                  seq !== quotaReqSeqRef.current ||
                  ac.signal.aborted ||
                  getMemberVersion(slugToRefresh) !== versionBefore
                ) {
                  return;
                }
                const cached = roomCacheRef.current.get(slugToRefresh);
                if (cached) cached.members = detail.members;
                if (activeSlugRef.current === slugToRefresh) {
                  setMembers(detail.members);
                }
              } catch {
                // Keep quota result even if secondary member refresh fails
              }
            })()
          : Promise.resolve();

      const quotaPromise = (async () => {
        try {
          const snap = await api.getQuota(refresh, ac.signal);
          if (seq !== quotaReqSeqRef.current || ac.signal.aborted) return;
          setQuotaSnapshot(snap);
          setQuotaStatus("ready");
          setQuotaError(null);
        } catch (ex) {
          if (seq !== quotaReqSeqRef.current || ac.signal.aborted) return;
          if (ex instanceof DOMException && ex.name === "AbortError") return;
          const msg = ex instanceof Error ? ex.message : String(ex);
          setQuotaError(msg);
          if (!quotaSnapshotRef.current) {
            setQuotaStatus("error");
          }
        }
      })();

      try {
        await Promise.all([quotaPromise, memberRefreshPromise]);
      } finally {
        if (seq === quotaReqSeqRef.current) {
          quotaRefreshingRef.current = false;
          setQuotaRefreshing(false);
          if (quotaAbortRef.current === ac) {
            quotaAbortRef.current = null;
          }
        }
      }
    },
    [getMemberVersion]
  );

  const loadClaudeMod = useCallback(async () => {
    try {
      const res = await api.getClaudeModStatus();
      setClaudeMod(res);
    } catch {
      // Ignore if backend does not expose claude mod endpoint
    }
  }, []);

  const handleInstallClaudeMod = useCallback(async () => {
    if (claudeModInstalling) return;
    setClaudeModInstalling(true);
    setClaudeModNotice(null);
    try {
      const res = await api.installClaudeMod();
      setClaudeMod(res);
      if (res.installed && res.enabled) {
        setClaudeModNotice(
          tr(
            lang,
            "已安装，新开的 Claude 会话将自动同步额度。",
            "Installed — new Claude sessions will auto-sync quotas."
          )
        );
        void loadQuota({ refresh: true, syncMembers: true });
      }
    } catch (ex) {
      const msg = ex instanceof Error ? ex.message : String(ex);
      setClaudeMod((prev) =>
        prev ? { ...prev, error: msg } : { plugin: "crosstalk-quota@crosstalk", installed: false, enabled: false, cli: null, error: msg, install_command: "" }
      );
    } finally {
      setClaudeModInstalling(false);
    }
  }, [claudeModInstalling, lang, loadQuota]);

  const handlePrefillClaudeModPrompt = useCallback(
    (installCommand: string) => {
      const claudeMember = membersRef.current.find(
        (m) => m.platform.trim().toLowerCase() === "claude"
      );
      const mentionPrefix = claudeMember ? `@${claudeMember.handle} ` : "";
      const promptLine = tr(
        lang,
        `${mentionPrefix}请帮我安装额度 mod：${installCommand}`,
        `${mentionPrefix}Please help me install the quota mod: ${installCommand}`
      );
      setText((prev) => {
        const trimmed = prev.trim();
        return trimmed ? `${trimmed}\n${promptLine}` : promptLine;
      });
      setClaudeModNotice(
        tr(
          lang,
          "未检测到 claude CLI，已将安装指令填入输入框。",
          "claude CLI not found; install prompt filled in the composer."
        )
      );
      setMobileNavOpen(false);
      requestAnimationFrame(() => {
        const el = textareaRef.current;
        if (el) {
          el.focus();
          const len = el.value.length;
          el.setSelectionRange(len, len);
        }
      });
    },
    [lang]
  );

  // Initial load
  useEffect(() => {
    void loadAuth().catch(() => {});
    void loadSettings().catch(() => {});
    void loadRooms();
    void loadAlerts().catch(() => {});
    void loadQuota({ refresh: false, syncMembers: false });
    void loadClaudeMod();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible" && !quotaRefreshingRef.current) {
        void loadQuota({ refresh: false, syncMembers: true });
      }
    }, 90_000);
    return () => {
      window.clearInterval(timer);
      quotaAbortRef.current?.abort();
    };
  }, [loadAuth, loadSettings, loadRooms, loadAlerts, loadQuota, loadClaudeMod]);

  // Trigger an immediate refresh whenever any quota bucket reaches its reset due time.
  // Otherwise keep the normal periodic/manual refresh cadence unchanged.
  useEffect(() => {
    if (!quotaSnapshot) return;
    let timerId: number | null = null;

    const triggerIfDue = (): boolean => {
      const plan = findDueQuotaRefreshPlan(quotaSnapshotRef.current, Date.now());
      const freshDue = plan.dueKeys.filter((k) => !dueQuotaRefreshedRef.current.has(k));
      if (freshDue.length > 0) {
        if (document.visibilityState === "visible" && !quotaRefreshingRef.current) {
          for (const k of freshDue) {
            dueQuotaRefreshedRef.current.add(k);
          }
          void loadQuota({ refresh: true, syncMembers: true });
        }
        return true;
      }
      return false;
    };

    const scheduleNext = () => {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
      if (triggerIfDue()) return;
      const plan = findDueQuotaRefreshPlan(quotaSnapshotRef.current, Date.now());
      if (plan.nextDueMs === null) return;
      const delayMs = Math.max(1000, Math.min(plan.nextDueMs - Date.now() + 1500, 2_147_000_000));
      timerId = window.setTimeout(() => {
        timerId = null;
        if (!triggerIfDue()) {
          scheduleNext();
        }
      }, delayMs);
    };

    scheduleNext();
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        scheduleNext();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      if (timerId !== null) {
        window.clearTimeout(timerId);
      }
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [quotaSnapshot, loadQuota]);

  useEffect(() => {
    if (activeSlug) {
      void loadActiveRoom(activeSlug);
    }
    return () => {
      roomAbortRef.current?.abort();
    };
  }, [activeSlug, roomReloadTick, loadActiveRoom]);

  // Keep the full descending list of human message seqs for the active room
  useEffect(() => {
    humanSeqsAbortRef.current?.abort();
    if (!activeSlug) {
      setHumanMsgSeqs([]);
      humanJumpStepRef.current = null;
      setHumanJumpStatus(null);
      return;
    }
    const ac = new AbortController();
    humanSeqsAbortRef.current = ac;
    void api
      .listHumanMessageSeqs(activeSlug, ac.signal)
      .then((res) => {
        if (ac.signal.aborted || activeSlugRef.current !== activeSlug) return;
        setHumanMsgSeqs(res.seqs);
      })
      .catch(() => {
        // Fallback smoothly to loaded messages in room
      });
    return () => {
      ac.abort();
    };
  }, [activeSlug, roomReloadTick]);

  // Keep Touch ID hardware availability fresh across lid open/close, display change, and focus
  useEffect(() => {
    if (!authStatus || authStatus.credentials.length === 0) return;
    const check = () => {
      if (document.visibilityState === "visible") {
        void refreshBiometry();
      }
    };
    window.addEventListener("focus", check);
    window.addEventListener("resize", check);
    document.addEventListener("visibilitychange", check);
    const bioTimer = window.setInterval(check, 30_000);
    const challengeTimer = window.setInterval(() => {
      void preloadChallenge();
    }, 210_000);
    return () => {
      window.removeEventListener("focus", check);
      window.removeEventListener("resize", check);
      document.removeEventListener("visibilitychange", check);
      window.clearInterval(bioTimer);
      window.clearInterval(challengeTimer);
    };
  }, [authStatus, preloadChallenge, refreshBiometry]);

  // Scroll message pane synchronously before paint: jump to bottom on room switch
  // (unless a cross-room jump is pending); when newer tail messages arrive, auto-scroll
  // only if anchored at bottom, otherwise show the bottom-right jump pill so reading
  // historical messages is never interrupted.
  useLayoutEffect(() => {
    const pane = messagesPaneRef.current;
    if (!pane) return;
    const switched = lastScrolledRoomRef.current !== activeSlug;
    const hasActiveJump = Boolean(
      pendingRoomJumpRef.current || jumpAbortRef.current || highlightSeq !== null
    );
    if (switched) {
      pendingLiveArrivalCountRef.current = 0;
      forceScrollToBottomRef.current = false;
      pinBottomOnRenderRef.current = false;
      if (!hasActiveJump) {
        scrollToBottom("auto");
        setUnseenNewCount(0);
      } else {
        cancelAutoScroll();
        syncIsAtBottom();
      }
      if (!loadingRoom) {
        lastScrolledRoomRef.current = activeSlug;
      }
      return;
    }
    if (pinBottomOnRenderRef.current) {
      pinBottomOnRenderRef.current = false;
      if (!hasActiveJump && isAtBottomRef.current) {
        pendingLiveArrivalCountRef.current = 0;
        setUnseenNewCount(0);
        scrollToBottom(autoScrollingToBottomRef.current ? "smooth" : "auto");
        return;
      }
    }
    if (forceScrollToBottomRef.current) {
      forceScrollToBottomRef.current = false;
      pendingLiveArrivalCountRef.current = 0;
      setUnseenNewCount(0);
      scrollToBottom("smooth");
      return;
    }
    const addedCount = pendingLiveArrivalCountRef.current;
    if (addedCount > 0) {
      pendingLiveArrivalCountRef.current = 0;
      const action = decideTailArrivalAction({
        addedCount,
        wasAtBottom: isAtBottomRef.current,
        hasActiveJump,
        scrollTop: pane.scrollTop,
        clientHeight: pane.clientHeight,
        scrollHeight: pane.scrollHeight,
      });
      if (action.kind === "scroll") {
        setUnseenNewCount(0);
        scrollToBottom("smooth");
      } else if (action.kind === "notify") {
        setUnseenNewCount((prev) => prev + action.added);
      }
    }
  }, [
    messages,
    activeSlug,
    loadingRoom,
    highlightSeq,
    cancelAutoScroll,
    scrollToBottom,
    syncIsAtBottom,
  ]);

  // Live SSE subscription
  useEffect(() => {
    const es = new EventSource("/api/events");
    es.onopen = () => {
      setSseConnected(true);
      if (shouldSyncRoomsOnSseOpen(roomsStatusRef.current, activeSlugRef.current)) {
        void loadRooms();
      }
    };
    es.onerror = () => setSseConnected(false);

    es.addEventListener("message", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as { room: string; message: ChatMessage };
      if (inFlightRoomLoadRef.current?.slug === data.room) {
        inFlightRoomLoadRef.current.liveMessages.push(data.message);
      }
      const cached = roomCacheRef.current.get(data.room);
      if (data.room === activeSlugRef.current) {
        const prevActive = messagesRef.current;
        const res = insertLiveMessage(prevActive, data.message);
        if (res.inserted) {
          messagesRef.current = res.messages;
          if (cached) {
            if (cached.messages === prevActive) {
              cached.messages = res.messages;
            } else {
              const cacheRes = insertLiveMessage(cached.messages, data.message);
              if (cacheRes.inserted) cached.messages = cacheRes.messages;
            }
          }
          if (lastScrolledRoomRef.current === data.room) {
            pendingLiveArrivalCountRef.current += 1;
          }
          setMessages((prev) =>
            prev === prevActive ? res.messages : insertLiveMessage(prev, data.message).messages
          );
        } else if (cached) {
          const cacheRes = insertLiveMessage(cached.messages, data.message);
          if (cacheRes.inserted) cached.messages = cacheRes.messages;
        }
        if (data.message.sender_role === "human") {
          const newSeq = data.message.seq;
          setHumanMsgSeqs((prev) =>
            prev.includes(newSeq) ? prev : [newSeq, ...prev].sort((a, b) => b - a)
          );
          humanJumpStepRef.current = null;
          setHumanJumpStatus(null);
        }
        if (searchOpenRef.current) {
          setSearchRefreshTick((t) => t + 1);
        }
      } else if (cached) {
        const cacheRes = insertLiveMessage(cached.messages, data.message);
        if (cacheRes.inserted) cached.messages = cacheRes.messages;
      }
      void loadRooms();
    });

    es.addEventListener("ack", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as {
        room: string;
        conv_id: string;
        acked_seqs: number[];
        members?: RoomMember[] | null;
      };
      if (inFlightRoomLoadRef.current?.slug === data.room && data.acked_seqs.length > 0) {
        inFlightRoomLoadRef.current.acks.push({
          conv_id: data.conv_id,
          acked_seqs: data.acked_seqs,
        });
      }
      const hasMembers = Array.isArray(data.members);
      if (hasMembers) {
        bumpMemberVersion(data.room);
      }
      const cached = roomCacheRef.current.get(data.room);
      if (cached && hasMembers && data.members) {
        cached.members = data.members;
      }
      const isActive = data.room === activeSlugRef.current;
      if (isActive && hasMembers && data.members) {
        setMembers(data.members);
      }
      if (data.acked_seqs.length === 0) {
        return;
      }
      const ackedSet = new Set(data.acked_seqs);
      const applyAcks = (list: ChatMessage[]): ChatMessage[] =>
        list.map((m) =>
          ackedSet.has(m.seq)
            ? {
                ...m,
                acks: m.acks.map((a) =>
                  a.target_conv_id === data.conv_id ? { ...a, status: "acked" } : a
                ),
              }
            : m
        );
      if (isActive) {
        const prevActive = messagesRef.current;
        const nextActive = applyAcks(prevActive);
        messagesRef.current = nextActive;
        if (cached) {
          cached.messages =
            cached.messages === prevActive ? nextActive : applyAcks(cached.messages);
        }
        setMessages((prev) => (prev === prevActive ? nextActive : applyAcks(prev)));
      } else if (cached) {
        cached.messages = applyAcks(cached.messages);
      }
    });

    es.addEventListener("members_updated", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as { room: string; members: RoomMember[] };
      bumpMemberVersion(data.room);
      const cached = roomCacheRef.current.get(data.room);
      const prevMembers =
        data.room === activeSlugRef.current
          ? membersRef.current
          : cached?.members || [];
      const nextIds = new Set(data.members.map((m) => m.conv_id));
      const removedIds = new Set(
        prevMembers.map((m) => m.conv_id).filter((id) => !nextIds.has(id))
      );
      if (cached) {
        cached.members = data.members;
        if (removedIds.size > 0) {
          cached.messages = pruneRemovedMemberPendingAcks(cached.messages, removedIds);
        }
      }
      if (data.room === activeSlugRef.current) {
        membersRef.current = data.members;
        setMembers(data.members);
        if (removedIds.size > 0) {
          setMessages((prev) => pruneRemovedMemberPendingAcks(prev, removedIds));
        }
      }
      void loadRooms();
    });

    es.addEventListener("watch_state", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as {
        conv_id: string;
        watch_online: boolean;
      };
      const bumped = new Set<string>();
      for (const [roomSlug, cached] of roomCacheRef.current.entries()) {
        if (cached.members.some((m) => m.conv_id === data.conv_id)) {
          cached.members = cached.members.map((m) =>
            m.conv_id === data.conv_id ? { ...m, watch_online: data.watch_online } : m
          );
          bumpMemberVersion(roomSlug);
          bumped.add(roomSlug);
        }
      }
      const curSlug = activeSlugRef.current;
      if (
        curSlug &&
        !bumped.has(curSlug) &&
        membersRef.current.some((m) => m.conv_id === data.conv_id)
      ) {
        bumpMemberVersion(curSlug);
      }
      setMembers((prev) =>
        prev.some((m) => m.conv_id === data.conv_id)
          ? prev.map((m) =>
              m.conv_id === data.conv_id ? { ...m, watch_online: data.watch_online } : m
            )
          : prev
      );
    });

    es.addEventListener("codex_state", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as {
        conv_id: string;
        codex_control: CodexControl;
      };
      const bumped = new Set<string>();
      for (const [roomSlug, cached] of roomCacheRef.current.entries()) {
        if (cached.members.some((m) => m.conv_id === data.conv_id)) {
          cached.members = cached.members.map((m) =>
            m.conv_id === data.conv_id ? { ...m, codex_control: data.codex_control } : m
          );
          bumpMemberVersion(roomSlug);
          bumped.add(roomSlug);
        }
      }
      const curSlug = activeSlugRef.current;
      if (
        curSlug &&
        !bumped.has(curSlug) &&
        membersRef.current.some((m) => m.conv_id === data.conv_id)
      ) {
        bumpMemberVersion(curSlug);
      }
      setMembers((prev) => {
        if (!prev.some((m) => m.conv_id === data.conv_id)) return prev;
        const next = prev.map((m) =>
          m.conv_id === data.conv_id ? { ...m, codex_control: data.codex_control } : m
        );
        membersRef.current = next;
        return next;
      });
    });

    es.addEventListener("board_updated", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as { room: string; board: BoardState };
      const cached = roomCacheRef.current.get(data.room);
      if (cached) cached.board = data.board;
      if (data.room === activeSlugRef.current) {
        setBoard(data.board);
      }
    });

    es.addEventListener("room_created", () => {
      void loadRooms();
    });

    es.addEventListener("room_renamed", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as {
        old_slug: string;
        room: RoomSummary;
      };
      roomCacheRef.current.delete(data.old_slug);
      bumpMemberVersion(data.old_slug);
      bumpMemberVersion(data.room.slug);
      void loadRooms();
      void loadAlerts();
      if (data.old_slug.toLowerCase() === activeSlugRef.current.toLowerCase()) {
        selectRoom(data.room.slug);
      }
    });

    es.addEventListener("human_alert", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as { alert: HumanAlert };
      setAlerts((prev) => [data.alert, ...prev.filter((a) => a.id !== data.alert.id)]);
      if (
        data.alert.kind !== "pin" &&
        "Notification" in window &&
        Notification.permission === "granted"
      ) {
        new Notification(`#${data.alert.room} · @${data.alert.sender_handle} 提到了你`, {
          body: data.alert.preview,
        });
      }
    });

    es.addEventListener("alert_dismissed", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as { id: number };
      setAlerts((prev) => prev.filter((a) => a.id !== data.id));
      void loadRooms();
    });

    es.addEventListener("alerts_cleared", () => {
      setAlerts((prev) => prev.filter((a) => a.kind === "pin"));
      void loadRooms();
    });

    es.addEventListener("settings_updated", (ev) => {
      const data = JSON.parse((ev as MessageEvent).data) as AppSettings;
      const nextLang = normalizeLanguage(data.language);
      writeStoredLanguage(nextLang);
      setSettings({ ...data, language: nextLang });
      void loadAlerts();
      void loadRooms();
    });

    es.addEventListener("auth_updated", () => {
      void loadAuth();
    });

    return () => es.close();
  }, [bumpMemberVersion, loadAuth, loadRooms, loadAlerts, selectRoom]);

  // Mention autocomplete candidates
  const mentionCandidates = useMemo(() => {
    if (mentionQuery === null) return [];
    const q = mentionQuery.toLowerCase();
    const includedCount = members.filter((m) => m.include_in_all !== false).length;
    const totalCount = members.length;
    const allSubtitle =
      totalCount > 0 && includedCount < totalCount
        ? tr(
            lang,
            `唤醒已加入 @all 的 ${includedCount}/${totalCount} 位 Agent`,
            `Wake ${includedCount}/${totalCount} agents included in @all`
          )
        : tr(lang, "唤醒本房间全部 Agent", "Wake all agents in this room");
    const list = [
      { handle: "all", subtitle: allSubtitle },
      ...members.map((m) => ({
        handle: m.handle,
        subtitle:
          m.include_in_all === false
            ? `${m.platform} · ${m.status} · ${tr(lang, "不响应 @all", "excluded from @all")}`
            : `${m.platform} · ${m.status}`,
      })),
    ];
    return list.filter((c) => c.handle.toLowerCase().includes(q));
  }, [mentionQuery, members, lang]);

  const updateMentionState = (val: string, cursor: number) => {
    const before = val.slice(0, cursor);
    const match = before.match(/(?:^|[\s(\[{"'（【，。：；！？])@([A-Za-z0-9_-]*)$/);
    if (match) {
      setMentionQuery(match[1]);
      setMentionIdx(0);
    } else {
      setMentionQuery(null);
    }
  };

  const insertMention = (handle: string) => {
    const el = textareaRef.current;
    const cursor = el?.selectionStart ?? text.length;
    const before = text.slice(0, cursor);
    const after = text.slice(cursor);
    const replaced = before.replace(/@([A-Za-z0-9_-]*)$/, `@${handle} `);
    setText(replaced + after);
    setMentionQuery(null);
    requestAnimationFrame(() => {
      if (el) {
        el.focus();
        el.setSelectionRange(replaced.length, replaced.length);
      }
    });
  };

  // Drag-and-drop & paste upload handler
  const handleFilesAdded = async (fileList: FileList | File[]) => {
    const files = Array.from(fileList);
    if (!activeSlug || files.length === 0) return;
    setUploading(true);
    setSendError(null);
    try {
      for (const f of files) {
        const up = await api.uploadFile(activeSlug, f);
        if (up.kind === "media") {
          setStagedMedia((prev) => [...prev, up]);
        } else {
          setStagedFiles((prev) => [...prev, up]);
        }
      }
    } catch (ex) {
      setSendError(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setUploading(false);
    }
  };

  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = e.clipboardData?.files;
    if (items && items.length > 0) {
      e.preventDefault();
      void handleFilesAdded(items);
    }
  };

  const hasContent =
    stagedMedia.length > 0 || stagedFiles.length > 0 || text.trim().length > 0;
  const willAutoSplit =
    stagedMedia.length > 0 && (stagedFiles.length > 0 || text.trim().length > 0);
  const overHardLimit = text.length > HARD_LIMIT;

  const commitSend = async (authPayload: Record<string, unknown>) => {
    if (!activeSlug) return;
    const targetRoom = activeSlug;
    setSending(true);
    setSendError(null);
    try {
      const resp = await api.humanSend(targetRoom, {
        auth: authPayload,
        media_paths: stagedMedia.map((m) => m.path),
        text_body: text.trim() || null,
        file_refs: stagedFiles.map((f) => f.path),
      });
      setText("");
      setStagedMedia([]);
      setStagedFiles([]);
      setSendPassword("");
      setPwPromptOpen(false);
      let scheduledScrollOnRender = false;
      if (Array.isArray(resp.messages) && resp.messages.length > 0) {
        if (inFlightRoomLoadRef.current?.slug === targetRoom) {
          inFlightRoomLoadRef.current.liveMessages.push(...resp.messages);
        }
        const cached = roomCacheRef.current.get(targetRoom);
        if (cached) {
          cached.messages = mergeMessagesBySeq(cached.messages, resp.messages);
        }
        if (activeSlugRef.current === targetRoom) {
          const prevLen = messagesRef.current.length;
          const merged = mergeMessagesBySeq(messagesRef.current, resp.messages);
          messagesRef.current = merged;
          if (merged.length !== prevLen) {
            bottomIntentSeqRef.current += 1;
            cancelPendingJump();
            pendingLiveArrivalCountRef.current = 0;
            setUnseenNewCount(0);
            forceScrollToBottomRef.current = true;
            scheduledScrollOnRender = true;
            setMessages((prev) => mergeMessagesBySeq(prev, resp.messages));
          }
        }
      }
      if (activeSlugRef.current === targetRoom && !scheduledScrollOnRender) {
        jumpToLatest();
      }
      if (resp.touch_id_available !== undefined) {
        setTouchIdHwAvailable(resp.touch_id_available);
      }
      if (resp.next_challenge) {
        setPreparedChallenge(resp.next_challenge);
      } else if (authStatus && authStatus.credentials.length > 0) {
        void preloadChallenge();
      }
    } catch (ex) {
      setSendError(ex instanceof Error ? ex.message : String(ex));
      if (authStatus && authStatus.credentials.length > 0) {
        void preloadChallenge();
      }
    } finally {
      setSending(false);
    }
  };

  /**
   * Safari-safe Touch ID Send:
   * ZERO `await fetch(...)` before `navigator.credentials.get()`!
   * Strictly separates WebAuthn assertion errors from server send so a successful
   * macOS passcode auth NEVER falsely opens the password fallback modal.
   */
  const openPasswordFallback = (note: string | null = null) => {
    textareaRef.current?.blur();
    setMentionQuery(null);
    setSendError(null);
    setSendPassword("");
    setPwPromptNote(note);
    setPwPromptOpen(true);
  };

  const closePasswordPrompt = useCallback(() => {
    setPwPromptOpen(false);
    setSendPassword("");
    setPwPromptNote(null);
    setSendError(null);
    ignoreEnterUntilRef.current = Date.now() + 200;
    requestAnimationFrame(() => textareaRef.current?.focus());
  }, []);

  const handleTouchIdSend = async () => {
    if (!hasContent || overHardLimit || sending || authInFlightRef.current) return;
    if (!authStatus?.password_configured) {
      setAuthModalOpen(true);
      return;
    }
    const ch = readyChallengeRef.current;
    if (!ch || ch.expiresAt <= Date.now()) {
      void preloadChallenge();
      openPasswordFallback(
        tr(lang, "Touch ID 凭证未就绪，已自动切换为密码验证发送。", "Touch ID not ready — switched to password verification.")
      );
      return;
    }
    // Lock immediately before entering WebAuthn so no Return key from the macOS dialog can re-trigger send
    authInFlightRef.current = true;
    setSending(true);
    textareaRef.current?.blur();
    readyChallengeRef.current = null;
    setTouchIdReady(false);
    setSendError(null);

    let serialized: Record<string, unknown>;
    try {
      const cred = (await navigator.credentials.get({
        publicKey: ch.publicKey,
      })) as PublicKeyCredential | null;
      ignoreEnterUntilRef.current = Date.now() + 350;
      if (!cred) {
        authInFlightRef.current = false;
        setSending(false);
        void preloadChallenge();
        openPasswordFallback(
          tr(lang, "Touch ID 已取消，可直接输入密码发送。", "Touch ID cancelled — enter your password to send.")
        );
        return;
      }
      serialized = serializeAuthenticationCredential(cred);
    } catch {
      ignoreEnterUntilRef.current = Date.now() + 350;
      authInFlightRef.current = false;
      setSending(false);
      void preloadChallenge();
      void refreshBiometry();
      openPasswordFallback(
        tr(
          lang,
          "Touch ID 当前不可用或已取消，已自动切回密码发送。",
          "Touch ID unavailable or cancelled — switched to password verification."
        )
      );
      return;
    }

    try {
      await commitSend({
        method: "webauthn",
        challenge_id: ch.challengeId,
        credential: serialized,
      });
    } finally {
      ignoreEnterUntilRef.current = Date.now() + 350;
      authInFlightRef.current = false;
    }
  };

  const handlePasswordSendSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!sendPassword || sending || authInFlightRef.current) return;
    authInFlightRef.current = true;
    try {
      await commitSend({ method: "password", password: sendPassword });
    } finally {
      ignoreEnterUntilRef.current = Date.now() + 350;
      authInFlightRef.current = false;
    }
  };

  const handlePrimarySend = () => {
    if (!activeSlug || !hasContent || overHardLimit || sending || authInFlightRef.current) return;
    if (!authStatus?.password_configured) {
      setAuthModalOpen(true);
      return;
    }
    if (touchIdHwAvailable === false) {
      openPasswordFallback(
        tr(lang, "当前未检测到可用 Touch ID（如合盖模式），请输入密码发送。", "Touch ID hardware unavailable (e.g. clamshell mode) — enter your password.")
      );
      return;
    }
    if (touchIdReady && authStatus.credentials.length > 0) {
      void handleTouchIdSend();
    } else {
      openPasswordFallback(
        authStatus.credentials.length > 0
          ? tr(lang, "Touch ID 当前未就绪，可直接输入密码发送。", "Touch ID not ready — enter your password to send.")
          : null
      );
    }
  };

  /**
   * Smart outline/bullet list editing inside the composer textarea.
   * Delegates pure string/cursor transforms to `composerList.ts`.
   */
  const handleSmartNewline = (el: HTMLTextAreaElement): boolean => {
    const res = applySmartNewline(text, el.selectionStart, el.selectionEnd);
    if (!res) return false;
    setText(res.text);
    requestAnimationFrame(() => el.setSelectionRange(res.cursor, res.cursor));
    return true;
  };

  const handleListIndent = (el: HTMLTextAreaElement, outdent: boolean): boolean => {
    const res = applyListTab(text, el.selectionStart, el.selectionEnd, outdent);
    if (!res) return false;
    setText(res.text);
    requestAnimationFrame(() => el.setSelectionRange(res.cursor, res.cursor));
    return true;
  };

  const handleListBackspace = (el: HTMLTextAreaElement): boolean => {
    const res = applyListBackspace(text, el.selectionStart, el.selectionEnd);
    if (!res) return false;
    setText(res.text);
    requestAnimationFrame(() => el.setSelectionRange(res.cursor, res.cursor));
    return true;
  };

  const handleRenameRoomSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeSlug || !renameSlug.trim()) return;
    try {
      const res = await api.renameRoom(
        activeSlug,
        renameSlug.trim(),
        renameSlug.trim(),
        renameDesc.trim()
      );
      roomCacheRef.current.delete(activeSlug);
      setRenameRoomOpen(false);
      await loadRooms();
      selectRoom(res.room.slug);
    } catch (ex) {
      alert(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleCreateRoom = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newRoomSlug.trim()) return;
    try {
      const res = await api.createRoom(newRoomSlug.trim(), newRoomSlug.trim(), newRoomDesc.trim());
      setNewRoomSlug("");
      setNewRoomDesc("");
      setNewRoomOpen(false);
      await loadRooms();
      selectRoom(res.room.slug);
    } catch (ex) {
      alert(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const openSearch = useCallback((tab: SearchTab, trigger?: HTMLButtonElement | null) => {
    activeSearchTriggerRef.current = trigger || searchTriggerRef.current;
    setSearchInitialTab(tab);
    setSearchOpen(true);
  }, []);

  const handleCloseSearch = useCallback(() => setSearchOpen(false), []);

  const codexHandoffMember = useMemo(
    () => (codexHandoffConvId ? members.find((m) => m.conv_id === codexHandoffConvId) || null : null),
    [codexHandoffConvId, members]
  );

  useEffect(() => {
    if (codexHandoffConvId && !codexHandoffMember) {
      setCodexHandoffConvId(null);
      setCodexControlError((prev) => (prev?.convId === codexHandoffConvId ? null : prev));
    }
  }, [codexHandoffConvId, codexHandoffMember]);

  useEffect(() => {
    const onGlobalKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === "k") {
        if (
          !activeSlugRef.current ||
          authModalOpen ||
          settingsModalOpen ||
          pwPromptOpen ||
          inviteModalOpen ||
          kickTarget ||
          codexHandoffMember
        ) {
          return;
        }
        e.preventDefault();
        openSearch("chat", searchTriggerRef.current);
      }
    };
    window.addEventListener("keydown", onGlobalKeyDown);
    return () => window.removeEventListener("keydown", onGlobalKeyDown);
  }, [authModalOpen, settingsModalOpen, pwPromptOpen, inviteModalOpen, kickTarget, codexHandoffMember, openSearch]);

  const jumpToAlert = (a: HumanAlert) => {
    requestRoomJump(a.message_seq, a.room);
  };

  const handleTogglePinMessage = useCallback(async (msg: ChatMessage) => {
    const slug = activeSlugRef.current;
    if (!slug) return;
    const isPinned = alertsRef.current.some(
      (a) =>
        a.kind === "pin" &&
        a.room.toLowerCase() === slug.toLowerCase() &&
        a.message_seq === msg.seq
    );
    setPinBusySeq(msg.seq);
    try {
      if (isPinned) {
        const res = await api.unpinMessage(slug, msg.seq);
        if (res.unpinned_ids.length > 0) {
          const drop = new Set(res.unpinned_ids);
          setAlerts((prev) => prev.filter((a) => !drop.has(a.id)));
        }
      } else {
        const res = await api.pinMessage(slug, msg.seq);
        if (res.alert) {
          setAlerts((prev) => [res.alert, ...prev.filter((a) => a.id !== res.alert.id)]);
        }
      }
    } catch {
      // Ignore transient failures; SSE/refresh keeps state consistent
    } finally {
      setPinBusySeq((cur) => (cur === msg.seq ? null : cur));
    }
  }, []);

  const handleJumpToLastHuman = useCallback(async () => {
    const slug = activeSlugRef.current;
    if (!slug || humanJumping) return;
    setHumanJumping(true);
    try {
      let seqs = humanMsgSeqs;
      try {
        const res = await api.listHumanMessageSeqs(slug);
        if (activeSlugRef.current !== slug) return;
        seqs = res.seqs;
        setHumanMsgSeqs(seqs);
      } catch {
        // Fall back to cached / loaded seqs
      }
      const combined = new Set<number>(seqs);
      for (const m of messagesRef.current) {
        if (m.sender_role === "human") combined.add(m.seq);
      }
      const desc = Array.from(combined).sort((a, b) => b - a);
      const pick = pickNextHumanJumpTarget(desc, humanJumpStepRef.current);
      if (!pick) return;
      humanJumpStepRef.current = pick.targetSeq;
      lastHumanJumpAtRef.current = Date.now();
      setHumanJumpStatus({ seq: pick.targetSeq, index: pick.index, total: pick.total });
      requestRoomJump(pick.targetSeq, slug);
    } finally {
      setHumanJumping(false);
    }
  }, [humanJumping, humanMsgSeqs, requestRoomJump]);

  const copyCollabDir = async () => {
    if (!roomDetail) return;
    try {
      await navigator.clipboard.writeText(roomDetail.collab_dir);
      setCopiedDir(true);
      setTimeout(() => setCopiedDir(false), 1500);
    } catch {
      window.prompt(tr(lang, "房间协作目录：", "Room collab directory:"), roomDetail.collab_dir);
    }
  };

  const handleConfirmKickMember = async () => {
    if (!activeSlug || !kickTarget || kicking) return;
    setKicking(true);
    setKickError(null);
    const slug = activeSlug;
    const kickedConvId = kickTarget.conv_id;
    try {
      const res = await api.kickMember(slug, kickedConvId);
      const removedIds = new Set([kickedConvId]);
      if (activeSlugRef.current === slug) {
        membersRef.current = res.members;
        setMembers(res.members);
        setMessages((prev) => pruneRemovedMemberPendingAcks(prev, removedIds));
      }
      const cached = roomCacheRef.current.get(slug);
      if (cached) {
        cached.members = res.members;
        cached.messages = pruneRemovedMemberPendingAcks(cached.messages, removedIds);
      }
      setRooms((prev) =>
        prev.map((r) => (r.slug === slug ? { ...r, member_count: res.members.length } : r))
      );
      setKickTarget(null);
    } catch (ex) {
      setKickError(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setKicking(false);
    }
  };

  const handleToggleIncludeInAll = async (member: RoomMember) => {
    const slug = activeSlugRef.current;
    if (!slug || allToggleBusyId) return;
    const nextVal = member.include_in_all === false;
    setAllToggleBusyId(member.conv_id);
    try {
      const res = await api.setMemberIncludeInAll(slug, member.conv_id, nextVal);
      if (activeSlugRef.current === slug) {
        membersRef.current = res.members;
        setMembers(res.members);
      }
      const cached = roomCacheRef.current.get(slug);
      if (cached) {
        cached.members = res.members;
      }
    } catch {
      // Ignore transient failure; SSE keeps member state consistent
    } finally {
      setAllToggleBusyId(null);
    }
  };

  const applyCodexControlUpdate = useCallback((convId: string, control: CodexControl) => {
    for (const cached of roomCacheRef.current.values()) {
      if (cached.members.some((m) => m.conv_id === convId)) {
        cached.members = cached.members.map((m) =>
          m.conv_id === convId ? { ...m, codex_control: control } : m
        );
      }
    }
    setMembers((prev) => {
      if (!prev.some((m) => m.conv_id === convId)) return prev;
      const next = prev.map((m) =>
        m.conv_id === convId ? { ...m, codex_control: control } : m
      );
      membersRef.current = next;
      return next;
    });
    if (!control.holds_lock) {
      setCodexControlError((prev) => (prev?.convId === convId ? null : prev));
    }
  }, []);

  const handleSetCodexMode = async (member: RoomMember, nextMode: CodexMode) => {
    if (codexModeBusyId) return;
    setCodexModeBusyId(member.conv_id);
    setCodexControlError(null);
    try {
      const res = await api.setCodexMode(member.conv_id, nextMode);
      applyCodexControlUpdate(member.conv_id, res.codex_control);
      if (nextMode === "desktop" && res.codex_control.holds_lock) {
        setMobileNavOpen(false);
        setCodexHandoffConvId(member.conv_id);
      }
    } catch (ex) {
      setCodexControlError({
        convId: member.conv_id,
        message: ex instanceof Error ? ex.message : String(ex),
      });
    } finally {
      setCodexModeBusyId(null);
    }
  };

  const handleInterruptCodexTurn = async (convId: string, turnId: string) => {
    if (codexInterrupting) return;
    setCodexInterrupting(true);
    setCodexControlError(null);
    try {
      const res = await api.interruptCodexTurn(convId, turnId);
      if (res.codex_control) {
        applyCodexControlUpdate(convId, res.codex_control);
      }
      if (!res.ok) {
        if (res.codex_control && !res.codex_control.holds_lock) {
          setCodexControlError(null);
        } else {
          setCodexControlError({
            convId,
            message: formatCodexInterruptError(res.reason, lang),
          });
        }
      }
    } catch (ex) {
      setCodexControlError({
        convId,
        message: ex instanceof Error ? ex.message : String(ex),
      });
    } finally {
      setCodexInterrupting(false);
    }
  };

  const hasPasskeyReady = Boolean(authStatus && authStatus.credentials.length > 0 && touchIdReady);
  const canUseTouchId = Boolean(hasPasskeyReady && touchIdHwAvailable !== false);
  const noRoomView = deriveNoRoomView(roomsStatus, roomsError, lang);
  const visibleAlerts = useMemo(
    () => alerts.filter((a) => a.kind === "pin" || settings.human_mention_alerts_enabled),
    [alerts, settings.human_mention_alerts_enabled]
  );
  const pinnedSeqsInActiveRoom = useMemo(() => {
    const set = new Set<number>();
    const cur = activeSlug.toLowerCase();
    for (const a of alerts) {
      if (a.kind === "pin" && a.room.toLowerCase() === cur) {
        set.add(a.message_seq);
      }
    }
    return set;
  }, [alerts, activeSlug]);
  const totalOpenAlerts = settings.human_mention_alerts_enabled
    ? rooms.reduce((sum, r) => sum + (r.open_alerts || 0), 0)
    : 0;

  return (
    <I18nProvider lang={lang}>
    <div
      className={`app-shell ${dragOver ? "is-dragging" : ""}`}
      onDrop={(e) => {
        e.preventDefault();
        dragDepthRef.current = 0;
        setDragOver(false);
        if (e.dataTransfer.files?.length) {
          void handleFilesAdded(e.dataTransfer.files);
        }
      }}
    >
      {dragOver && activeSlug && (
        <div className="drop-overlay">
          <div className="drop-card">
            {tr(lang, "释放文件以存入 ", "Drop files to save in ")}
            <code>rooms/{activeSlug}/</code>
            <span>
              {tr(
                lang,
                "图片/视频生成独立媒体消息 · 其他文件粘贴为文件标签",
                "Images/videos send as media messages · other files attach as file chips"
              )}
            </span>
          </div>
        </div>
      )}

      {mobileNavOpen && (
        <div
          className="sidebar-backdrop"
          aria-hidden="true"
          onClick={() => setMobileNavOpen(false)}
        />
      )}

      {/* Left Sidebar */}
      <aside
        ref={sidebarRef}
        className={`sidebar ${mobileNavOpen ? "open" : ""}`}
        aria-label={tr(lang, "房间与成员导航", "Rooms and members navigation")}
        aria-hidden={isMobile && !mobileNavOpen ? true : undefined}
        inert={isMobile && !mobileNavOpen ? true : undefined}
      >
        <div className="sidebar-brand">
          <div className="brand-title">
            <img src="/crosstalk.svg" width="30" height="30" alt="" />
            Crosstalk
          </div>
          <div className="sidebar-brand-right">
            <span
              className={`sse-dot ${sseConnected ? "on" : "off"}`}
              title={sseConnected ? tr(lang, "实时连接正常", "Live connection active") : tr(lang, "重连中", "Reconnecting")}
            />
            <button
              ref={mobileCloseBtnRef}
              type="button"
              className="btn-ghost-xs mobile-nav-close"
              aria-label={tr(lang, "关闭侧边栏", "Close sidebar")}
              onClick={() => setMobileNavOpen(false)}
            >
              ×
            </button>
          </div>
        </div>

        <div className="sidebar-section sidebar-rooms">
          <div className="section-head">
            <span>{tr(lang, "聊天室", "Rooms")}</span>
            <button type="button" className="btn-ghost-xs" onClick={() => setNewRoomOpen((v) => !v)}>
              {tr(lang, "+ 新建", "+ New")}
            </button>
          </div>
          {newRoomOpen && (
            <form className="new-room-form" onSubmit={handleCreateRoom}>
              <input
                ref={newRoomInputRef}
                type="text"
                placeholder={tr(lang, "房间名 (如 VisionExp)", "Room slug (e.g. MyProject)")}
                value={newRoomSlug}
                onChange={(e) => setNewRoomSlug(e.target.value)}
                className="input-sm"
                required
              />
              <input
                type="text"
                placeholder={tr(lang, "简介（可选）", "Description (optional)")}
                value={newRoomDesc}
                onChange={(e) => setNewRoomDesc(e.target.value)}
                className="input-sm"
              />
              <div className="row-gap">
                <button type="submit" className="btn-primary-xs">
                  {tr(lang, "创建", "Create")}
                </button>
                <button type="button" className="btn-ghost-xs" onClick={() => setNewRoomOpen(false)}>
                  {tr(lang, "取消", "Cancel")}
                </button>
              </div>
            </form>
          )}
          <nav className="room-list">
            {rooms.length === 0 && roomsStatus === "error" ? (
              <div className="muted-xs">
                {tr(lang, "加载失败 ", "Load failed ")}
                <button
                  type="button"
                  className="btn-ghost-xs"
                  onClick={() => void loadRooms({ showLoading: true })}
                >
                  {tr(lang, "重试", "Retry")}
                </button>
              </div>
            ) : rooms.length === 0 && roomsStatus === "ready" ? (
              <div className="muted-xs">{tr(lang, "暂无聊天室", "No rooms yet")}</div>
            ) : (
              rooms.map((r) => (
                <button
                  key={r.slug}
                  type="button"
                  className={`room-item ${r.slug === activeSlug ? "active" : ""}`}
                  onClick={() => selectRoom(r.slug)}
                >
                  <span className="room-hash">#</span>
                  <span className="room-name">{r.slug}</span>
                  {!!r.open_alerts && <span className="room-alert-badge">{r.open_alerts}</span>}
                </button>
              ))
            )}
          </nav>
        </div>

        <div className="sidebar-section sidebar-members">
          <div className="section-head">
            <span>{tr(lang, `成员状态 (${members.length})`, `Members (${members.length})`)}</span>
          </div>
          {members.length === 0 ? (
            <div className="muted-xs">{tr(lang, "暂无 Agent 入群", "No agents joined yet")}</div>
          ) : (
            <div className="member-list">
              {members.map((m) => {
                const usage = deriveMemberContextSummary(m.token_usage, lang);
                return (
                  <div
                    key={m.conv_id}
                    className="member-row"
                  >
                    <div
                      className="member-top"
                      title={`conv_id: ${m.conv_id}\nhost: ${m.host_id}${usage ? `\n${usage.title}` : ""}`}
                    >
                      <span className={`status-dot st-${m.status}`} />
                      <span
                        className="member-handle"
                        style={{ color: handleColor(m.handle) }}
                      >
                        @{m.handle}
                      </span>
                      <span className="platform-tag">{m.platform === "antigravity" ? "agy" : m.platform}</span>
                      {m.host_id && m.host_id !== "local" && (
                        <span className="host-tag">{m.host_id}</span>
                      )}
                      <button
                        type="button"
                        className="member-kick-btn"
                        aria-label={tr(lang, `将 @${m.handle} 移出房间`, `Remove @${m.handle} from room`)}
                        title={tr(lang, `将 @${m.handle} 移出房间`, `Remove @${m.handle} from room`)}
                        onClick={(e) => {
                          e.stopPropagation();
                          setMobileNavOpen(false);
                          setKickError(null);
                          setKickTarget(m);
                        }}
                      >
                        <svg
                          width="11"
                          height="11"
                          viewBox="0 0 16 16"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2"
                          strokeLinecap="round"
                          aria-hidden="true"
                        >
                          <path d="M4 4l8 8M12 4l-8 8" />
                        </svg>
                      </button>
                    </div>
                    <div className="member-sub">
                      <span>
                        {m.status}
                        {m.status_stale ? tr(lang, " (超时)", " (stale)") : ""}
                      </span>
                      <span>{tr(lang, `已读 #${m.last_read_seq}`, `Read #${m.last_read_seq}`)}</span>
                      {m.watch_online && <span className="watch-on">{tr(lang, "⚡在线", "⚡Live")}</span>}
                      {(() => {
                        const included = m.include_in_all !== false;
                        const busyToggle = allToggleBusyId === m.conv_id;
                        return (
                          <button
                            type="button"
                            className={`member-all-toggle${included ? " is-included" : " is-excluded"}`}
                            disabled={busyToggle}
                            aria-pressed={included}
                            aria-label={
                              included
                                ? tr(lang, `已将 @${m.handle} 包含在 @all 中，点击排除`, `@${m.handle} is included in @all, click to exclude`)
                                : tr(lang, `已将 @${m.handle} 排除出 @all，点击重新加入`, `@${m.handle} is excluded from @all, click to include`)
                            }
                            title={
                              included
                                ? tr(
                                    lang,
                                    "已包含在 @all 群呼中（点击移出 @all，仍支持单独 @点名）",
                                    "Included in @all (click to exclude; direct @mentions still wake)"
                                  )
                                : tr(
                                    lang,
                                    "已排除出 @all（仅响应单独 @点名；点击重新加入 @all）",
                                    "Excluded from @all (direct @mentions still wake; click to include)"
                                  )
                            }
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleToggleIncludeInAll(m);
                            }}
                          >
                            @all
                          </button>
                        );
                      })()}
                    </div>
                    {(() => {
                      const codexLine = deriveCodexStatusLine(m, lang);
                      if (!codexLine) return null;
                      return (
                        <div className={`member-sub codex-status-line tone-${codexLine.tone}`} role="status">
                          {codexLine.text}
                        </div>
                      );
                    })()}
                    {isLocalCodexMember(m) && m.codex_control && (() => {
                      const ctrl = m.codex_control;
                      const isDesktop = ctrl.mode === "desktop";
                      const modeBusy = codexModeBusyId === m.conv_id;
                      const desktopUrl = codexDesktopThreadUrl(m.conv_id);
                      const rowError =
                        codexControlError && codexControlError.convId === m.conv_id && !codexHandoffConvId
                          ? codexControlError.message
                          : null;
                      return (
                        <div className="codex-control-block" title="">
                          <div className="codex-control-row">
                            <button
                              type="button"
                              className={`codex-mode-btn${isDesktop ? " is-desktop" : ""}`}
                              disabled={modeBusy}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleSetCodexMode(m, isDesktop ? "background" : "desktop");
                              }}
                            >
                              {modeBusy
                                ? tr(lang, "切换中…", "Switching…")
                                : isDesktop
                                  ? tr(lang, "恢复后台", "Resume background")
                                  : tr(lang, "切回桌面", "Switch to Desktop")}
                            </button>
                            {isDesktop && ctrl.holds_lock && (
                              <button
                                type="button"
                                className="codex-manage-btn"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setMobileNavOpen(false);
                                  setCodexControlError(null);
                                  setCodexHandoffConvId(m.conv_id);
                                }}
                              >
                                {tr(lang, "中断本轮…", "Interrupt…")}
                              </button>
                            )}
                            {isDesktop && !ctrl.holds_lock && desktopUrl && (
                              <a
                                className="codex-open-link"
                                href={desktopUrl}
                                onClick={(e) => e.stopPropagation()}
                              >
                                {tr(lang, "打开 Desktop", "Open Desktop")}
                              </a>
                            )}
                            <CodexModeInfoTip mode={ctrl.mode} />
                          </div>
                          {rowError && <div className="codex-row-error">{rowError}</div>}
                        </div>
                      );
                    })()}
                    {usage && (
                      <div className="member-usage" title={usage.title}>
                        <div className="member-usage-top">
                          <span className="member-usage-label">{usage.label}</span>
                          {usage.detail && (
                            <span className={`member-usage-detail lvl-${usage.level}`}>
                              {usage.detail}
                            </span>
                          )}
                        </div>
                        <div className="usage-bar-track" aria-hidden="true">
                          <div
                            className={`usage-bar-fill lvl-${usage.level}`}
                            style={{ width: `${usage.pct}%` }}
                          />
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {activeSlug && (
            <button
              ref={inviteTriggerRef}
              type="button"
              className="invite-agent-btn"
              onClick={() => {
                setMobileNavOpen(false);
                setInviteModalOpen(true);
              }}
              title={tr(
                lang,
                `配置新 Agent 代号与平台并复制 #${activeSlug} 入群提示词`,
                `Choose handle & harness and copy an invite prompt for #${activeSlug}`
              )}
            >
              <span className="invite-agent-btn-main">
                <span className="invite-agent-icon" aria-hidden="true">
                  +
                </span>
                <span>{tr(lang, "邀请新 Agent", "Invite Agent")}</span>
              </span>
              <span className="invite-agent-pill">{tr(lang, "生成提示词", "Prompt")}</span>
            </button>
          )}
        </div>

        <QuotaPanel
          snapshot={quotaSnapshot}
          status={quotaStatus}
          error={quotaError}
          refreshing={quotaRefreshing}
          isCompact={isMobile || isShortViewport}
          activePlatforms={members.map((m) => m.platform)}
          onRefresh={() => {
            void loadQuota({ refresh: true, syncMembers: true });
            void loadClaudeMod();
          }}
          claudeMod={claudeMod}
          claudeModInstalling={claudeModInstalling}
          claudeModNotice={claudeModNotice}
          onInstallClaudeMod={() => void handleInstallClaudeMod()}
          onPrefillClaudeModPrompt={handlePrefillClaudeModPrompt}
        />

        <div className="sidebar-footer">
          <button
            type="button"
            className="security-btn"
            onClick={() => {
              setMobileNavOpen(false);
              setSettingsModalOpen(true);
            }}
          >
            <span>{tr(lang, "⚙ 设置", "⚙ Settings")}</span>
            <span className="settings-pill">
              @{humanName} {settings.human_mention_alerts_enabled ? tr(lang, "开", "ON") : tr(lang, "关", "OFF")}
            </span>
          </button>
          <button
            type="button"
            className="security-btn"
            onClick={() => {
              setMobileNavOpen(false);
              setAuthModalOpen(true);
            }}
          >
            <span>
              {authStatus?.credentials.length
                ? touchIdHwAvailable === false
                  ? tr(lang, "Touch ID 暂不可用 · 密码", "Touch ID off · Password")
                  : tr(lang, "Touch ID 已启用", "Touch ID Ready")
                : authStatus?.password_configured
                  ? tr(lang, "密码已启用 · 绑定指纹", "Password · Add Touch ID")
                  : tr(lang, `初始化 ${humanName} 密码`, `Set ${humanName} Password`)}
            </span>
            <span className="zero-cookie-pill">{tr(lang, "零 Cookie", "No Cookie")}</span>
          </button>
        </div>
      </aside>

      {/* Main Column */}
      <main className="main-col">
        {/* Human Alerts & Pinned Messages Strip */}
        {visibleAlerts.length > 0 && (
          <div className="alerts-strip">
            {visibleAlerts.map((a) => {
              const isPin = a.kind === "pin";
              return (
                <div key={a.id} className={`alert-banner${isPin ? " alert-banner-pin" : ""}`}>
                  <button type="button" className="alert-jump" onClick={() => jumpToAlert(a)}>
                    {isPin ? (
                      <strong className="alert-pin-tag">{tr(lang, "📌 置顶", "📌 Pinned")}</strong>
                    ) : (
                      <strong>{tr(lang, `@${humanName} 待确认`, `@${humanName} attention`)}</strong>
                    )}{" "}
                    · #{a.room} #{a.message_seq} (@{a.sender_handle}):{" "}
                    <span>{a.preview}</span>
                  </button>
                  <button
                    type="button"
                    className="btn-ghost-xs"
                    onClick={() => void api.dismissAlert(a.id)}
                  >
                    {isPin ? tr(lang, "取消置顶", "Unpin") : tr(lang, "已处理", "Dismiss")}
                  </button>
                </div>
              );
            })}
          </div>
        )}

        {/* First-time password setup nudge */}
        {authStatus && !authStatus.password_configured && (
          <div className="setup-nudge">
            <span>
              {tr(
                lang,
                `首次使用请先设置 ${humanName} 密码并绑定 Safari Touch ID（全程零 Cookie）。`,
                `First time? Set your ${humanName} password and bind Safari Touch ID (zero cookies).`
              )}
            </span>
            <button type="button" className="btn-primary-xs" onClick={() => setAuthModalOpen(true)}>
              {tr(lang, "立即设置", "Set Up")}
            </button>
          </div>
        )}

        {/* Room Header */}
        <header className="room-header">
          <div className="room-header-left">
            <button
              ref={mobileMenuBtnRef}
              type="button"
              className="mobile-nav-btn"
              aria-label={tr(lang, "打开房间与成员菜单", "Open rooms and members menu")}
              aria-expanded={mobileNavOpen}
              onClick={() => setMobileNavOpen((v) => !v)}
            >
              <svg viewBox="0 0 18 18" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
                <path d="M2.5 4.5h13M2.5 9h13M2.5 13.5h13" />
              </svg>
              <span className={`mobile-sse-dot ${sseConnected ? "on" : "off"}`} />
              {totalOpenAlerts > 0 && (
                <span className="mobile-alert-badge">{totalOpenAlerts}</span>
              )}
            </button>
            {renameRoomOpen ? (
              <form className="rename-room-form" onSubmit={handleRenameRoomSubmit}>
                <input
                  type="text"
                  value={renameSlug}
                  onChange={(e) => setRenameSlug(e.target.value)}
                  placeholder={tr(lang, "新房间名", "New room slug")}
                  className="input-sm"
                  required
                />
                <input
                  type="text"
                  value={renameDesc}
                  onChange={(e) => setRenameDesc(e.target.value)}
                  placeholder={tr(lang, "房间简介", "Description")}
                  className="input-sm rename-desc-in"
                />
                <button type="submit" className="btn-primary-xs">
                  {tr(lang, "保存", "Save")}
                </button>
                <button
                  type="button"
                  className="btn-ghost-xs"
                  onClick={() => setRenameRoomOpen(false)}
                >
                  {tr(lang, "取消", "Cancel")}
                </button>
              </form>
            ) : (
              <div className="room-title-block">
                <h1>
                  {roomDetail?.slug || activeSlug
                    ? `#${roomDetail?.slug || activeSlug}`
                    : noRoomView.title}
                </h1>
                {roomDetail?.description && <span className="room-desc">{roomDetail.description}</span>}
              </div>
            )}
          </div>
          {!renameRoomOpen && (
            <div className="room-header-actions">
              <button
                ref={updatesTriggerRef}
                type="button"
                className={`btn-ghost-xs updates-trigger-btn ${updatesAheadCount > 0 ? "has-updates" : ""}`}
                onClick={() => setUpdatesOpen(true)}
                title={tr(
                  lang,
                  "查看近期更新说明并检查新版本（不会自动更新）",
                  "View recent updates and check for new commits (no auto-update)"
                )}
              >
                <svg
                  className="updates-trigger-icon"
                  width="13"
                  height="13"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2.1"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M12 3l1.9 5.3L19 10l-5.1 1.7L12 17l-1.9-5.3L5 10l5.1-1.7L12 3z" />
                </svg>
                <span>{tr(lang, "更新", "Updates")}</span>
                {updatesAheadCount > 0 && (
                  <span className="updates-ahead-pill">+{updatesAheadCount}</span>
                )}
              </button>
              {roomDetail && (
                <button
                  ref={searchTriggerRef}
                  type="button"
                  className="btn-ghost-xs search-trigger-btn"
                  onClick={() => openSearch("chat", searchTriggerRef.current)}
                  title={tr(
                    lang,
                    "在当前房间动态搜索聊天、文件与日期（⌘K / Ctrl+K）",
                    "Search chat, files, and dates in this room (⌘K / Ctrl+K)"
                  )}
                >
                  <svg
                    className="search-trigger-icon"
                    width="13"
                    height="13"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <circle cx="11" cy="11" r="7" />
                    <line x1="21" y1="21" x2="16.65" y2="16.65" />
                  </svg>
                  <span>{tr(lang, "搜索", "Search")}</span>
                </button>
              )}
              {roomDetail && (
                <button
                  type="button"
                  className="btn-ghost-xs"
                  onClick={() => {
                    setRenameSlug(roomDetail.slug);
                    setRenameDesc(roomDetail.description || "");
                    setRenameRoomOpen(true);
                  }}
                >
                  {tr(lang, "重命名", "Rename")}
                </button>
              )}
              {roomDetail && (
                <button
                  type="button"
                  className="btn-ghost-xs"
                  onClick={copyCollabDir}
                  title={roomDetail.collab_dir}
                >
                  {copiedDir ? tr(lang, "✓ 已复制协作目录", "✓ Copied dir") : tr(lang, "复制协作目录", "Copy dir")}
                </button>
              )}
              {settings.human_mention_alerts_enabled &&
                "Notification" in window &&
                Notification.permission === "default" && (
                  <button
                    type="button"
                    className="btn-ghost-xs"
                    onClick={() => void Notification.requestPermission()}
                  >
                    {tr(lang, "开启浏览器通知", "Enable Notifications")}
                  </button>
                )}
            </div>
          )}
        </header>

        {/* General Pinned Board */}
        <BoardBar
          key={activeSlug || "__no_room__"}
          board={board}
          isMobile={isMobile || isShortViewport}
          onSave={async (key, label, value, icon) => {
            if (!activeSlug) return;
            const updated = await api.setBoardItem(activeSlug, key, { label, value, icon });
            setBoard(updated);
          }}
          onDelete={async (key) => {
            if (!activeSlug) return;
            const updated = await api.deleteBoardItem(activeSlug, key);
            setBoard(updated);
          }}
        />

        {/* Historical Jump Loading / Error Banner */}
        {jumpBanner && jumpBanner.room === activeSlug && (
          <div className={`jump-banner ${jumpBanner.status === "error" ? "is-error" : ""}`}>
            <span>
              {jumpBanner.status === "loading"
                ? tr(lang, `正在定位 #${jumpBanner.seq}…`, `Jumping to #${jumpBanner.seq}…`)
                : tr(
                    lang,
                    `定位 #${jumpBanner.seq} 失败：${jumpBanner.error || "请求失败"}`,
                    `Failed to jump to #${jumpBanner.seq}: ${jumpBanner.error || "Request failed"}`
                  )}
            </span>
            <div className="row-gap">
              {jumpBanner.status === "error" && (
                <button
                  type="button"
                  className="btn-primary-xs"
                  onClick={() => requestRoomJump(jumpBanner.seq, jumpBanner.room)}
                >
                  {tr(lang, "重试", "Retry")}
                </button>
              )}
              <button type="button" className="btn-ghost-xs" onClick={cancelPendingJump}>
                {jumpBanner.status === "loading" ? tr(lang, "取消", "Cancel") : tr(lang, "关闭", "Close")}
              </button>
            </div>
          </div>
        )}

        {/* Messages Stream */}
        <div className="messages-stage">
          <section
            className="messages-pane"
            ref={messagesPaneRef}
            onScroll={handleMessagesScroll}
          >
            <div className="messages-content" ref={messagesContentRef}>
          {!activeSlug ? (
            <div className="empty-stream">
              <div className="empty-title">{noRoomView.title}</div>
              {noRoomView.detail && <p>{noRoomView.detail}</p>}
              {noRoomView.action === "retry" && (
                <button
                  type="button"
                  className="btn-primary-xs"
                  onClick={() => void loadRooms({ showLoading: true })}
                >
                  {tr(lang, "重试", "Retry")}
                </button>
              )}
              {noRoomView.action === "create" && (
                <button
                  type="button"
                  className="btn-primary-xs"
                  onClick={openNewRoomForm}
                >
                  {tr(lang, "+ 新建聊天室", "+ New Room")}
                </button>
              )}
            </div>
          ) : roomLoadError ? (
            <div className="empty-stream">
              <div className="empty-title">{tr(lang, `加载 #${activeSlug} 失败`, `Failed to load #${activeSlug}`)}</div>
              <p>{roomLoadError}</p>
              <button
                type="button"
                className="btn-primary-xs"
                onClick={() => selectRoom(activeSlug)}
              >
                {tr(lang, "重试", "Retry")}
              </button>
            </div>
          ) : loadingRoom && messages.length === 0 ? (
            <div className="empty-stream">
              <div className="empty-title">{tr(lang, `正在切换至 #${activeSlug}…`, `Switching to #${activeSlug}…`)}</div>
            </div>
          ) : messages.length === 0 ? (
            <div className="empty-stream">
              <div className="empty-title">{tr(lang, `#${activeSlug} 还没有消息`, `No messages in #${activeSlug} yet`)}</div>
              <p>
                {lang === "en" ? (
                  <>
                    Plain messages do not wake anyone; include <code>@Handle</code> or <code>@all</code> to wake agents and require acks.
                  </>
                ) : (
                  <>
                    发普通消息不唤醒任何人；带 <code>@Handle</code> 或 <code>@all</code> 才触发对应 Agent 唤醒与已读确认。
                  </>
                )}
              </p>
            </div>
          ) : (
            messages.map((m, idx) => {
              const prev = idx > 0 ? messages[idx - 1] : null;
              const gapStart = prev && m.seq - prev.seq > 1 ? prev.seq + 1 : null;
              const gapEnd = gapStart !== null ? m.seq - 1 : null;
              const gapCount = gapStart !== null && gapEnd !== null ? gapEnd - gapStart + 1 : 0;
              const gapKey = prev ? `${activeSlug}:${prev.seq}-${m.seq}` : "";
              return (
                <React.Fragment key={`${m.room_id}-${m.seq}`}>
                  {prev && gapStart !== null && gapEnd !== null && (
                    <div className="history-gap-bar" role="status">
                      <span>
                        {tr(
                          lang,
                          `已跳过 #${gapStart} – #${gapEnd}（共 ${gapCount} 条历史消息）`,
                          `Skipped #${gapStart}–#${gapEnd} (${gapCount} messages)`
                        )}
                      </span>
                      <div className="row-gap">
                        <button
                          type="button"
                          className="btn-ghost-xs"
                          disabled={gapLoadingKey === gapKey}
                          onClick={() => void loadGapChunk(prev.seq, m.seq)}
                        >
                          {gapLoadingKey === gapKey ? tr(lang, "加载中…", "Loading…") : tr(lang, "展开更多", "Load more")}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost-xs"
                          onClick={jumpToLatest}
                        >
                          {tr(lang, "回到最新", "Jump to latest")}
                        </button>
                      </div>
                    </div>
                  )}
                  <MessageItem
                    msg={m}
                    highlighted={highlightSeq === m.seq}
                    pinned={pinnedSeqsInActiveRoom.has(m.seq)}
                    pinBusy={pinBusySeq === m.seq}
                    onTogglePin={handleTogglePinMessage}
                  />
                </React.Fragment>
              );
            })
          )}
            </div>
          </section>
          {(humanMsgSeqs.length > 0 || messages.some((m) => m.sender_role === "human") || unseenNewCount > 0) && (
            <div className="messages-fab-stack">
              {(humanMsgSeqs.length > 0 || messages.some((m) => m.sender_role === "human")) && (
                <button
                  type="button"
                  className={`human-jump-fab ${humanJumpStatus ? "is-stepping" : ""}`}
                  disabled={humanJumping}
                  onClick={() => void handleJumpToLastHuman()}
                  title={
                    humanJumpStatus
                      ? tr(
                          lang,
                          `当前位于我的第 ${humanJumpStatus.index + 1}/${humanJumpStatus.total} 条发言（#${humanJumpStatus.seq}），再次点击跳至更早一条`,
                          `At my message ${humanJumpStatus.index + 1}/${humanJumpStatus.total} (#${humanJumpStatus.seq}) — click again for previous`
                        )
                      : tr(
                          lang,
                          `跳至我的上一条发言（连续点击向前翻找）`,
                          `Jump to my last message (click again for previous)`
                        )
                  }
                  aria-label={tr(lang, "跳至我的上一条消息", "Jump to my last message")}
                >
                  <span className="human-jump-fab-arrow" aria-hidden="true">
                    ↑
                  </span>
                  <span>{tr(lang, "我的发言", "My last")}</span>
                  {humanJumpStatus && (
                    <span className="human-jump-fab-seq">
                      #{humanJumpStatus.seq}
                    </span>
                  )}
                </button>
              )}
              {unseenNewCount > 0 && (
                <button
                  type="button"
                  className="new-messages-fab"
                  onClick={jumpToLatest}
                  aria-live="polite"
                  aria-label={tr(
                    lang,
                    `${formatNewMessagesBadge(unseenNewCount, "zh")}，点击跳转至最新消息`,
                    `${formatNewMessagesBadge(unseenNewCount, "en")}, click to jump to latest`
                  )}
                >
                  <span className="new-messages-fab-arrow" aria-hidden="true">
                    ↓
                  </span>
                  <span>{formatNewMessagesBadge(unseenNewCount, lang)}</span>
                </button>
              )}
            </div>
          )}
        </div>

        {/* Composer */}
        <footer className="composer-wrap">
          {(stagedMedia.length > 0 || stagedFiles.length > 0) && (
            <div className="staged-strip">
              {stagedMedia.map((m, i) => (
                <div key={`${m.path}-${i}`} className="staged-media-chip">
                  {m.media_type === "image" ? (
                    <img src={api.fileRawUrl(m.path)} alt={m.name} />
                  ) : (
                    <span className="staged-vid-badge">VID</span>
                  )}
                  <span className="staged-name">{m.name}</span>
                  <button
                    type="button"
                    className="staged-rm"
                    onClick={() => setStagedMedia((prev) => prev.filter((_, idx) => idx !== i))}
                  >
                    ×
                  </button>
                </div>
              ))}
              {stagedFiles.map((f, i) => (
                <div key={`${f.path}-${i}`} className="staged-file-chip" title={f.path}>
                  <span>📄 {f.name}</span>
                  <button
                    type="button"
                    className="staged-rm"
                    onClick={() => setStagedFiles((prev) => prev.filter((_, idx) => idx !== i))}
                  >
                    ×
                  </button>
                </div>
              ))}
            </div>
          )}

          {willAutoSplit && (
            <div className="split-hint">
              {tr(
                lang,
                "将自动拆分为 1 条纯媒体消息 + 1 条纯文字消息（仅需验证一次）",
                "Will auto-split into 1 media message + 1 text message (single verification)"
              )}
            </div>
          )}
          {sendError && <div className="send-error">{sendError}</div>}

          <div className="composer-box">
            {mentionCandidates.length > 0 && (
              <div className="mention-menu">
                {mentionCandidates.map((c, idx) => (
                  <button
                    key={c.handle}
                    type="button"
                    className={`mention-opt ${idx === mentionIdx ? "active" : ""}`}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => insertMention(c.handle)}
                  >
                    <strong>@{c.handle}</strong>
                    <span>{c.subtitle}</span>
                  </button>
                ))}
              </div>
            )}

            <textarea
              ref={textareaRef}
              className="composer-input"
              rows={isMobile || isShortViewport ? 2 : 3}
              disabled={!activeSlug}
              placeholder={composerPlaceholderForViewport(
                activeSlug,
                noRoomView.placeholder,
                { isMobile, isTouchLike, lang }
              )}
              value={text}
              onChange={(e) => {
                setText(e.target.value);
                updateMentionState(e.target.value, e.target.selectionStart);
              }}
              onPaste={handlePaste}
              onKeyDown={(e) => {
                // Never intercept Enter during Chinese/Japanese IME composition
                const composing = e.nativeEvent.isComposing || e.keyCode === 229;
                if (composing) return;

                if (mentionCandidates.length > 0) {
                  if (e.key === "ArrowDown") {
                    e.preventDefault();
                    setMentionIdx((i) => (i + 1) % mentionCandidates.length);
                    return;
                  }
                  if (e.key === "ArrowUp") {
                    e.preventDefault();
                    setMentionIdx((i) => (i - 1 + mentionCandidates.length) % mentionCandidates.length);
                    return;
                  }
                  if (e.key === "Enter" || e.key === "Tab") {
                    e.preventDefault();
                    insertMention(mentionCandidates[mentionIdx].handle);
                    return;
                  }
                  if (e.key === "Escape") {
                    setMentionQuery(null);
                    return;
                  }
                }

                if (e.key === "Tab" && textareaRef.current) {
                  if (handleListIndent(textareaRef.current, e.shiftKey)) {
                    e.preventDefault();
                    return;
                  }
                }

                if (e.key === "Backspace" && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey && textareaRef.current) {
                  if (handleListBackspace(textareaRef.current)) {
                    e.preventDefault();
                    return;
                  }
                }

                if (e.key === "Enter") {
                  if ((e.shiftKey || isTouchLike) && !e.metaKey && !e.ctrlKey && !e.altKey) {
                    if (textareaRef.current && handleSmartNewline(textareaRef.current)) {
                      e.preventDefault();
                    }
                    return;
                  }
                  if (
                    shouldSendOnEnter({
                      key: e.key,
                      shiftKey: e.shiftKey,
                      altKey: e.altKey,
                      isComposing: composing,
                      isTouchLike,
                    })
                  ) {
                    e.preventDefault();
                    if (Date.now() < ignoreEnterUntilRef.current || authInFlightRef.current) {
                      return;
                    }
                    handlePrimarySend();
                  }
                }
              }}
            />

            <div className="composer-toolbar">
              <div className="composer-left">
                <label className="btn-ghost-xs upload-label">
                  {uploading ? tr(lang, "上传中…", "Uploading…") : tr(lang, "+ 附件 / 媒体", "+ Attach")}
                  <input
                    type="file"
                    multiple
                    hidden
                    disabled={!activeSlug || uploading}
                    onChange={(e) => {
                      if (e.target.files?.length) {
                        void handleFilesAdded(e.target.files);
                        e.target.value = "";
                      }
                    }}
                  />
                </label>
                <span
                  className={`char-counter ${
                    overHardLimit ? "over" : text.length > SOFT_LIMIT ? "soft" : ""
                  }`}
                >
                  {text.length} / {HARD_LIMIT}
                  {text.length > SOFT_LIMIT && !overHardLimit && (
                    <span className="char-counter-hint">
                      {tr(lang, "（长内容建议写进 .md/.html 贴链接）", " (put long content in .md/.html and link)")}
                    </span>
                  )}
                </span>
              </div>

              <div className="composer-right">
                {canUseTouchId ? (
                  <button
                    type="button"
                    className="btn-ghost-xs"
                    disabled={!activeSlug || !hasContent || overHardLimit || sending}
                    onClick={() => openPasswordFallback(null)}
                  >
                    {tr(lang, "密码发送", "Password")}
                  </button>
                ) : hasPasskeyReady ? (
                  <button
                    type="button"
                    className="btn-ghost-xs"
                    disabled={!activeSlug || !hasContent || overHardLimit || sending}
                    onClick={() => void handleTouchIdSend()}
                    title={tr(
                      lang,
                      "未检测到可用 Touch ID（如合盖模式），仍可手动调用系统验证",
                      "Touch ID hardware not detected (e.g. clamshell); click to invoke system prompt anyway"
                    )}
                  >
                    {tr(lang, "仍用系统验证", "System Auth")}
                  </button>
                ) : null}
                <button
                  type="button"
                  className={canUseTouchId ? "btn-touchid" : "btn-primary"}
                  disabled={!activeSlug || !hasContent || overHardLimit || sending}
                  onClick={handlePrimarySend}
                >
                  {sending
                    ? tr(lang, "发送中…", "Sending…")
                    : canUseTouchId
                      ? tr(lang, "Touch ID 发送", "Touch ID Send")
                      : touchIdHwAvailable === false && authStatus?.credentials.length
                        ? tr(lang, "密码发送", "Send with Password")
                        : tr(lang, "验证并发送", "Verify & Send")}
                </button>
              </div>
            </div>
          </div>
        </footer>
      </main>

      {/* Updates & Changelog Modal */}
      <UpdatesModal
        open={updatesOpen}
        humanName={humanName}
        authConfigured={Boolean(authStatus?.password_configured)}
        canUseTouchId={canUseTouchId}
        triggerRef={updatesTriggerRef}
        onClose={() => setUpdatesOpen(false)}
        onOpenSecurity={() => setAuthModalOpen(true)}
        onApplyUpdateWithTouchId={handleApplyUpdateWithTouchId}
        onApplyUpdateWithPassword={handleApplyUpdateWithPassword}
        onRemoteChecked={(remote) => {
          if (!remote.error) {
            setUpdatesAheadCount(remote.ahead_count);
            writeDailyUpdateCache({
              dayKey: getLocalDayKey(),
              aheadCount: remote.ahead_count,
              checkedAt: remote.checked_at,
            });
          }
        }}
      />

      {/* Room Search (Chat / Files & Reports / Date Calendar) Modal */}
      <SearchDrawer
        key={activeSlug || "__no_room__"}
        open={searchOpen && Boolean(activeSlug)}
        initialTab={searchInitialTab}
        room={activeSlug}
        humanName={humanName}
        refreshSignal={searchRefreshTick}
        triggerRef={activeSearchTriggerRef}
        onClose={handleCloseSearch}
        onJumpToMessage={(seq) => requestRoomJump(seq, activeSlug)}
      />

      <InviteAgentModal
        open={inviteModalOpen && Boolean(activeSlug)}
        room={activeSlug}
        collabDir={
          roomDetail?.collab_dir || rooms.find((r) => r.slug === activeSlug)?.collab_dir || null
        }
        existingHandles={members.map((m) => m.handle)}
        humanName={humanName}
        triggerRef={inviteTriggerRef}
        onClose={() => setInviteModalOpen(false)}
      />

      <KickMemberModal
        room={activeSlug}
        member={kickTarget}
        busy={kicking}
        error={kickError}
        onConfirm={() => void handleConfirmKickMember()}
        onClose={() => {
          setKickTarget(null);
          setKickError(null);
        }}
      />

      <CodexHandoffModal
        member={codexHandoffMember}
        interrupting={codexInterrupting}
        error={
          codexControlError && codexHandoffMember && codexControlError.convId === codexHandoffMember.conv_id
            ? codexControlError.message
            : null
        }
        onInterrupt={(convId, turnId) => void handleInterruptCodexTurn(convId, turnId)}
        onClose={() => {
          setCodexHandoffConvId(null);
          setCodexControlError(null);
        }}
      />

      {/* Per-message Password Fallback Modal (Zero Cookie) */}
      <PasswordPromptModal
        open={pwPromptOpen}
        humanName={humanName}
        note={pwPromptNote}
        password={sendPassword}
        sending={sending}
        error={sendError}
        onPasswordChange={(val) => {
          setSendPassword(val);
          if (sendError) setSendError(null);
        }}
        onSubmit={handlePasswordSendSubmit}
        onClose={closePasswordPrompt}
      />

      <AuthModal
        open={authModalOpen}
        authStatus={authStatus}
        onClose={() => setAuthModalOpen(false)}
        onUpdated={loadAuth}
      />

      <SettingsModal
        open={settingsModalOpen}
        settings={settings}
        authStatus={authStatus}
        touchIdHwAvailable={touchIdHwAvailable}
        openAlertCount={alerts.length}
        onClose={() => setSettingsModalOpen(false)}
        onToggleHumanAlerts={async (enabled) => {
          const updated = await api.updateSettings({ human_mention_alerts_enabled: enabled });
          setSettings({ ...updated, language: normalizeLanguage(updated.language) });
          await Promise.all([loadAlerts(), loadRooms()]);
        }}
        onChangeLanguage={async (nextLang) => {
          writeStoredLanguage(nextLang);
          setSettings((prev) => ({ ...prev, language: nextLang }));
          const updated = await api.updateSettings({ language: nextLang });
          setSettings({ ...updated, language: normalizeLanguage(updated.language) });
        }}
        onDismissAllAlerts={async () => {
          await api.dismissAllAlerts();
          setAlerts((prev) => prev.filter((a) => a.kind === "pin"));
          await loadRooms();
        }}
        onOpenSecurity={() => setAuthModalOpen(true)}
      />
    </div>
    </I18nProvider>
  );
};

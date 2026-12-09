/**
 * Feedback public API (re-exported from "@/data").
 *
 * - `collectFeedbackContext()` and `captureSnapshot()` are what the sidebar
 *   button gathers before the dialog opens.
 * - `sendFeedback()` saves a report: in the database with real accounts, in this
 *   browser in the demo (`FEEDBACK_LOCAL_ONLY` says which).
 * - `useFeedbackReports()`, `setFeedbackStatus()` and `useFeedbackImageUrl()` are
 *   the admin page's (Settings > Feedback).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { brand } from "@/brand/brand";
import { IS_SUPABASE } from "@/lib/config";
import { supabase } from "@/lib/supabase";
import { DEMO_USERS, useSessionStore } from "@/stores/sessionStore";
import { useChatStore } from "@/data/chat/store";
import {
  buildFeedbackContext,
  feedbackMessageError,
  feedbackOutcomeNotificationTitle,
  feedbackReasonError,
  feedbackReplyError,
  feedbackStatusLabel,
  feedbackStatusTone,
  FEEDBACK_STATUSES,
  filterFeedbackReports,
  inboxOrder,
  nextStatus,
  pageLabel,
  safeSearch,
} from "./rules";
import {
  listRemoteReports,
  remoteImageUrl,
  sendRemoteReply,
  sendRemoteReport,
  setRemoteOutcome,
} from "./remote";
import {
  addLocalReply,
  listLocalReports,
  loadLocalImage,
  saveLocalReport,
  setLocalOutcome,
} from "./localStore";
import {
  FEEDBACK_LIST_LIMIT,
  type FeedbackContext,
  type FeedbackReply,
  type FeedbackReport,
  type FeedbackStatus,
} from "./types";

export * from "./types";
export {
  FEEDBACK_STATUSES,
  feedbackMessageError,
  feedbackOutcomeNotificationTitle,
  feedbackReasonError,
  feedbackReplyError,
  feedbackStatusLabel,
  feedbackStatusTone,
  filterFeedbackReports,
  inboxOrder,
  nextStatus,
};
export { captureSnapshot } from "./capture";

/** True in the demo: reports stay in this browser because there is no server. */
export const FEEDBACK_LOCAL_ONLY = !IS_SUPABASE;

// Lightweight change bus so open feedback views and Inbox summaries refresh after mutations
// or incoming realtime feedback notifications.
const listeners = new Set<() => void>();

export function notifyFeedbackChanged(): void {
  listeners.forEach((fn) => fn());
}

function useFeedbackTick(): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const bump = () => setTick((t) => t + 1);
    listeners.add(bump);
    return () => {
      listeners.delete(bump);
    };
  }, []);
  return tick;
}

/** Browser-demo mirror of `public.notify()` for feedback outcomes & replies. */
function pushLocalNotification(input: {
  recipientId: string | null;
  type: "feedback_reply" | "feedback_outcome";
  actorId: string;
  feedbackId: string;
  createdAt: string;
}): void {
  if (!input.recipientId || input.recipientId === input.actorId) return;
  useChatStore.setState((s) => ({
    ...s,
    notifications: [
      {
        id: `n-${crypto.randomUUID()}`,
        recipientId: input.recipientId!,
        type: input.type,
        actorId: input.actorId,
        conversationId: null,
        messageId: null,
        refId: input.feedbackId,
        createdAt: input.createdAt,
        readAt: null,
      },
      ...s.notifications,
    ],
  }));
}

/**
 * Where the person is and what they use, read when they press Feedback.
 * `path` is the page's path inside the app (without the deploy base).
 */
export function collectFeedbackContext(path: string): FeedbackContext {
  return buildFeedbackContext({
    path,
    search: safeSearch(window.location.search),
    // Not document.title: on a person or chat page that holds their name.
    title: pageLabel(path),
    width: window.innerWidth,
    height: window.innerHeight,
    dark: document.documentElement.classList.contains("dark"),
    userAgent: navigator.userAgent,
    brandSlug: brand.slug,
    appVersion: __APP_VERSION__,
    now: new Date(),
    senderName: useSessionStore.getState().user?.name ?? "",
  });
}

/**
 * Send a report as the signed-in person. `id` stays the same across retries of
 * one report. Rejects with a readable message when it could not be saved.
 */
export async function sendFeedback(input: {
  id: string;
  message: string;
  context: FeedbackContext;
  image: Blob | null;
}): Promise<void> {
  const session = useSessionStore.getState();
  const user = session.user;
  if (!user) throw new Error("Sign in to send feedback.");
  if (IS_SUPABASE) {
    const workspaceId = session.account?.workspaceId;
    if (!supabase || !workspaceId) throw new Error("Not connected.");
    await sendRemoteReport(supabase, { ...input, workspaceId });
    notifyFeedbackChanged();
    return;
  }
  await saveLocalReport(
    {
      id: input.id,
      message: input.message.trim(),
      senderId: user.personId,
      senderName: user.name,
      context: input.context,
      screenshotPath: null,
      status: "new",
      outcomeReason: null,
      outcomeBy: null,
      outcomeAt: null,
      needsAdminReply: false,
      lastReplyAt: null,
      createdAt: new Date().toISOString(),
      replies: [],
    },
    input.image,
  );
  notifyFeedbackChanged();
}

async function loadReports(opts?: { mineOnly?: boolean }): Promise<FeedbackReport[]> {
  const user = useSessionStore.getState().user;
  if (!user) return [];
  if (IS_SUPABASE) {
    if (!supabase) return [];
    return listRemoteReports(supabase, FEEDBACK_LIST_LIMIT, {
      mineOnly: opts?.mineOnly,
      personId: user.personId,
    });
  }
  return listLocalReports(FEEDBACK_LIST_LIMIT, {
    isAdmin: !!user.admin,
    personId: user.personId,
    mineOnly: opts?.mineOnly,
  });
}

/** Reports this user may read (all reports for admins, or only their own when non-admin / mineOnly). */
export function useFeedbackReports(enabled: boolean, opts?: { mineOnly?: boolean }) {
  const mineOnly = !!opts?.mineOnly;
  const userId = useSessionStore((s) => s.user?.personId ?? "");
  const isAdmin = useSessionStore((s) => !!s.user?.admin);
  const tick = useFeedbackTick();
  const [state, setState] = useState<{
    reports: FeedbackReport[];
    loading: boolean;
    error: string | null;
  }>({ reports: [], loading: enabled, error: null });
  const reload = useCallback(async () => {
    try {
      setState({ reports: await loadReports({ mineOnly }), loading: false, error: null });
    } catch (e) {
      setState((s) => ({
        ...s,
        loading: false,
        error: e instanceof Error ? e.message : "Couldn't load the reports.",
      }));
    }
  }, [mineOnly]);
  useEffect(() => {
    if (enabled && userId) void reload();
  }, [enabled, userId, isAdmin, tick, reload]);
  return { ...state, reload };
}

/** Map of feedback id -> report, loaded on demand when Inbox shows feedback notifications. */
export function useFeedbackIndex(enabled: boolean): Map<string, FeedbackReport> {
  const { reports } = useFeedbackReports(enabled);
  return useMemo(() => new Map(reports.map((r) => [r.id, r])), [reports]);
}

/** Set a feedback item's status / outcome and optional reason (app admins only). */
export async function setFeedbackOutcome(
  id: string,
  status: FeedbackStatus,
  outcomeReason?: string | null,
): Promise<void> {
  const reasonErr = feedbackReasonError(outcomeReason ?? "");
  if (reasonErr) throw new Error(reasonErr);
  const user = useSessionStore.getState().user;
  if (!user) throw new Error("Sign in first.");
  if (IS_SUPABASE) {
    if (!supabase) throw new Error("Not connected.");
    await setRemoteOutcome(supabase, id, status, outcomeReason);
    notifyFeedbackChanged();
    return;
  }
  if (!user.admin) throw new Error("You can't change this report.");
  const updated = setLocalOutcome(id, status, outcomeReason ?? null, user.personId);
  if (!updated) throw new Error("Report not found.");
  if (status !== "new") {
    pushLocalNotification({
      recipientId: updated.senderId,
      type: "feedback_outcome",
      actorId: user.personId,
      feedbackId: updated.id,
      createdAt: updated.outcomeAt ?? new Date().toISOString(),
    });
  }
  notifyFeedbackChanged();
}

/** Mark a report Done, or reopen it (kept for backward compatibility). */
export async function setFeedbackStatus(id: string, status: FeedbackStatus): Promise<void> {
  await setFeedbackOutcome(id, status, null);
}

/** Post a reply in a feedback thread (sender or app admin). */
export async function sendFeedbackReply(feedbackId: string, body: string): Promise<FeedbackReply> {
  const err = feedbackReplyError(body);
  if (err) throw new Error(err);
  const user = useSessionStore.getState().user;
  if (!user) throw new Error("Sign in first.");
  if (IS_SUPABASE) {
    if (!supabase) throw new Error("Not connected.");
    const reply = await sendRemoteReply(supabase, { feedbackId, body });
    notifyFeedbackChanged();
    return reply;
  }
  const now = new Date().toISOString();
  const reply: FeedbackReply = {
    id: crypto.randomUUID(),
    feedbackId,
    authorId: user.personId,
    authorName: user.name,
    isAdmin: !!user.admin,
    body: body.trim(),
    createdAt: now,
  };
  const added = addLocalReply(feedbackId, reply);
  if (!added) throw new Error("Report not found.");
  if (reply.isAdmin) {
    pushLocalNotification({
      recipientId: added.report.senderId,
      type: "feedback_reply",
      actorId: user.personId,
      feedbackId,
      createdAt: now,
    });
  } else {
    for (const u of DEMO_USERS) {
      if (u.admin) {
        pushLocalNotification({
          recipientId: u.personId,
          type: "feedback_reply",
          actorId: user.personId,
          feedbackId,
          createdAt: now,
        });
      }
    }
  }
  notifyFeedbackChanged();
  return reply;
}

/** A URL for a report's snapshot: undefined while loading, null when there is none. */
export function useFeedbackImageUrl(report: FeedbackReport): string | null | undefined {
  const [url, setUrl] = useState<string | null | undefined>(
    report.screenshotPath ? undefined : null,
  );
  useEffect(() => {
    if (!report.screenshotPath) return;
    let cancelled = false;
    let objectUrl: string | null = null;
    const load = async () => {
      let next: string | null = null;
      try {
        if (IS_SUPABASE) {
          next = supabase ? await remoteImageUrl(supabase, report.screenshotPath as string) : null;
        } else {
          const blob = await loadLocalImage(report.id);
          next = objectUrl = blob ? URL.createObjectURL(blob) : null;
        }
      } catch {
        next = null;
      }
      if (cancelled) {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        return;
      }
      setUrl(next);
    };
    void load();
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [report.id, report.screenshotPath]);
  return url;
}

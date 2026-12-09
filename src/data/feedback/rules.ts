/** Pure rules for feedback: message checks, the saved context, row mapping, image fitting. */
import {
  FEEDBACK_MAX_LENGTH,
  FEEDBACK_REASON_MAX_LENGTH,
  SNAPSHOT_MAX_BYTES,
  type FeedbackContext,
  type FeedbackFilter,
  type FeedbackReply,
  type FeedbackReport,
  type FeedbackStatus,
} from "./types";

export const FEEDBACK_STATUSES: readonly FeedbackStatus[] = [
  "new",
  "planned",
  "implemented",
  "not_doing",
  "done",
];

/** Why a message can't be sent yet (null when it can). */
export function feedbackMessageError(text: string): string | null {
  const trimmed = text.trim();
  if (!trimmed) return "Write what you would like changed.";
  if (trimmed.length > FEEDBACK_MAX_LENGTH)
    return `Keep it to ${FEEDBACK_MAX_LENGTH} characters or fewer.`;
  return null;
}

/** Why a reply can't be sent yet (null when it can). */
export function feedbackReplyError(text: string): string | null {
  const trimmed = text.trim();
  if (!trimmed) return "Write a reply first.";
  if (trimmed.length > FEEDBACK_MAX_LENGTH)
    return `Keep it to ${FEEDBACK_MAX_LENGTH} characters or fewer.`;
  return null;
}

/** Why an outcome reason can't be saved yet (optional; null when valid). */
export function feedbackReasonError(text: string): string | null {
  const trimmed = text.trim();
  if (trimmed.length > FEEDBACK_REASON_MAX_LENGTH)
    return `Keep the reason to ${FEEDBACK_REASON_MAX_LENGTH} characters or fewer.`;
  return null;
}

export function parseFeedbackStatus(raw: unknown): FeedbackStatus {
  return raw === "planned" || raw === "implemented" || raw === "not_doing" || raw === "done"
    ? raw
    : "new";
}

export function feedbackStatusLabel(status: FeedbackStatus): string {
  switch (status) {
    case "new":
      return "New";
    case "planned":
      return "Planned";
    case "implemented":
      return "Implemented";
    case "not_doing":
      return "Not doing";
    case "done":
      return "Done";
  }
}

export function feedbackStatusTone(
  status: FeedbackStatus,
): "info" | "warn" | "good" | "bad" | "neutral" {
  switch (status) {
    case "new":
      return "info";
    case "planned":
      return "warn";
    case "implemented":
    case "done":
      return "good";
    case "not_doing":
      return "neutral";
  }
}

/** Human-friendly notification headline for the sender when an admin sets an outcome. */
export function feedbackOutcomeNotificationTitle(status: FeedbackStatus): string {
  switch (status) {
    case "planned":
      return "We responded to your feedback and decided to implement it";
    case "implemented":
      return "Your feedback was implemented";
    case "not_doing":
      return "We responded to your feedback and decided not to do it";
    case "done":
      return "Your feedback was marked done";
    case "new":
      return "Your feedback was reopened";
  }
}

/** Static second segments of the routes that have them; any other second segment is an id or a name. */
const STATIC_SUBPAGES: Record<string, string[]> = {
  settings: ["team", "feedback"],
  library: ["talks", "item"],
};

/**
 * A page label that never holds a name. The browser's `document.title` on a
 * person or chat page does ("Anita Patel"), so reports store this instead: the
 * section and, below it, the static subpage; a dynamic part (a person, a chat,
 * an event) becomes "detail". "/people/12" gives "People / detail".
 */
export function pageLabel(path: string): string {
  const [first, second] = path.split(/[?#]/)[0].split("/").filter(Boolean);
  if (!first) return "Home";
  const word = (s: string) => s.charAt(0).toUpperCase() + s.slice(1).replace(/[^a-z-]/gi, "");
  const label = word(first.toLowerCase());
  if (!second) return label;
  return STATIC_SUBPAGES[first]?.includes(second)
    ? `${label} / ${word(second)}`
    : `${label} / detail`;
}

/** Search parameters that hold what the person typed (a name, say): their values are dropped. */
const TYPED_PARAMS = ["q", "search", "query", "name"];

/** The query string without typed text, so a search for a person's name is not kept. */
export function safeSearch(search: string): string {
  if (!search) return "";
  const params = new URLSearchParams(search);
  for (const key of TYPED_PARAMS) if (params.has(key)) params.set(key, "hidden");
  const out = params.toString();
  return out ? `?${out}` : "";
}

export interface ContextEnv {
  /** `location.pathname` with the deploy base already removed, and `location.search`. */
  path: string;
  search: string;
  title: string;
  width: number;
  height: number;
  dark: boolean;
  userAgent: string;
  brandSlug: string;
  appVersion: string;
  now: Date;
  senderName: string;
}

export function buildFeedbackContext(env: ContextEnv): FeedbackContext {
  return {
    path: env.path,
    search: env.search,
    title: env.title,
    viewport: { width: Math.round(env.width), height: Math.round(env.height) },
    theme: env.dark ? "dark" : "light",
    userAgent: env.userAgent,
    brand: env.brandSlug,
    appVersion: env.appVersion,
    clientTime: env.now.toISOString(),
    senderName: env.senderName,
  };
}

/** The database row of a reply, as `select` returns it. */
export interface FeedbackReplyRow {
  id: string;
  feedback_id: string;
  author_id: string | null;
  author_name: string;
  is_admin: boolean;
  body: string;
  created_at: string;
}

/** The database row of a report, as `select` returns it. */
export interface FeedbackRow {
  id: string;
  message: string;
  person_id: string | null;
  context: unknown;
  screenshot_path: string | null;
  status: string;
  outcome_reason?: string | null;
  outcome_by?: string | null;
  outcome_at?: string | null;
  needs_admin_reply?: boolean | null;
  last_reply_at?: string | null;
  created_at: string;
  feedback_replies?: FeedbackReplyRow[] | null;
}

export function replyFromRow(row: FeedbackReplyRow): FeedbackReply {
  return {
    id: row.id,
    feedbackId: row.feedback_id,
    authorId: row.author_id,
    authorName: row.author_name || "Unknown",
    isAdmin: row.is_admin === true,
    body: row.body,
    createdAt: row.created_at,
  };
}

export function reportFromRow(row: FeedbackRow): FeedbackReport {
  const context =
    row.context && typeof row.context === "object" && !Array.isArray(row.context)
      ? (row.context as Partial<FeedbackContext>)
      : {};
  const replies = Array.isArray(row.feedback_replies)
    ? row.feedback_replies.map(replyFromRow).sort((a, b) => a.createdAt.localeCompare(b.createdAt))
    : [];
  return {
    id: row.id,
    message: row.message,
    senderId: row.person_id,
    senderName:
      typeof context.senderName === "string" && context.senderName ? context.senderName : "Unknown",
    context,
    screenshotPath: row.screenshot_path,
    status: parseFeedbackStatus(row.status),
    outcomeReason:
      typeof row.outcome_reason === "string" && row.outcome_reason.trim()
        ? row.outcome_reason
        : null,
    outcomeBy: typeof row.outcome_by === "string" ? row.outcome_by : null,
    outcomeAt: typeof row.outcome_at === "string" ? row.outcome_at : null,
    needsAdminReply: row.needs_admin_reply === true,
    lastReplyAt: typeof row.last_reply_at === "string" ? row.last_reply_at : null,
    createdAt: row.created_at,
    replies,
  };
}

export const nextStatus = (s: FeedbackStatus): FeedbackStatus => (s === "done" ? "new" : "done");

/** Filter reports for the admin inbox chips. */
export function filterFeedbackReports(
  reports: readonly FeedbackReport[],
  filter: FeedbackFilter,
): FeedbackReport[] {
  if (filter === "all") return [...reports];
  if (filter === "needs_reply") return reports.filter((r) => r.needsAdminReply);
  return reports.filter((r) => r.status === filter);
}

/** Newest first. */
export function newestFirst(reports: FeedbackReport[]): FeedbackReport[] {
  return [...reports].sort((a, b) => b.createdAt.localeCompare(a.createdAt));
}

/** Inbox order: items waiting on an admin reply first, then latest activity (reply or creation). */
export function inboxOrder(reports: FeedbackReport[]): FeedbackReport[] {
  const activity = (r: FeedbackReport) => r.lastReplyAt ?? r.createdAt;
  return [...reports].sort(
    (a, b) =>
      Number(b.needsAdminReply) - Number(a.needsAdminReply) ||
      activity(b).localeCompare(activity(a)),
  );
}

/**
 * Encode attempts, best first: full size at falling JPEG quality, then smaller
 * scales. `encode` returns null when the browser can't encode.
 */
export const ENCODE_STEPS: { scale: number; quality: number }[] = [
  { scale: 1, quality: 0.82 },
  { scale: 1, quality: 0.65 },
  { scale: 1, quality: 0.5 },
  { scale: 0.75, quality: 0.6 },
  { scale: 0.75, quality: 0.45 },
  { scale: 0.5, quality: 0.5 },
  { scale: 0.35, quality: 0.4 },
];

/** The first encoding that fits `maxBytes` (the smallest attempt when none does is dropped: null). */
export async function fitImage(
  encode: (scale: number, quality: number) => Promise<Blob | null>,
  maxBytes: number = SNAPSHOT_MAX_BYTES,
): Promise<Blob | null> {
  for (const step of ENCODE_STEPS) {
    const blob = await encode(step.scale, step.quality);
    if (!blob) return null;
    if (blob.size <= maxBytes) return blob;
  }
  return null;
}

/**
 * In-app feedback: a signed-in person describes a change they want and the app
 * sends it with a snapshot of the page they were looking at. Reports live in
 * the `feedback` table and bucket (migration 20261016002500_feedback) with real
 * accounts, and in this browser in the demo (./localStore).
 */

/** Longest feedback message or reply, in characters (also a database check). */
export const FEEDBACK_MAX_LENGTH = 2000;
/** Longest outcome reason, in characters (also a database check). */
export const FEEDBACK_REASON_MAX_LENGTH = 1000;
/** The snapshot image is kept under this many bytes. */
export const SNAPSHOT_MAX_BYTES = 400 * 1024;
/** Past this long the dialog opens without a snapshot. */
export const SNAPSHOT_TIMEOUT_MS = 4000;
/** The admin page lists this many of the newest reports. */
export const FEEDBACK_LIST_LIMIT = 100;

export type FeedbackStatus = "new" | "planned" | "implemented" | "not_doing" | "done";

export type FeedbackFilter = "all" | "needs_reply" | FeedbackStatus;

/** One message in a feedback conversation thread (`feedback_replies`). */
export interface FeedbackReply {
  id: string;
  feedbackId: string;
  authorId: string | null;
  authorName: string;
  isAdmin: boolean;
  body: string;
  /** ISO timestamp. */
  createdAt: string;
}

/** Saved with every report (a JSON object in `feedback.context`). */
export interface FeedbackContext {
  /** Path inside the app (no deploy base), and the query string. */
  path: string;
  search: string;
  title: string;
  viewport: { width: number; height: number };
  theme: "light" | "dark";
  userAgent: string;
  /** `brand.slug`. */
  brand: string;
  /** Short git commit of the build, or "dev". */
  appVersion: string;
  /** When the sender pressed Feedback (client clock, ISO). */
  clientTime: string;
  /** The sender's name, so admins who can't see that person still know who wrote it. */
  senderName: string;
}

export interface FeedbackReport {
  id: string;
  message: string;
  /** The sender's person id (null once that person is deleted). */
  senderId: string | null;
  senderName: string;
  context: Partial<FeedbackContext>;
  /** The snapshot's storage path (real accounts) or "idb" (demo); null when there is none. */
  screenshotPath: string | null;
  status: FeedbackStatus;
  /** Optional short explanation set by an admin alongside an outcome. */
  outcomeReason: string | null;
  outcomeBy: string | null;
  outcomeAt: string | null;
  /** True when the sender replied and no admin has responded or updated the outcome since. */
  needsAdminReply: boolean;
  /** Latest reply timestamp, or null when no replies yet. */
  lastReplyAt: string | null;
  /** ISO timestamp. */
  createdAt: string;
  /** Chronological conversation replies (oldest first). */
  replies: FeedbackReply[];
}

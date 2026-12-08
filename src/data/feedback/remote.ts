/**
 * Feedback with real accounts: a row in `feedback` and, when there is a
 * snapshot, an object in the private `feedback` bucket at
 * "<workspace_id>/<feedback_id>.jpg" (uploaded first, so a report never points
 * at a missing image; a retry of the same report reuses the upload). Read
 * back through signed URLs. Senders read their own reports, app admins read
 * all (migration 20261016002500_feedback).
 */
import type { SupabaseClient } from "@supabase/supabase-js";
import { SIGNED_URL_TTL } from "@/data/remote/storage";
import { replyFromRow, reportFromRow, type FeedbackReplyRow, type FeedbackRow } from "./rules";
import {
  type FeedbackContext,
  type FeedbackReply,
  type FeedbackReport,
  type FeedbackStatus,
} from "./types";

export const FEEDBACK_BUCKET = "feedback";

/** Uploads already done in this tab, by report id (a failed insert is retried without re-uploading). */
const uploaded = new Map<string, string>();

export async function sendRemoteReport(
  client: SupabaseClient,
  input: {
    id: string;
    workspaceId: string;
    message: string;
    context: FeedbackContext;
    image: Blob | null;
  },
): Promise<void> {
  let path: string | null = null;
  if (input.image) {
    path = uploaded.get(input.id) ?? `${input.workspaceId}/${input.id}.jpg`;
    if (!uploaded.has(input.id)) {
      const { error } = await client.storage.from(FEEDBACK_BUCKET).upload(path, input.image, {
        contentType: "image/jpeg",
        upsert: false,
      });
      if (error) throw new Error(error.message);
      uploaded.set(input.id, path);
    }
  }
  const { error } = await client.from("feedback").insert({
    id: input.id,
    message: input.message.trim(),
    context: input.context,
    screenshot_path: path,
  });
  if (error) throw new Error(error.message);
  uploaded.delete(input.id);
}

const COLUMNS =
  "id, message, person_id, context, screenshot_path, status, outcome_reason, outcome_by, outcome_at, needs_admin_reply, last_reply_at, created_at, feedback_replies(id, feedback_id, author_id, author_name, is_admin, body, created_at)";

/** The newest reports this caller may read (admins get all; senders get only their own). */
export async function listRemoteReports(
  client: SupabaseClient,
  limit: number,
  opts?: { mineOnly?: boolean; personId?: string },
): Promise<FeedbackReport[]> {
  let q = client
    .from("feedback")
    .select(COLUMNS)
    .order("created_at", { ascending: false })
    .limit(limit);
  if (opts?.mineOnly && opts.personId) {
    q = q.eq("person_id", opts.personId);
  }
  const { data, error } = await q;
  if (error) throw new Error(error.message);
  return ((data ?? []) as unknown as FeedbackRow[]).map(reportFromRow);
}

export async function setRemoteOutcome(
  client: SupabaseClient,
  id: string,
  status: FeedbackStatus,
  outcomeReason?: string | null,
): Promise<void> {
  const reason = status === "new" ? null : outcomeReason?.trim() ? outcomeReason.trim() : null;
  const { data, error } = await client
    .from("feedback")
    .update({ status, outcome_reason: reason })
    .eq("id", id)
    .select("id");
  if (error) throw new Error(error.message);
  // Row-level security hides the row from a non-admin: an update that changed nothing.
  if (!data?.length) throw new Error("You can't change this report.");
}

export async function sendRemoteReply(
  client: SupabaseClient,
  input: { feedbackId: string; body: string },
): Promise<FeedbackReply> {
  const { data, error } = await client
    .from("feedback_replies")
    .insert({ feedback_id: input.feedbackId, body: input.body.trim() })
    .select("id, feedback_id, author_id, author_name, is_admin, body, created_at")
    .single();
  if (error) throw new Error(error.message);
  return replyFromRow(data as FeedbackReplyRow);
}

export async function remoteImageUrl(client: SupabaseClient, path: string): Promise<string | null> {
  const { data, error } = await client.storage
    .from(FEEDBACK_BUCKET)
    .createSignedUrl(path, SIGNED_URL_TTL);
  return error || !data ? null : data.signedUrl;
}

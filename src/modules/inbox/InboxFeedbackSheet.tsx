import { useState, type FormEvent } from "react";
import { Send } from "lucide-react";
import { toast } from "sonner";
import { Sensitive, ToneChip, useIsDesktop } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";
import {
  FEEDBACK_MAX_LENGTH,
  feedbackReplyError,
  feedbackStatusLabel,
  feedbackStatusTone,
  sendFeedbackReply,
  type FeedbackReport,
} from "@/data";
import { sensitive } from "@/lib/sensitive";
import { cn } from "@/lib/utils";
import {
  FeedbackThumbnail,
  OutcomeBanner,
  ReplyBubble,
  formatFeedbackTimestamp,
} from "@/modules/feedback/FeedbackThreadView";

/**
 * Member-facing feedback thread inside /inbox: shows their original report,
 * any outcome set by the app team, chronological replies, and a reply box.
 */
export function InboxFeedbackSheet({
  open,
  onOpenChange,
  report,
  loading,
  error,
  onChanged,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  report: FeedbackReport | null;
  loading: boolean;
  error: string | null;
  onChanged: () => Promise<void>;
}) {
  const desktop = useIsDesktop();
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side={desktop ? "right" : "bottom"}
        className={cn(
          "flex flex-col gap-0 p-0",
          desktop ? "w-full sm:max-w-lg" : "max-h-[92dvh] rounded-t-card pb-safe",
        )}
      >
        <SheetHeader className="border-b border-line px-5 pb-3 pt-4 text-left">
          <SheetTitle className="text-base font-extrabold">Feedback thread</SheetTitle>
          <SheetDescription className="text-[12.5px]">
            Updates and replies from the app team
          </SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-5 pt-4">
          {loading && !report ? (
            <p className="text-sm text-muted-foreground">Loading…</p>
          ) : error ? (
            <p className="text-sm text-bad">{error}</p>
          ) : !report ? (
            <p className="text-sm text-muted-foreground">
              This feedback thread isn&rsquo;t available.
            </p>
          ) : (
            <ThreadBody key={report.id} report={report} onChanged={onChanged} />
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function ThreadBody({
  report,
  onChanged,
}: {
  report: FeedbackReport;
  onChanged: () => Promise<void>;
}) {
  const [replyBody, setReplyBody] = useState("");
  const [replyTouched, setReplyTouched] = useState(false);
  const [sendingReply, setSendingReply] = useState(false);

  const replyProblem = feedbackReplyError(replyBody);
  const replyTooLong = replyBody.trim().length > FEEDBACK_MAX_LENGTH;
  const showReplyProblem = !!replyProblem && (replyTouched || replyTooLong);

  async function sendReply(e?: FormEvent) {
    e?.preventDefault();
    setReplyTouched(true);
    if (replyProblem || sendingReply) return;
    setSendingReply(true);
    try {
      await sendFeedbackReply(report.id, replyBody);
      setReplyBody("");
      setReplyTouched(false);
      await onChanged();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't send your reply.");
    } finally {
      setSendingReply(false);
    }
  }

  return (
    <section aria-label="Feedback thread" className="grid gap-4">
      <div className="flex flex-col gap-3 sm:flex-row">
        <FeedbackThumbnail report={report} />
        <div className="grid min-w-0 flex-1 content-start gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <ToneChip tone={feedbackStatusTone(report.status)}>
              {feedbackStatusLabel(report.status)}
            </ToneChip>
          </div>
          <p className="whitespace-pre-wrap break-words text-[14.5px] leading-relaxed text-foreground">
            <Sensitive kind="message">{report.message}</Sensitive>
          </p>
          <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
            <span className="font-semibold text-foreground">
              <Sensitive kind="name">{report.senderName}</Sensitive>
            </span>
            <span aria-hidden="true">·</span>
            <time dateTime={report.createdAt}>{formatFeedbackTimestamp(report.createdAt)}</time>
          </p>
        </div>
      </div>

      {report.status !== "new" && <OutcomeBanner report={report} />}

      <div className="grid gap-2.5 border-t border-line pt-4">
        <h3 className="text-xs font-bold uppercase tracking-wide text-muted-foreground">
          Conversation
        </h3>
        {report.replies.length === 0 ? (
          <p className="rounded-lg border border-dashed border-line px-3.5 py-3 text-xs text-muted-foreground">
            No replies yet. You can add more details below.
          </p>
        ) : (
          <ol className="grid gap-2.5" aria-label="Replies">
            {report.replies.map((reply) => (
              <ReplyBubble key={reply.id} reply={reply} />
            ))}
          </ol>
        )}

        <form onSubmit={sendReply} className="mt-1 grid gap-2">
          <Label htmlFor={`inbox-feedback-reply-${report.id}`} className="sr-only">
            Write a reply
          </Label>
          <Textarea
            id={`inbox-feedback-reply-${report.id}`}
            {...sensitive("message")}
            value={replyBody}
            onChange={(e) => setReplyBody(e.target.value)}
            onBlur={() => replyBody.length > 0 && setReplyTouched(true)}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                e.preventDefault();
                void sendReply();
              }
            }}
            rows={3}
            disabled={sendingReply}
            aria-invalid={showReplyProblem}
            placeholder="Reply back or add details… (Ctrl+Enter to send)"
          />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-3 text-xs">
              {showReplyProblem ? (
                <span className="text-bad">{replyProblem}</span>
              ) : (
                <span
                  className={cn("tabular-nums text-muted-foreground", replyTooLong && "text-bad")}
                >
                  {replyBody.trim().length} / {FEEDBACK_MAX_LENGTH}
                </span>
              )}
            </div>
            <Button type="submit" size="sm" disabled={sendingReply || showReplyProblem}>
              <Send className="size-3.5" aria-hidden="true" />
              {sendingReply ? "Sending…" : "Send reply"}
            </Button>
          </div>
        </form>
      </div>
    </section>
  );
}

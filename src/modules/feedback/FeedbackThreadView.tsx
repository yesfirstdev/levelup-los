import { useState } from "react";
import { CheckCircle2, Clock, ImageOff, XCircle } from "lucide-react";
import { Sensitive, ToneChip } from "@/components/brand";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  useFeedbackImageUrl,
  type FeedbackReply,
  type FeedbackReport,
  type FeedbackStatus,
} from "@/data";
import { sensitive } from "@/lib/sensitive";
import { cn } from "@/lib/utils";

export const formatFeedbackTimestamp = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

const OUTCOME_HEADLINE: Record<FeedbackStatus, string> = {
  new: "Open",
  planned: "Planned — we decided to implement this",
  implemented: "Implemented",
  not_doing: "Not doing",
  done: "Done",
};

export function OutcomeBanner({ report }: { report: FeedbackReport }) {
  const Icon =
    report.status === "planned" ? Clock : report.status === "not_doing" ? XCircle : CheckCircle2;
  const toneClass =
    report.status === "planned"
      ? "border-warn/40 bg-warn-soft/60 text-warn-ink"
      : report.status === "not_doing"
        ? "border-line bg-surface-2 text-foreground"
        : "border-good/40 bg-good-soft/70 text-good";

  return (
    <div className={cn("grid gap-1 rounded-card border px-3.5 py-3", toneClass)}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 text-[13px] font-bold">
          <Icon className="size-4 shrink-0" aria-hidden="true" />
          {OUTCOME_HEADLINE[report.status]}
        </span>
        {report.outcomeAt && (
          <time dateTime={report.outcomeAt} className="text-[11px] opacity-80">
            {formatFeedbackTimestamp(report.outcomeAt)}
          </time>
        )}
      </div>
      {report.outcomeReason && (
        <p className="min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere] text-[13px] text-foreground">
          <Sensitive kind="message">{report.outcomeReason}</Sensitive>
        </p>
      )}
    </div>
  );
}

export function ReplyBubble({ reply }: { reply: FeedbackReply }) {
  return (
    <li
      className={cn(
        "grid min-w-0 gap-1 rounded-card border px-3.5 py-2.5",
        reply.isAdmin ? "border-primary/25 bg-primary-soft/35" : "border-line bg-surface-2/70",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-1.5">
          <span className="font-bold text-foreground">
            <Sensitive kind="name">{reply.authorName}</Sensitive>
          </span>
          {reply.isAdmin && <ToneChip tone="info">Admin</ToneChip>}
        </div>
        <time dateTime={reply.createdAt} className="text-[11px] text-muted-foreground">
          {formatFeedbackTimestamp(reply.createdAt)}
        </time>
      </div>
      <p className="min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere] text-[13.5px] leading-relaxed text-foreground">
        <Sensitive kind="message">{reply.body}</Sensitive>
      </p>
    </li>
  );
}

export function FeedbackThumbnail({ report }: { report: FeedbackReport }) {
  const url = useFeedbackImageUrl(report);
  const [open, setOpen] = useState(false);
  const box =
    "grid h-24 w-full shrink-0 place-items-center overflow-hidden rounded-lg border border-line bg-surface-2 sm:w-36";
  if (!report.screenshotPath) return null;
  if (url === null)
    return (
      <div className={`${box} text-faint`} role="img" aria-label="Screenshot unavailable">
        <ImageOff className="size-5" aria-hidden="true" />
      </div>
    );
  if (url === undefined) return <div className={`${box} animate-pulse`} aria-hidden="true" />;
  return (
    <>
      <button
        type="button"
        className={`${box} cursor-pointer focus-visible:outline-2 focus-visible:outline-ring`}
        onClick={() => setOpen(true)}
        aria-label="Open the screenshot"
      >
        <img
          {...sensitive("photo")}
          src={url}
          alt=""
          className="size-full object-cover object-top"
        />
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[92dvh] max-w-4xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Screenshot</DialogTitle>
            <DialogDescription>
              <Sensitive kind="name">{report.senderName}</Sensitive>,{" "}
              {formatFeedbackTimestamp(report.createdAt)}
            </DialogDescription>
          </DialogHeader>
          <img
            {...sensitive("photo")}
            src={url}
            alt="What the sender was looking at"
            className="w-full rounded-lg border border-line"
          />
        </DialogContent>
      </Dialog>
    </>
  );
}

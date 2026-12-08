import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, Check, MessageSquareText, Send, ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { EmptyState, PageHeader, Sensitive, ToneChip } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  FEEDBACK_LIST_LIMIT,
  FEEDBACK_LOCAL_ONLY,
  FEEDBACK_MAX_LENGTH,
  FEEDBACK_REASON_MAX_LENGTH,
  FEEDBACK_STATUSES,
  feedbackReasonError,
  feedbackReplyError,
  feedbackStatusLabel,
  feedbackStatusTone,
  filterFeedbackReports,
  inboxOrder,
  sendFeedbackReply,
  setFeedbackOutcome,
  useCurrentUser,
  useFeedbackReports,
  type FeedbackFilter,
  type FeedbackReport,
  type FeedbackStatus,
} from "@/data";
import { sensitive } from "@/lib/sensitive";
import { cn } from "@/lib/utils";
import { shortAgo } from "@/modules/chat/format";
import { FeedbackThumbnail, ReplyBubble, formatFeedbackTimestamp } from "./FeedbackThreadView";

const PAGE =
  "mx-auto grid w-full max-w-5xl content-start gap-4 px-4 py-5 lg:px-[26px] lg:py-[22px]";

/**
 * /settings/feedback (app admins only):
 * Filter by status or "Needs reply", open a thread, set an outcome
 * (planned / implemented / not doing / done / new) with a reason,
 * and reply back and forth with the sender.
 */
export function FeedbackPage({ initialId }: { initialId?: string }) {
  const user = useCurrentUser();
  const admin = !!user.admin;
  const navigate = useNavigate();
  const [filter, setFilter] = useState<FeedbackFilter>("all");
  const [selectedId, setSelectedId] = useState<string | null>(initialId ?? null);
  const { reports, loading, error, reload } = useFeedbackReports(admin, { mineOnly: false });

  useEffect(() => {
    if (!admin) {
      void navigate({ to: "/inbox", replace: true });
    }
  }, [admin, navigate]);

  // Sync deep-linked ?id= changes (e.g. clicking an Inbox notification while already on the page).
  useEffect(() => {
    if (initialId) setSelectedId(initialId);
  }, [initialId]);

  const ordered = useMemo(() => inboxOrder(reports), [reports]);
  const visible = useMemo(() => filterFeedbackReports(ordered, filter), [ordered, filter]);

  // Desktop auto-selects the first visible thread when nothing is selected (or the selection
  // was filtered out). On narrow screens, selecting opens the detail view and Back returns to list.
  const active = useMemo(() => {
    if (selectedId) {
      const exact = visible.find((r) => r.id === selectedId);
      if (exact) return exact;
      const any = ordered.find((r) => r.id === selectedId);
      if (any) return any;
    }
    return visible[0] ?? null;
  }, [selectedId, visible, ordered]);

  // Mobile detail state: explicit selection shows the thread; tapping Back returns to list.
  const [mobileOpen, setMobileOpen] = useState<boolean>(!!initialId);
  useEffect(() => {
    if (initialId) setMobileOpen(true);
  }, [initialId]);

  const counts = useMemo(() => {
    const c: Record<FeedbackFilter, number> = {
      all: ordered.length,
      needs_reply: 0,
      new: 0,
      planned: 0,
      implemented: 0,
      not_doing: 0,
      done: 0,
    };
    for (const r of ordered) {
      if (r.needsAdminReply) c.needs_reply++;
      c[r.status]++;
    }
    return c;
  }, [ordered]);

  if (!admin) {
    return (
      <div className={PAGE}>
        <EmptyState
          icon={<ShieldAlert />}
          title="App admins only"
          body="You don't have access to feedback triage. Replies to any feedback you send appear in your Inbox."
          action={
            <Button asChild size="sm" variant="outline">
              <Link to="/inbox">Go to Inbox</Link>
            </Button>
          }
        />
      </div>
    );
  }

  function selectReport(id: string) {
    setSelectedId(id);
    setMobileOpen(true);
    void navigate({ to: "/settings/feedback", search: { id }, replace: true });
  }

  function backToList() {
    setMobileOpen(false);
    void navigate({ to: "/settings/feedback", search: {}, replace: true });
  }

  const filterChips: { value: FeedbackFilter; label: string }[] = [
    { value: "all", label: "All" },
    { value: "needs_reply", label: "Needs reply" },
    { value: "new", label: "New" },
    { value: "planned", label: "Planned" },
    { value: "implemented", label: "Implemented" },
    { value: "not_doing", label: "Not doing" },
    { value: "done", label: "Done" },
  ];

  const subtitle = FEEDBACK_LOCAL_ONLY
    ? `Reports saved in this browser (latest ${FEEDBACK_LIST_LIMIT})`
    : `Read, reply and decide on feedback people sent (latest ${FEEDBACK_LIST_LIMIT})`;

  return (
    <div className={PAGE}>
      <PageHeader
        title="Feedback"
        subtitle={subtitle}
        crumbs={[{ label: "Settings", link: { to: "/settings" } }, { label: "Feedback" }]}
      />

      {!loading && !error && ordered.length > 0 && (
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter feedback by status">
          {filterChips.map((chip) => {
            const count = counts[chip.value];
            const activeChip = filter === chip.value;
            const highlightNeeds = chip.value === "needs_reply" && count > 0 && !activeChip;
            return (
              <button
                key={chip.value}
                type="button"
                aria-pressed={activeChip}
                onClick={() => setFilter(chip.value)}
                className={cn(
                  "rounded-full border border-line bg-surface px-2.5 py-1 text-[11.5px] font-semibold text-muted-foreground transition-colors hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-ring",
                  highlightNeeds && "border-warn/50 bg-warn-soft text-warn-ink hover:bg-warn-soft",
                  activeChip && "border-foreground bg-foreground text-surface hover:bg-foreground",
                )}
              >
                {chip.label}
                {count > 0 && <span className="ml-1.5 tabular-nums opacity-80">{count}</span>}
              </button>
            );
          })}
        </div>
      )}

      {loading ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : error ? (
        <EmptyState title="Couldn't load feedback" body={error} />
      ) : ordered.length === 0 ? (
        <EmptyState
          icon={<MessageSquareText />}
          title="No feedback yet"
          body="Reports show up here after someone sends one with the Feedback button."
        />
      ) : visible.length === 0 ? (
        <EmptyState
          icon={<MessageSquareText />}
          title="Nothing matches this filter"
          body="Try switching back to All to see the rest of the feedback inbox."
        />
      ) : (
        <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,330px)_minmax(0,1fr)]">
          <ul
            aria-label="Feedback inbox"
            className={cn("grid min-w-0 gap-2", mobileOpen && active ? "hidden lg:grid" : "grid")}
          >
            {visible.map((r) => {
              const isSelected = active?.id === r.id;
              const activityAt = r.lastReplyAt ?? r.createdAt;
              return (
                <li key={r.id} className="min-w-0">
                  <button
                    type="button"
                    onClick={() => selectReport(r.id)}
                    aria-current={isSelected ? "true" : undefined}
                    className={cn(
                      "glass grid w-full min-w-0 gap-1.5 rounded-card border p-3.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                      isSelected
                        ? "border-primary bg-primary-soft/30"
                        : "border-line bg-surface hover:border-primary/40 hover:bg-surface-2/70",
                    )}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <ToneChip tone={feedbackStatusTone(r.status)}>
                          {feedbackStatusLabel(r.status)}
                        </ToneChip>
                        {r.needsAdminReply && <ToneChip tone="warn">Needs reply</ToneChip>}
                      </div>
                      <time dateTime={activityAt} className="text-[11px] tabular-nums text-faint">
                        {shortAgo(activityAt)}
                      </time>
                    </div>
                    <p className="line-clamp-2 min-w-0 [overflow-wrap:anywhere] text-[13.5px] font-medium text-foreground">
                      <Sensitive kind="message">{r.message}</Sensitive>
                    </p>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-muted-foreground">
                      <span className="font-semibold text-foreground">
                        <Sensitive kind="name">{r.senderName}</Sensitive>
                      </span>
                      <span aria-hidden="true">·</span>
                      <span>
                        {r.replies.length === 0
                          ? "No replies"
                          : r.replies.length === 1
                            ? "1 reply"
                            : `${r.replies.length} replies`}
                      </span>
                      {r.outcomeReason && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="truncate">Has reason</span>
                        </>
                      )}
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>

          {active && (
            <div className={cn("min-w-0", !mobileOpen && "hidden lg:sticky lg:top-4 lg:block")}>
              <FeedbackThread
                key={active.id}
                report={active}
                onBack={backToList}
                onChanged={reload}
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function FeedbackThread({
  report,
  onBack,
  onChanged,
}: {
  report: FeedbackReport;
  onBack: () => void;
  onChanged: () => Promise<void>;
}) {
  const [status, setStatus] = useState<FeedbackStatus>(report.status);
  const [reason, setReason] = useState(report.outcomeReason ?? "");
  const [savingOutcome, setSavingOutcome] = useState(false);

  const [replyBody, setReplyBody] = useState("");
  const [sendingReply, setSendingReply] = useState(false);
  const [replyTouched, setReplyTouched] = useState(false);

  useEffect(() => {
    setStatus(report.status);
    setReason(report.outcomeReason ?? "");
  }, [report.status, report.outcomeReason]);

  const page = `${report.context.path ?? ""}${report.context.search ?? ""}` || "Unknown page";
  const reasonProblem = feedbackReasonError(reason);
  const outcomeDirty =
    status !== report.status ||
    (status === "new" ? "" : reason.trim()) !== (report.outcomeReason ?? "");

  const replyProblem = feedbackReplyError(replyBody);
  const replyTooLong = replyBody.trim().length > FEEDBACK_MAX_LENGTH;
  const showReplyProblem = !!replyProblem && (replyTouched || replyTooLong);

  async function saveOutcome(e: FormEvent) {
    e.preventDefault();
    if (savingOutcome || reasonProblem) return;
    setSavingOutcome(true);
    try {
      await setFeedbackOutcome(report.id, status, status === "new" ? null : reason);
      await onChanged();
      toast.success(
        status === "new"
          ? "Feedback reopened"
          : `Outcome saved (${feedbackStatusLabel(status)}) — sender notified`,
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't save the outcome.");
    } finally {
      setSavingOutcome(false);
    }
  }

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
    <section
      aria-label="Feedback thread"
      className="glass grid min-w-0 gap-4 overflow-hidden rounded-card border border-line bg-surface p-4 sm:p-5"
    >
      <div className="lg:hidden">
        <Button type="button" variant="ghost" size="sm" onClick={onBack} className="-ml-2">
          <ArrowLeft className="size-4" aria-hidden="true" /> All feedback
        </Button>
      </div>

      <div className="flex min-w-0 flex-col gap-3 sm:flex-row">
        <FeedbackThumbnail report={report} />
        <div className="grid min-w-0 flex-1 content-start gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <ToneChip tone={feedbackStatusTone(report.status)}>
              {feedbackStatusLabel(report.status)}
            </ToneChip>
            {report.needsAdminReply && <ToneChip tone="warn">Needs reply</ToneChip>}
          </div>
          <p className="min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere] text-[14.5px] leading-relaxed text-foreground">
            <Sensitive kind="message">{report.message}</Sensitive>
          </p>
          <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
            <span className="font-semibold text-foreground">
              <Sensitive kind="name">{report.senderName}</Sensitive>
            </span>
            <span aria-hidden="true">·</span>
            <span className="break-all">{page}</span>
            <span aria-hidden="true">·</span>
            <time dateTime={report.createdAt}>{formatFeedbackTimestamp(report.createdAt)}</time>
            {!report.screenshotPath && (
              <>
                <span aria-hidden="true">·</span>
                <span>No screenshot</span>
              </>
            )}
          </p>
        </div>
      </div>

      <form
        onSubmit={saveOutcome}
        className="grid gap-3 rounded-card border border-line bg-surface-2/60 p-3.5"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Label className="text-xs font-bold uppercase tracking-wide text-muted-foreground">
            Outcome
          </Label>
          {report.outcomeAt && report.status !== "new" && (
            <span className="text-[11.5px] text-muted-foreground">
              Updated{" "}
              <time dateTime={report.outcomeAt}>{formatFeedbackTimestamp(report.outcomeAt)}</time>
            </span>
          )}
        </div>
        <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Feedback outcome">
          {FEEDBACK_STATUSES.map((s) => {
            const picked = status === s;
            return (
              <button
                key={s}
                type="button"
                role="radio"
                aria-checked={picked}
                disabled={savingOutcome}
                onClick={() => setStatus(s)}
                className={cn(
                  "inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                  picked
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-line bg-surface text-muted-foreground hover:bg-surface-2 hover:text-foreground",
                )}
              >
                {picked && <Check className="size-3" aria-hidden="true" />}
                {feedbackStatusLabel(s)}
              </button>
            );
          })}
        </div>
        {status !== "new" && (
          <div className="grid gap-1">
            <Label htmlFor={`outcome-reason-${report.id}`} className="text-xs font-semibold">
              Reason for the sender
            </Label>
            <Textarea
              id={`outcome-reason-${report.id}`}
              {...sensitive("message")}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              rows={2}
              disabled={savingOutcome}
              placeholder="Share a short note explaining the decision (optional)…"
            />
            <div className="flex items-center justify-between gap-2 text-[11.5px]">
              <span className={cn("text-bad", !reasonProblem && "invisible")}>
                {reasonProblem ?? "\u00a0"}
              </span>
              <span
                className={cn(
                  "tabular-nums text-muted-foreground",
                  reason.trim().length > FEEDBACK_REASON_MAX_LENGTH && "text-bad",
                )}
              >
                {reason.trim().length} / {FEEDBACK_REASON_MAX_LENGTH}
              </span>
            </div>
          </div>
        )}
        <div className="flex items-center justify-between gap-2">
          <p className="text-[11.5px] text-muted-foreground">
            {status === "new"
              ? "Reopening clears the saved outcome."
              : "Saving notifies the sender in their Inbox."}
          </p>
          <Button
            type="submit"
            size="sm"
            disabled={savingOutcome || !!reasonProblem || !outcomeDirty}
          >
            {savingOutcome ? "Saving…" : "Save outcome"}
          </Button>
        </div>
      </form>

      <div className="grid gap-2.5 border-t border-line pt-4">
        <h3 className="text-xs font-bold uppercase tracking-wide text-muted-foreground">
          Conversation
        </h3>
        {report.replies.length === 0 ? (
          <p className="rounded-lg border border-dashed border-line px-3.5 py-3 text-xs text-muted-foreground">
            No replies yet. Send a message below and the sender will get a notification.
          </p>
        ) : (
          <ol className="grid min-w-0 gap-2.5" aria-label="Replies">
            {report.replies.map((reply) => (
              <ReplyBubble key={reply.id} reply={reply} />
            ))}
          </ol>
        )}

        <form onSubmit={sendReply} className="mt-1 grid gap-2">
          <Label htmlFor={`feedback-reply-${report.id}`} className="sr-only">
            Write a reply
          </Label>
          <Textarea
            id={`feedback-reply-${report.id}`}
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
            placeholder="Reply to the sender… (Ctrl+Enter to send)"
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
            <Button
              type="submit"
              size="sm"
              disabled={sendingReply || !replyBody.trim() || replyTooLong}
            >
              <Send className="size-3.5" aria-hidden="true" />
              {sendingReply ? "Sending…" : "Send reply"}
            </Button>
          </div>
        </form>
      </div>
    </section>
  );
}

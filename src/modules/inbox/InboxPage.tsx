import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { Bell, CheckCheck } from "lucide-react";
import { EmptyState, PageHeader } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { markAllNotificationsRead, useCurrentUser, useFeature, useFeedbackReports } from "@/data";
import { InboxFeedbackSheet } from "./InboxFeedbackSheet";
import { useInboxRows } from "./model";
import { NotificationRow } from "./NotificationRow";

type Filter = "all" | "needs" | "mentions";

/** Notifications: approvals and reports first-class, then mentions, replies, wins, events, check-ins. */
export function InboxPage({ initialFeedbackId }: { initialFeedbackId?: string }) {
  const rows = useInboxRows();
  const chats = useFeature("chats");
  const user = useCurrentUser();
  const navigate = useNavigate();
  const [filter, setFilter] = useState<Filter>("all");
  const [selectedFeedbackId, setSelectedFeedbackId] = useState<string | null>(
    initialFeedbackId ?? null,
  );

  useEffect(() => {
    setSelectedFeedbackId(initialFeedbackId ?? null);
  }, [initialFeedbackId]);

  const { reports, loading, error, reload } = useFeedbackReports(!!selectedFeedbackId, {
    mineOnly: !user.admin,
  });

  const activeFeedback = useMemo(
    () => (selectedFeedbackId ? (reports.find((r) => r.id === selectedFeedbackId) ?? null) : null),
    [selectedFeedbackId, reports],
  );

  const openFeedback = (id: string) => {
    setSelectedFeedbackId(id);
    void navigate({ to: "/inbox", search: { feedback: id }, replace: true });
  };

  const closeFeedback = () => {
    setSelectedFeedbackId(null);
    void navigate({ to: "/inbox", search: {}, replace: true });
  };

  const needs = rows.filter((r) => r.needsYou).length;
  const unread = rows.filter((r) => r.unread).length;
  const shown = useMemo(
    () =>
      rows.filter((r) =>
        filter === "needs"
          ? r.needsYou
          : filter === "mentions"
            ? r.type === "mention" || r.type === "reply"
            : true,
      ),
    [rows, filter],
  );
  const chips: { value: Filter; label: string; count?: number }[] = [
    { value: "all", label: "All" },
    { value: "needs", label: "Needs you", count: needs },
    // Mentions and replies only come from chats.
    ...(chats ? [{ value: "mentions" as const, label: "Mentions" }] : []),
  ];

  return (
    <div className="mx-auto grid w-full max-w-3xl content-start gap-4 px-4 py-5 lg:px-[26px] lg:py-[22px]">
      <PageHeader
        title="Inbox"
        subtitle={unread ? `${unread} unread` : "You're all caught up"}
        actions={
          <Button
            variant="outline"
            size="sm"
            disabled={unread === 0}
            onClick={() => markAllNotificationsRead()}
          >
            <CheckCheck /> Mark all read
          </Button>
        }
      />
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter notifications">
        {chips.map((c) => (
          <button
            key={c.value}
            type="button"
            aria-pressed={filter === c.value}
            onClick={() => setFilter(c.value)}
            className={cn(
              "rounded-full border border-line px-2.5 py-1 text-[11.5px] font-semibold text-muted-foreground hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-ring",
              filter === c.value &&
                "border-foreground bg-foreground text-surface hover:bg-foreground",
            )}
          >
            {c.label}
            {c.count ? <span className="ml-1 tabular-nums">{c.count}</span> : null}
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        <EmptyState
          icon={<Bell />}
          title={filter === "all" ? "No notifications yet" : "Nothing here"}
          body={
            filter === "needs"
              ? "Drafts to approve and reports to review show up here."
              : chats
                ? "Mentions, replies, wins and check-ins from your chats show up here."
                : "Assigned tasks and requests to see your pipeline numbers show up here."
          }
        />
      ) : (
        <section className="rounded-card border border-line bg-surface px-4 py-1.5 sm:px-[18px]">
          <ul aria-label="Notifications">
            {shown.map((r) => (
              <NotificationRow key={r.key} row={r} onOpenFeedback={openFeedback} />
            ))}
          </ul>
        </section>
      )}
      <InboxFeedbackSheet
        open={!!selectedFeedbackId}
        onOpenChange={(open) => {
          if (!open) closeFeedback();
        }}
        report={activeFeedback}
        loading={loading}
        error={error}
        onChanged={reload}
      />
    </div>
  );
}

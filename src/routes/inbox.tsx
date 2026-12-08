import { pageTitle } from "@/lib/brand";
import { createFileRoute } from "@tanstack/react-router";
import { InboxPage } from "@/modules/inbox/InboxPage";

const str = (v: unknown) => (typeof v === "string" && v.trim() ? v.trim() : undefined);

export const Route = createFileRoute("/inbox")({
  head: () => ({
    meta: [
      { title: pageTitle("Inbox") },
      {
        name: "description",
        content: "Mentions, replies, approvals, reports, wins and check-ins in one list.",
      },
    ],
  }),
  validateSearch: (s: Record<string, unknown>): { feedback?: string } => ({
    feedback: str(s.feedback),
  }),
  component: InboxRoute,
});

function InboxRoute() {
  const { feedback } = Route.useSearch();
  return <InboxPage initialFeedbackId={feedback} />;
}

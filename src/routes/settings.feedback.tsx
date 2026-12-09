import { pageTitle } from "@/lib/brand";
import { createFileRoute } from "@tanstack/react-router";
import { FeedbackPage } from "@/modules/feedback/FeedbackPage";

const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);

export const Route = createFileRoute("/settings/feedback")({
  head: () => ({
    meta: [
      { title: pageTitle("Feedback") },
      { name: "description", content: "Read and reply to feedback sent from the app." },
    ],
  }),
  validateSearch: (s: Record<string, unknown>): { id?: string } => ({
    id: str(s.id),
  }),
  component: FeedbackRoute,
});

function FeedbackRoute() {
  const { id } = Route.useSearch();
  return <FeedbackPage initialId={id} />;
}

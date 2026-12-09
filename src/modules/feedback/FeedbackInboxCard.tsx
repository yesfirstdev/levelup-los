import { MessageSquareText } from "lucide-react";
import { ActionRow, SectionCard, ToneChip } from "@/components/brand";
import { useCurrentUser, useFeedbackReports } from "@/data";

/**
 * On Settings: shows app admins the feedback inbox link and how many threads
 * are waiting for an admin reply. Hidden for non-admins (replies appear in /inbox).
 */
export function FeedbackInboxCard() {
  const admin = !!useCurrentUser().admin;
  const { reports } = useFeedbackReports(admin);
  if (!admin) return null;

  const needsReply = reports.filter((r) => r.needsAdminReply).length;

  return (
    <SectionCard title="Feedback">
      <ActionRow
        icon={MessageSquareText}
        iconTone="info"
        title="Feedback inbox"
        meta={
          needsReply > 0
            ? `${needsReply} waiting for a reply · Read, reply and decide on feedback`
            : "Read, reply and decide on feedback people sent"
        }
        action={
          needsReply > 0 ? (
            <ToneChip tone="warn">{needsReply} needs reply</ToneChip>
          ) : reports.length > 0 ? (
            <span className="text-xs font-semibold tabular-nums text-muted-foreground">
              {reports.length}
            </span>
          ) : undefined
        }
        link={{ to: "/settings/feedback" }}
      />
    </SectionCard>
  );
}

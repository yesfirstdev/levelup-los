import { useState } from "react";
import { toast } from "sonner";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { toastWithUndo } from "@/components/log/quickLog";
import {
  REFERRAL_SOURCE,
  getPerson,
  getStageNames,
  isAfterRegisteredStep,
  isRegisteredPerson,
  movePipelineCard,
  useStageNames,
  type MoveFailure,
  type PipelineColumn,
} from "@/data";
import { closeInviteDialog, openInviteDialog } from "@/modules/invites/inviteDialogStore";
import { forgetPersonInvite } from "@/modules/invites/personInvites";

import { Sensitive } from "@/components/brand";
const FAILURE: Record<MoveFailure, string> = {
  "no-access": "Candidates don't have a pipeline yet.",
  "not-found": "That person isn't on your team.",
  "not-a-prospect": "Only prospects move on the board.",
  "not-on-board": "That card is off the board.",
  "unknown-column": "That column isn't on this board.",
  "same-column": "Already there.",
  "registered-only": "Steps after Registered are for people who have registered.",
  "after-registered-only":
    "A registered person moves only between Registered and the steps after it.",
};

/**
 * Move a card with an Undo toast. Moving into Registered asks first (the
 * person becomes an apprentice from today). Render `dialog` once.
 */
export function useMoveCard(columns: PipelineColumn[]) {
  const [confirm, setConfirm] = useState<{ personId: string; name: string } | null>(null);
  const stages = useStageNames("recruiting");

  const doMove = (personId: string, name: string, to: string) => {
    const r = movePipelineCard(personId, to);
    if (!r.ok) {
      if (r.reason !== "same-column") toast.error(FAILURE[r.reason]);
      return;
    }
    const label =
      columns.find((c) => c.id === to)?.label ?? getStageNames("recruiting").band(r.move.milestone);
    toastWithUndo(
      r.registered ? `${name} moved to ${label}: now an apprentice` : `${name} moved to ${label}`,
      r.registered
        ? () => {
            // Undoing a registration also withdraws a sign-in invite sent since.
            r.undo();
            closeInviteDialog(personId);
            forgetPersonInvite(personId);
          }
        : r.undo,
      {
        undoneMessage: "Move undone",
        description:
          to === REFERRAL_SOURCE ? "Open their card to add the names they pass on." : undefined,
      },
    );
    // Offer a sign-in once the person is registered (the dialog lives in the app shell).
    if (r.registered) openInviteDialog(personId, "congrats");
  };

  const move = (personId: string, name: string, to: string) => {
    // Only a prospect is registered by reaching Registered: a registered person's card moving back to it needs no question.
    const person = getPerson(personId);
    if (to === "registered" && !(person && isRegisteredPerson(person)))
      setConfirm({ personId, name });
    else doMove(personId, name, to);
  };

  /** Steps after Registered on this board: the person's card stays on it, in Registered. */
  const staysOnBoard = columns.some((c) => isAfterRegisteredStep(c));

  const dialog = (
    <AlertDialog open={!!confirm} onOpenChange={(o) => !o && setConfirm(null)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>
            Move <Sensitive kind="name">{confirm?.name}</Sensitive> to {stages.name("registered")}?
          </AlertDialogTitle>
          <AlertDialogDescription>
            Reaching {stages.name("registered")} registers them: they become an apprentice from
            today and{" "}
            {staysOnBoard
              ? `their card stays on the board in ${stages.name("registered")}`
              : "leave the board"}
            . Their IBO and LTD numbers can be added on their profile.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            onClick={() => {
              if (confirm) doMove(confirm.personId, confirm.name, "registered");
              setConfirm(null);
            }}
          >
            Move
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );

  return { move, dialog };
}

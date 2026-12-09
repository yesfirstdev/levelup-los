import { useState, type FormEvent } from "react";
import { Link } from "@tanstack/react-router";
import {
  ArchiveRestore,
  ArrowRightLeft,
  CalendarClock,
  ExternalLink,
  Mail,
  Pencil,
  Phone,
  Sparkles,
} from "lucide-react";
import { toast } from "sonner";
import {
  PersonAvatar,
  RatingChip,
  RatingPicker,
  Sensitive,
  TierBadge,
  TierPicker,
  ToneChip,
} from "@/components/brand";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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
  addContactToRecruiting,
  isRevisitOutcomeColumn,
  moveCustomerCard,
  updatePerson,
  useCurrentUser,
  useCustomerBoard,
  usePerson,
  useProspectPipeline,
  useStageNames,
  useUnlocks,
  type BoardCard,
  type BoardKind,
  type ContactRating,
  type ListTier,
  type PipelineColumn,
} from "@/data";
import { localDate } from "@/lib/dates";
import { sensitive } from "@/lib/sensitive";
import { CardFollowups } from "./CardFollowups";
import { ageLong } from "./format";
import { MoveMenu } from "./moveCard";
import { ReferralsBlock } from "./Referrals";
import type { TakeOffBoardTarget } from "./TakeOffBoardDialog";

export interface CardSheetProps {
  board: BoardKind;
  card: BoardCard | null;
  columnLabel: string;
  columns: PipelineColumn<string>[];
  bands?: readonly { id: string; label: string }[];
  readOnly?: boolean;
  onClose: () => void;
  onMove: (card: BoardCard, toColumn: string) => void;
  onTakeOffBoard: (target: TakeOffBoardTarget) => void;
  onSwitchBoard?: (board: BoardKind) => void;
}

export function CardSheet({
  board,
  card,
  columnLabel,
  columns,
  bands,
  readOnly = false,
  onClose,
  onMove,
  onTakeOffBoard,
  onSwitchBoard,
}: CardSheetProps) {
  const me = useCurrentUser();
  const person = usePerson(card?.personId ?? "");
  const customerBoard = useCustomerBoard("team", localDate().slice(0, 7));
  const recruitingView = useProspectPipeline(card?.personId);
  const unlocks = useUnlocks();
  const customerStageNames = useStageNames("customer");
  const recruitingStageNames = useStageNames("recruiting");

  const currentKey = card ? `${board}:${card.personId}` : null;
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [howKnown, setHowKnown] = useState("");
  const [notes, setNotes] = useState("");

  if (!card) return null;

  const editingDetails = editingKey === currentKey;
  const canEdit = !readOnly && (card.canEdit ?? true);
  const displayName = person?.name ?? card.name;
  const currentTier = (person?.listTier ?? card.listTier) as ListTier | null | undefined;
  const currentRating = (person?.rating ?? card.rating) as ContactRating | null | undefined;
  const currentPhone = person?.phone ?? "";
  const currentEmail = person?.email ?? "";
  const currentHowKnown = person?.howKnown ?? card.source ?? "";
  const currentNotes = person?.notes ?? "";

  const isRegistered = board === "recruiting" && card.column === "registered";
  const isOutcome = isRevisitOutcomeColumn(card.column);
  const isMine = card.ownerId === me.personId;
  const today = localDate();
  const isRevisitDue = card.revisitAt != null && card.revisitAt.slice(0, 10) <= today;

  const openDetailsEditor = () => {
    setPhone(currentPhone);
    setEmail(currentEmail);
    setHowKnown(currentHowKnown);
    setNotes(currentNotes);
    setEditingKey(currentKey);
  };

  const handleSaveDetails = (e: FormEvent) => {
    e.preventDefault();
    if (!person) return;
    updatePerson(person.id, {
      phone: phone.trim() || undefined,
      email: email.trim() || undefined,
      howKnown: howKnown.trim() || undefined,
      notes: notes.trim() || undefined,
    });
    setEditingKey(null);
    toast.success("Contact details updated");
  };

  const handleTierChange = (next: ListTier | null) => {
    if (!canEdit || !person) return;
    updatePerson(person.id, { listTier: next ?? undefined });
    if (next) toast.success(`Updated tier to ${next}`);
  };

  const handleRatingChange = (next: ContactRating | null) => {
    if (!canEdit || !person) return;
    updatePerson(person.id, { rating: next ?? undefined });
    toast.success(next ? `Updated heat to ${next}` : "Cleared heat");
  };

  const handleAddToOtherBoard = (targetBoard: BoardKind) => {
    if (!canEdit || !person) return;
    if (targetBoard === "customer") {
      const res = moveCustomerCard(person.id, "contact");
      if (!res.ok) {
        toast.error(res.reason ?? "Could not add to customer pipeline");
        return;
      }
      toast.success(`Added ${displayName} to ${customerStageNames.name("contact")}`);
      return;
    }
    const res = addContactToRecruiting(person.id, "contact");
    if (!res) {
      toast.error("Could not add to recruiting pipeline");
      return;
    }
    toast.success(`Added ${displayName} to ${recruitingStageNames.name("contact")}`);
  };

  const recruitingUnlocked = unlocks.can.team;
  const recruitingColLabel = recruitingView?.column?.label ?? null;
  let customerColLabel: string | null = board === "customer" ? columnLabel : null;
  if (!customerColLabel && customerBoard) {
    for (const b of customerBoard.bands) {
      for (const col of b.columns) {
        if (col.column.id === "revisit") continue;
        if (col.cards.some((c) => c.personId === card.personId)) {
          customerColLabel = col.column.label;
          break;
        }
      }
      if (customerColLabel) break;
    }
  }

  return (
    <Sheet open={!!card} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader className="gap-2 border-b border-line-2 pb-4">
          <div className="flex items-start gap-3">
            <PersonAvatar
              name={displayName}
              stage={person?.bizClass}
              size="md"
              className="mt-0.5 shrink-0"
            />
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <SheetTitle className="truncate text-lg">
                <Sensitive kind="name">{displayName}</Sensitive>
              </SheetTitle>
              <SheetDescription className="flex flex-wrap items-center gap-1.5 text-xs">
                <ToneChip tone="neutral">{columnLabel}</ToneChip>
                {card.days > 0 ? (
                  <span className="text-muted-foreground">{ageLong(card.days)} in stage</span>
                ) : null}
                {readOnly || card.canEdit === false ? (
                  <ToneChip tone="info">View only</ToneChip>
                ) : null}
                {card.ownerName && !isMine ? (
                  <span className="text-muted-foreground">
                    · Owner: <Sensitive kind="name">{card.ownerName}</Sensitive>
                  </span>
                ) : null}
              </SheetDescription>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 pt-1">
            {canEdit && !isRegistered ? (
              <MoveMenu
                columns={columns}
                bands={bands}
                current={card.column}
                onMove={(toCol) => onMove(card, toCol)}
              >
                <Button type="button" size="sm" variant="outline" className="h-8 gap-1.5">
                  <ArrowRightLeft className="h-3.5 w-3.5" aria-hidden="true" />
                  Move to…
                </Button>
              </MoveMenu>
            ) : null}

            {canEdit && !isRegistered ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() =>
                  onTakeOffBoard({
                    board,
                    personId: card.personId,
                    name: displayName,
                    currentColumn: card.column,
                    revisitAt: card.revisitAt ?? null,
                    revisitNote: card.revisitNote ?? null,
                  })
                }
                className="h-8 gap-1.5"
              >
                <ArchiveRestore className="h-3.5 w-3.5" aria-hidden="true" />
                {isOutcome ? "Update revisit" : "Take off the board"}
              </Button>
            ) : null}

            <Link
              to="/people/$id"
              params={{ id: card.personId }}
              onClick={onClose}
              className="inline-flex h-8 items-center gap-1 rounded-md border border-line bg-surface px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-surface-2"
            >
              <span>Open profile</span>
              <ExternalLink className="h-3 w-3" aria-hidden="true" />
            </Link>
          </div>
        </SheetHeader>

        <div className="flex flex-col gap-5 py-4">
          {isOutcome || card.revisitAt || card.revisitNote ? (
            <section
              aria-label="Revisit schedule"
              className="flex flex-col gap-1.5 rounded-xl border border-line bg-surface-2/50 p-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                  <CalendarClock className="h-3.5 w-3.5 text-primary" />
                  {card.column === "do_not_contact"
                    ? "Do not contact"
                    : card.revisitAt
                      ? `Revisit on ${card.revisitAt.slice(0, 10)}`
                      : "Paused (no revisit date)"}
                </span>
                {isRevisitDue && card.column !== "do_not_contact" ? (
                  <ToneChip tone="warn">Ready to revisit</ToneChip>
                ) : null}
              </div>
              {card.revisitNote ? (
                <p className="text-muted-foreground">
                  <Sensitive kind="note">{card.revisitNote}</Sensitive>
                </p>
              ) : null}
            </section>
          ) : null}

          <section className="grid gap-3 rounded-xl border border-line bg-surface p-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                List tier
              </span>
              {canEdit ? (
                <TierPicker value={currentTier ?? null} onChange={handleTierChange} />
              ) : currentTier ? (
                <div>
                  <TierBadge tier={currentTier} />
                </div>
              ) : (
                <span className="text-xs text-muted-foreground">Not set</span>
              )}
            </div>

            <div className="flex flex-col gap-1.5">
              <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                Heat
              </span>
              {canEdit ? (
                <RatingPicker value={currentRating ?? null} onChange={handleRatingChange} />
              ) : currentRating ? (
                <div>
                  <RatingChip rating={currentRating} />
                </div>
              ) : (
                <span className="text-xs text-muted-foreground">Not set</span>
              )}
            </div>
          </section>

          <section className="flex flex-col gap-2 rounded-xl border border-line bg-surface p-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Contact details
              </h3>
              {canEdit && !editingDetails ? (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={openDetailsEditor}
                  className="h-7 gap-1 px-2 text-xs"
                >
                  <Pencil className="h-3 w-3" aria-hidden="true" />
                  Edit
                </Button>
              ) : null}
            </div>

            {editingDetails ? (
              <form onSubmit={handleSaveDetails} className="flex flex-col gap-2.5">
                <div className="grid gap-2.5 sm:grid-cols-2">
                  <div className="flex flex-col gap-1">
                    <Label htmlFor="sheet-phone" className="text-xs">
                      Phone
                    </Label>
                    <Input
                      id="sheet-phone"
                      value={phone}
                      onChange={(e) => setPhone(e.target.value)}
                      {...sensitive("phone")}
                    />
                  </div>
                  <div className="flex flex-col gap-1">
                    <Label htmlFor="sheet-email" className="text-xs">
                      Email
                    </Label>
                    <Input
                      id="sheet-email"
                      type="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      {...sensitive("email")}
                    />
                  </div>
                </div>
                <div className="flex flex-col gap-1">
                  <Label htmlFor="sheet-how" className="text-xs">
                    How you know them
                  </Label>
                  <Input
                    id="sheet-how"
                    value={howKnown}
                    onChange={(e) => setHowKnown(e.target.value)}
                    {...sensitive("note")}
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <Label htmlFor="sheet-notes" className="text-xs">
                    Notes
                  </Label>
                  <Textarea
                    id="sheet-notes"
                    rows={2}
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    {...sensitive("note")}
                  />
                </div>
                <div className="flex justify-end gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    onClick={() => setEditingKey(null)}
                  >
                    Cancel
                  </Button>
                  <Button type="submit" size="sm">
                    Save
                  </Button>
                </div>
              </form>
            ) : (
              <dl className="grid gap-1.5 text-xs">
                <div className="flex items-center gap-2 text-muted-foreground">
                  <Phone className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                  <dt className="sr-only">Phone</dt>
                  <dd>
                    {currentPhone ? (
                      <Sensitive kind="phone">{currentPhone}</Sensitive>
                    ) : (
                      <span className="text-muted-foreground">No phone</span>
                    )}
                  </dd>
                </div>
                <div className="flex items-center gap-2 text-muted-foreground">
                  <Mail className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                  <dt className="sr-only">Email</dt>
                  <dd>
                    {currentEmail ? (
                      <Sensitive kind="email">{currentEmail}</Sensitive>
                    ) : (
                      <span className="text-muted-foreground">No email</span>
                    )}
                  </dd>
                </div>
                {currentHowKnown ? (
                  <div className="text-muted-foreground">
                    <span className="text-muted-foreground">How known: </span>
                    <Sensitive kind="note">{currentHowKnown}</Sensitive>
                  </div>
                ) : null}
                {currentNotes ? (
                  <div className="text-muted-foreground">
                    <span className="text-muted-foreground">Notes: </span>
                    <Sensitive kind="note">{currentNotes}</Sensitive>
                  </div>
                ) : null}
              </dl>
            )}
          </section>

          <section className="flex flex-col gap-2 rounded-xl border border-line bg-surface p-3 text-xs">
            <h3 className="font-semibold uppercase tracking-wide text-muted-foreground">
              Pipeline status
            </h3>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-muted-foreground">Customer pipeline:</span>
              {customerColLabel ? (
                <div className="flex items-center gap-1.5">
                  <ToneChip tone="neutral">{customerColLabel}</ToneChip>
                  {board !== "customer" && onSwitchBoard ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      onClick={() => {
                        onClose();
                        onSwitchBoard("customer");
                      }}
                      className="h-6 px-2 text-xs"
                    >
                      View
                    </Button>
                  ) : null}
                </div>
              ) : canEdit ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => handleAddToOtherBoard("customer")}
                  className="h-7 text-xs"
                >
                  <Sparkles className="mr-1 h-3 w-3" aria-hidden="true" />
                  Add to Customer pipeline
                </Button>
              ) : (
                <span className="text-muted-foreground">Not added</span>
              )}
            </div>

            {recruitingUnlocked ? (
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-muted-foreground">Recruiting pipeline:</span>
                {recruitingColLabel ? (
                  <div className="flex items-center gap-1.5">
                    <ToneChip tone="neutral">{recruitingColLabel}</ToneChip>
                    {board !== "recruiting" && onSwitchBoard ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        onClick={() => {
                          onClose();
                          onSwitchBoard("recruiting");
                        }}
                        className="h-6 px-2 text-xs"
                      >
                        View
                      </Button>
                    ) : null}
                  </div>
                ) : canEdit ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => handleAddToOtherBoard("recruiting")}
                    className="h-7 text-xs"
                  >
                    <Sparkles className="mr-1 h-3 w-3" aria-hidden="true" />
                    Add to Recruiting pipeline
                  </Button>
                ) : (
                  <span className="text-muted-foreground">Not added</span>
                )}
              </div>
            ) : null}
          </section>

          <CardFollowups card={{ board, id: card.personId }} />

          <ReferralsBlock
            target={{ kind: "person", id: card.personId }}
            name={displayName}
            ownerId={card.ownerId}
            board={board}
            source={!isOutcome && card.column !== "not_contacted"}
          />
        </div>
      </SheetContent>
    </Sheet>
  );
}

import { useMemo, useState, type FormEvent } from "react";
import { Check, Plus, Search, UserPlus } from "lucide-react";
import { toast } from "sonner";
import { RatingChip, RatingPicker, Sensitive, TierBadge, TierPicker } from "@/components/brand";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  addContactToRecruiting,
  addCustomerContact,
  addPipelineProspect,
  moveCustomerCard,
  movePipelineCard,
  updatePerson,
  useVisibleContacts,
  type BoardKind,
  type ContactRating,
  type ListTier,
} from "@/data";
import { sensitive } from "@/lib/sensitive";
import { cn } from "@/lib/utils";

export interface ExistingCardInfo {
  personId: string;
  column: string;
  columnLabel: string;
}

export interface ContactPickerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  board: BoardKind;
  targetColumn: { id: string; label: string } | null;
  /** Map from personId -> current card on this board, if already placed. */
  boardCardsByPersonId: Map<string, ExistingCardInfo>;
}

export function ContactPickerDialog({
  open,
  onOpenChange,
  board,
  targetColumn,
  boardCardsByPersonId,
}: ContactPickerDialogProps) {
  const contacts = useVisibleContacts();

  const [query, setQuery] = useState("");
  const [creating, setCreating] = useState(false);

  // New contact form fields
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [howKnown, setHowKnown] = useState("");
  const [tier, setTier] = useState<ListTier>("B");
  const [rating, setRating] = useState<ContactRating | null>("warm");
  const [formError, setFormError] = useState<string | null>(null);

  const activeContacts = useMemo(
    () =>
      contacts
        .filter((c) => c.archivedAt == null)
        .filter((c) => {
          const q = query.trim().toLowerCase();
          if (!q) return true;
          return (
            c.name.toLowerCase().includes(q) ||
            (c.phone ?? "").toLowerCase().includes(q) ||
            (c.email ?? "").toLowerCase().includes(q) ||
            (c.howKnown ?? "").toLowerCase().includes(q)
          );
        }),
    [contacts, query],
  );

  const resetForm = () => {
    setName("");
    setPhone("");
    setEmail("");
    setHowKnown("");
    setTier("B");
    setRating("warm");
    setFormError(null);
    setCreating(false);
    setQuery("");
  };

  const handleOpenChange = (next: boolean) => {
    if (!next) resetForm();
    onOpenChange(next);
  };

  if (!targetColumn) return null;

  const placeExistingContact = (personId: string, personName: string) => {
    const existing = boardCardsByPersonId.get(personId);
    if (existing && existing.column === targetColumn.id) {
      toast.info(`${personName} is already in ${targetColumn.label}`);
      handleOpenChange(false);
      return;
    }

    if (board === "customer") {
      const res = moveCustomerCard(personId, targetColumn.id);
      if (!res.ok) {
        toast.error(res.reason ?? "Could not place contact in column");
        return;
      }
    } else if (existing) {
      const res = movePipelineCard(personId, targetColumn.id);
      if (!res.ok) {
        toast.error(res.reason ?? "Could not move contact");
        return;
      }
    } else {
      const res = addContactToRecruiting(personId, targetColumn.id);
      if (!res) {
        toast.error("Could not add contact to recruiting board");
        return;
      }
    }

    toast.success(`Placed ${personName} in ${targetColumn.label}`);
    handleOpenChange(false);
  };

  const handleCreateAndPlace = (e: FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setFormError("Name is required.");
      return;
    }

    if (board === "customer") {
      const created = addCustomerContact({
        name: trimmed,
        phone: phone.trim() || undefined,
        email: email.trim() || undefined,
        howKnown: howKnown.trim() || undefined,
        listTier: tier,
        rating,
        column: targetColumn.id,
      });
      if (!created.ok) {
        setFormError(created.error ?? "Could not add contact.");
        return;
      }
    } else {
      const created = addPipelineProspect({
        name: trimmed,
        phone: phone.trim() || undefined,
        source: howKnown.trim() || undefined,
        listTier: tier,
        rating,
        column: targetColumn.id,
      });
      if (!created) {
        setFormError("Could not add contact to recruiting pipeline.");
        return;
      }
      if (email.trim() || howKnown.trim()) {
        updatePerson(created.person.id, {
          email: email.trim() || undefined,
          howKnown: howKnown.trim() || undefined,
        });
      }
    }

    toast.success(`Added ${trimmed} to ${targetColumn.label}`);
    handleOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Plus className="h-4 w-4 text-primary" aria-hidden="true" />
            <span>Add to {targetColumn.label}</span>
          </DialogTitle>
          <DialogDescription>
            Pick an existing active contact or create a new contact directly into{" "}
            {targetColumn.label}.
          </DialogDescription>
        </DialogHeader>

        <div className="flex items-center justify-between gap-2">
          <Button
            type="button"
            variant={creating ? "outline" : "default"}
            size="sm"
            onClick={() => setCreating(false)}
            className="flex-1"
          >
            Existing contacts
          </Button>
          <Button
            type="button"
            variant={creating ? "default" : "outline"}
            size="sm"
            onClick={() => setCreating(true)}
            className="flex-1 gap-1.5"
          >
            <UserPlus className="h-3.5 w-3.5" aria-hidden="true" />
            New contact
          </Button>
        </div>

        {creating ? (
          <form onSubmit={handleCreateAndPlace} className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <Label htmlFor="picker-new-name" className="text-xs">
                Name
              </Label>
              <Input
                id="picker-new-name"
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (formError) setFormError(null);
                }}
                placeholder="Full name"
                autoFocus
                {...sensitive("name")}
              />
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <span className="text-xs font-medium text-foreground">List tier</span>
                <TierPicker value={tier} onChange={(next) => setTier(next ?? "B")} />
              </div>
              <div className="flex flex-col gap-1">
                <span className="text-xs font-medium text-foreground">Heat</span>
                <RatingPicker value={rating} onChange={(next) => setRating(next)} />
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <Label htmlFor="picker-new-phone" className="text-xs">
                  Phone (optional)
                </Label>
                <Input
                  id="picker-new-phone"
                  value={phone}
                  onChange={(e) => setPhone(e.target.value)}
                  placeholder="Phone number"
                  {...sensitive("phone")}
                />
              </div>
              <div className="flex flex-col gap-1">
                <Label htmlFor="picker-new-email" className="text-xs">
                  Email (optional)
                </Label>
                <Input
                  id="picker-new-email"
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="Email address"
                  {...sensitive("email")}
                />
              </div>
            </div>

            <div className="flex flex-col gap-1">
              <Label htmlFor="picker-new-how" className="text-xs">
                How you know them (optional)
              </Label>
              <Input
                id="picker-new-how"
                value={howKnown}
                onChange={(e) => setHowKnown(e.target.value)}
                placeholder="Met at coworking, friend of Jordan…"
                {...sensitive("note")}
              />
            </div>

            {formError ? (
              <p role="alert" className="text-xs text-bad">
                {formError}
              </p>
            ) : null}

            <div className="flex justify-end gap-2 pt-1">
              <Button type="button" variant="ghost" onClick={() => handleOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit">Add to {targetColumn.label}</Button>
            </div>
          </form>
        ) : (
          <div className="flex flex-col gap-2.5">
            <div className="relative">
              <Search
                className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <Input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search active contacts…"
                aria-label="Search active contacts"
                className="pl-8"
                autoFocus
              />
            </div>

            {activeContacts.length === 0 ? (
              <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed border-line p-6 text-center">
                <p className="text-sm text-muted-foreground">No matching active contacts found.</p>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    if (query.trim() && !name) setName(query.trim());
                    setCreating(true);
                  }}
                >
                  Create “{query.trim() || "New contact"}”
                </Button>
              </div>
            ) : (
              <ul
                aria-label="Active contacts"
                className="max-h-72 divide-y divide-line-2 overflow-y-auto rounded-xl border border-line"
              >
                {activeContacts.map((c) => {
                  const existing = boardCardsByPersonId.get(c.id);
                  const alreadyHere = existing?.column === targetColumn.id;
                  return (
                    <li key={c.id}>
                      <button
                        type="button"
                        onClick={() => placeExistingContact(c.id, c.name)}
                        className={cn(
                          "flex w-full items-center justify-between gap-2 px-3 py-2.5 text-left transition-colors hover:bg-surface-2",
                          alreadyHere && "bg-surface-2/50",
                        )}
                      >
                        <div className="flex min-w-0 flex-col gap-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="truncate text-sm font-medium text-foreground">
                              <Sensitive kind="name">{c.name}</Sensitive>
                            </span>
                            {c.listTier ? <TierBadge tier={c.listTier} /> : null}
                            {c.rating ? <RatingChip rating={c.rating} /> : null}
                          </div>
                          {c.howKnown ? (
                            <span className="truncate text-xs text-muted-foreground">
                              <Sensitive kind="note">{c.howKnown}</Sensitive>
                            </span>
                          ) : null}
                        </div>

                        <div className="flex shrink-0 items-center gap-1.5">
                          {existing ? (
                            <span
                              className={cn(
                                "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium",
                                alreadyHere
                                  ? "bg-good-soft text-good"
                                  : "bg-surface-2 text-muted-foreground",
                              )}
                            >
                              {alreadyHere ? (
                                <Check className="h-3 w-3" aria-hidden="true" />
                              ) : null}
                              {existing.columnLabel}
                            </span>
                          ) : (
                            <span className="rounded-full bg-surface-2 px-2 py-0.5 text-[11px] text-muted-foreground">
                              Not on board
                            </span>
                          )}
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

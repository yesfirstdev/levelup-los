import { useNavigate } from "@tanstack/react-router";
import {
  Archive,
  Check,
  MessageSquarePlus,
  MoreHorizontal,
  RotateCcw,
  ShoppingBag,
  UserRound,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { archiveContact, openLog, restoreContact } from "@/data";
import { RowInviteItem } from "@/modules/invites/RowInviteItem";
import { quickCheckIn, toastWithUndo } from "@/components/log/quickLog";
import { cn } from "@/lib/utils";
import type { PersonRow } from "./model";

function checkIn(row: PersonRow) {
  const customer = row.person.bizClass === "customer";
  quickCheckIn(
    row.person.id,
    customer ? `Contact with ${row.person.name} logged` : `Check-in with ${row.person.name} logged`,
  );
}

/** Row actions: quick check-in / restore, plus menu (open profile, log note/sale, archive). */
export function RowActions({ row, className }: { row: PersonRow; className?: string }) {
  const navigate = useNavigate();
  const isContactRow = row.segment === "contacts";
  const isCustomer = row.person.bizClass === "customer";
  const doneToday = row.contact.days === 0;
  const name = row.person.name;

  const handleArchive = () => {
    const res = archiveContact(row.person.id);
    if (res.ok) {
      toastWithUndo(`${name} archived`, res.undo, {
        undoneMessage: `${name} restored`,
      });
    } else {
      toast.error(res.error);
    }
  };

  const handleRestore = () => {
    const res = restoreContact(row.person.id);
    if (res.ok) {
      toastWithUndo(`${name} restored`, res.undo, {
        undoneMessage: `${name} archived again`,
      });
    } else {
      toast.error(res.error);
    }
  };

  return (
    <div className={cn("flex items-center justify-end gap-1", className)}>
      {row.archived
        ? row.canArchive && (
            <Button size="sm" variant="soft" onClick={handleRestore} aria-label={`Restore ${name}`}>
              <RotateCcw className="size-3.5" aria-hidden="true" />
              Restore
            </Button>
          )
        : !row.isSelf &&
          (doneToday ? (
            <span className="inline-flex h-8 items-center gap-1 whitespace-nowrap px-2 text-xs font-semibold text-good">
              <Check className="size-3.5" aria-hidden="true" />
              Done today
            </span>
          ) : (
            <Button
              size="sm"
              variant="soft"
              onClick={() => checkIn(row)}
              aria-label={isCustomer ? `Log contact with ${name}` : `Check in with ${name}`}
            >
              <Check />
              {isCustomer ? "Log contact" : "Check in"}
            </Button>
          ))}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size="icon" variant="ghost" className="size-8" aria-label={`More for ${name}`}>
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-52">
          <DropdownMenuItem
            onSelect={() => navigate({ to: "/people/$id", params: { id: row.person.id } })}
          >
            <UserRound /> Open profile
          </DropdownMenuItem>
          {!row.archived && !row.isSelf && (
            <DropdownMenuItem
              onSelect={() =>
                openLog({ tab: isCustomer ? "customer" : "checkin", personId: row.person.id })
              }
            >
              <MessageSquarePlus />{" "}
              {isCustomer ? "Log contact with a note" : "Check in with a note"}
            </DropdownMenuItem>
          )}
          {!row.archived && isContactRow && (
            <DropdownMenuItem onSelect={() => openLog({ tab: "sale", personId: row.person.id })}>
              <ShoppingBag /> Log a sale
            </DropdownMenuItem>
          )}
          {!row.archived && <RowInviteItem person={row.person} />}
          {isContactRow && row.canArchive && (
            <>
              <DropdownMenuSeparator />
              {row.archived ? (
                <DropdownMenuItem onSelect={handleRestore}>
                  <RotateCcw /> Restore
                </DropdownMenuItem>
              ) : (
                <DropdownMenuItem onSelect={handleArchive}>
                  <Archive /> Archive
                </DropdownMenuItem>
              )}
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

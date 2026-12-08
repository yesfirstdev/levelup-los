import { useMemo, useState } from "react";
import { Link, useRouter } from "@tanstack/react-router";
import { format } from "date-fns";
import { toast } from "sonner";
import { Pencil, Trash2, X } from "lucide-react";
import {
  bizClassLabel,
  canSeeTags,
  effectiveBizClass,
  isContact,
  missingRequiredFields,
  removePerson,
  tagsPatch,
  updatePerson,
  useCurrentUser,
  useCustomerCounts,
  useDownline,
  usePerson,
  useSponsorChain,
  useVisibleTeam,
  visibleTags,
  type ContactRating,
  type CrmPerson,
  type ListTier,
  type PipelineStage,
} from "@/data";
import {
  LIST_TIER_LABEL,
  PhoneInput,
  RatingChip,
  RatingPicker,
  SectionCard,
  Sensitive,
  StageChip,
  TierPicker,
} from "@/components/brand";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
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
import { cn } from "@/lib/utils";
import { displayPhone } from "@/lib/phone";
import { type SensitiveKind, sensitive } from "@/lib/sensitive";
import { fmtDate } from "./format";

export interface DetailsPermissions {
  /** Edit anything at all (contact fields, notes, tags). */
  canEdit: boolean;
  /** Change stage and sponsor (Team members only, never self). */
  canEditStage: boolean;
  /** Edit IBO#, LTD# and business start date (not for candidates). */
  canEditIds: boolean;
  canDelete: boolean;
}

/**
 * Read-only details by default; "Edit" switches to a form when `perms.canEdit`
 * is true. Manual Joined date is omitted everywhere.
 */
export function DetailsTab({
  person,
  perms,
  editing,
  setEditing,
}: {
  person: CrmPerson;
  perms: DetailsPermissions;
  editing: boolean;
  setEditing: (v: boolean) => void;
}) {
  const activeEditing = editing && perms.canEdit;
  return (
    <div className="grid gap-4">
      {activeEditing ? (
        <DetailsForm person={person} perms={perms} onDone={() => setEditing(false)} />
      ) : (
        <DetailsView person={person} canEdit={perms.canEdit} onEdit={() => setEditing(true)} />
      )}
    </div>
  );
}

function DetailsView({
  person,
  canEdit,
  onEdit,
}: {
  person: CrmPerson;
  canEdit: boolean;
  onEdit: () => void;
}) {
  const sponsor = usePerson(person.sponsorId ?? undefined);
  const me = useCurrentUser();
  const owner = usePerson(person.ownerId ?? person.sponsorId ?? undefined);
  const contactPerson = isContact(person);
  const missing = new Set(missingRequiredFields(person));
  const required = (k: string) =>
    missing.has(k) ? <span className="font-semibold text-warn-ink">Missing</span> : undefined;

  const rows: [string, React.ReactNode][] = contactPerson
    ? [
        ["Name", <Sensitive kind="name">{person.name}</Sensitive>],
        [
          "Owner",
          owner ? <PersonLink p={owner} /> : (required("owner") ?? "Someone outside your team"),
        ],
        ["List tier", person.listTier ? LIST_TIER_LABEL[person.listTier] : undefined],
        ["Heat", person.rating ? <RatingChip rating={person.rating} /> : undefined],
        ["How you know them", sens("note", person.howKnown)],
        ["Phone", sens("phone", displayPhone(person.phone))],
        ["Email", sens("email", person.email)],
        ["Location", sens("address", person.location)],
      ]
    : [
        ["Name", <Sensitive kind="name">{person.name}</Sensitive>],
        ["Stage", <StageChip key="s" stage={effectiveBizClass(person)} />],
        [
          "Sponsor",
          sponsor ? <PersonLink p={sponsor} /> : person.sponsorId ? "Your upline" : undefined,
        ],
        ["IBO#", sens("id-number", person.iboNumber) || required("iboNumber")],
        ["LTD#", sens("id-number", person.ltdNumber) || required("ltdNumber")],
        [
          "Business start date",
          fmtDate(person.businessStartDate, { year: true }) || required("businessStartDate"),
        ],
        ["Phone", sens("phone", displayPhone(person.phone))],
        ["Email", sens("email", person.email)],
        ["Location", sens("address", person.location)],
      ];

  return (
    <SectionCard
      title="Details"
      action={
        canEdit ? (
          <Button size="sm" variant="outline" onClick={onEdit}>
            <Pencil /> Edit
          </Button>
        ) : undefined
      }
    >
      <dl className="grid gap-x-6 sm:grid-cols-2">
        {rows.map(([label, value]) => (
          <div
            key={label}
            className="grid grid-cols-[minmax(0,9rem)_minmax(0,1fr)] items-baseline gap-3 border-t border-line py-2.5 text-[13px] sm:[&:nth-child(-n+2)]:border-t-0 [&:first-child]:border-t-0"
          >
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="min-w-0 break-words font-medium">
              {value || <span className="font-normal text-faint">Not set</span>}
            </dd>
          </div>
        ))}
      </dl>
      {canSeeTags(person, me.personId) && (
        <div className="grid gap-1.5 border-t border-line pt-3 text-[13px]">
          <span className="text-muted-foreground">Tags</span>
          {person.tags?.length ? (
            <TagList tags={person.tags} />
          ) : (
            <span className="text-faint">No tags</span>
          )}
        </div>
      )}
      <div className="grid gap-1.5 border-t border-line pt-3 text-[13px]">
        <span className="text-muted-foreground">Notes</span>
        {person.notes ? (
          <p className="whitespace-pre-wrap break-words">
            <Sensitive kind="note">{person.notes}</Sensitive>
          </p>
        ) : (
          <span className="text-faint">No notes</span>
        )}
      </div>
      {!contactPerson && (person.stageHistory?.length ?? 0) > 0 && (
        <div className="grid gap-1.5 border-t border-line pt-3 text-[13px]">
          <span className="text-muted-foreground">Stage history</span>
          <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
            {person.stageHistory!.map((h, i) => (
              <li key={i}>
                <span className="font-semibold">{bizClassLabel[h.stage]}</span>{" "}
                <span className="text-muted-foreground">
                  {format(new Date(h.at), "MMM d, yyyy")}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {person.lastUpdatedAt && (
        <p className="text-xs text-faint">
          Last updated {format(new Date(person.lastUpdatedAt), "MMM d, yyyy 'at' h:mm a")}
        </p>
      )}
    </SectionCard>
  );
}

function sens(kind: SensitiveKind, value: string | null | undefined): React.ReactNode {
  return value ? <Sensitive kind={kind}>{value}</Sensitive> : undefined;
}

function PersonLink({ p }: { p: CrmPerson }) {
  return (
    <Link
      to="/people/$id"
      params={{ id: p.id }}
      className="rounded-sm font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring"
    >
      <Sensitive kind="name">{p.name}</Sensitive>
    </Link>
  );
}

export function TagList({ tags, onRemove }: { tags: string[]; onRemove?: (t: string) => void }) {
  return (
    <ul className="flex flex-wrap gap-1.5">
      {tags.map((t) => (
        <li
          key={t}
          data-tag={t}
          className="inline-flex items-center gap-1 rounded-full bg-surface-2 px-2.5 py-0.5 text-[11.5px] font-semibold text-muted-foreground"
        >
          {t}
          {onRemove && (
            <button
              type="button"
              onClick={() => onRemove(t)}
              aria-label={`Remove tag ${t}`}
              className="-mr-1 grid size-4 place-items-center rounded-full hover:bg-line focus-visible:outline-2 focus-visible:outline-ring"
            >
              <X className="size-3" />
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

const STAGES: PipelineStage[] = ["apprentice", "ibo"];

function DetailsForm({
  person,
  perms,
  onDone,
}: {
  person: CrmPerson;
  perms: DetailsPermissions;
  onDone: () => void;
}) {
  const contactPerson = isContact(person);
  const router = useRouter();
  const me = useCurrentUser();
  const showTags = canSeeTags(person, me.personId);
  const team = useVisibleTeam();
  const downline = useDownline(person.id);
  const sponsorOptions = useMemo(() => {
    const blocked = new Set([person.id, ...downline.map((p) => p.id)]);
    return team.filter((p) => !blocked.has(p.id)).sort((a, b) => a.name.localeCompare(b.name));
  }, [team, downline, person.id]);
  const sponsorKnown = !person.sponsorId || sponsorOptions.some((p) => p.id === person.sponsorId);

  const [listTier, setListTier] = useState<ListTier | null>(person.listTier ?? null);
  const [rating, setRating] = useState<ContactRating | null>(person.rating ?? null);
  const [f, setF] = useState({
    name: person.name,
    stage: (contactPerson ? "apprentice" : effectiveBizClass(person)) as PipelineStage,
    sponsorId: person.sponsorId ?? "none",
    howKnown: person.howKnown ?? "",
    location: person.location ?? "",
    iboNumber: person.iboNumber ?? "",
    ltdNumber: person.ltdNumber ?? "",
    businessStartDate: person.businessStartDate ?? "",
    email: person.email ?? "",
    phone: person.phone ?? "",
    notes: person.notes ?? "",
  });
  const [tags, setTags] = useState<string[]>(visibleTags(person, me.personId));
  const [tagDraft, setTagDraft] = useState("");
  const set =
    (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
      setF((s) => ({ ...s, [k]: e.target.value }));

  const needsIds = !contactPerson && (f.stage === "ibo" || f.stage === "apprentice");

  const addTag = () => {
    const t = tagDraft.trim();
    if (t && !tags.includes(t)) setTags([...tags, t]);
    setTagDraft("");
  };

  const save = (e: React.FormEvent) => {
    e.preventDefault();
    if (!f.name.trim()) return;
    const opt = (s: string) => s.trim() || undefined;
    const patch: Partial<CrmPerson> = {
      name: f.name.trim(),
      location: opt(f.location),
      email: opt(f.email),
      phone: opt(f.phone),
      notes: opt(f.notes),
      ...tagsPatch(person, me.personId, tags),
    };
    if (contactPerson) {
      patch.listTier = listTier ?? undefined;
      patch.rating = rating ?? undefined;
      patch.howKnown = opt(f.howKnown);
    } else if (perms.canEditIds) {
      patch.iboNumber = opt(f.iboNumber);
      patch.ltdNumber = opt(f.ltdNumber);
      patch.businessStartDate = opt(f.businessStartDate);
    }
    if (perms.canEditStage && !contactPerson) {
      if (f.stage !== person.bizClass || f.stage !== person.pipelineStage) {
        patch.bizClass = f.stage;
        patch.pipelineStage = f.stage;
      }
      patch.sponsorId = f.sponsorId === "none" ? null : f.sponsorId;
    }
    updatePerson(person.id, patch);
    if (patch.name !== person.name) void router.invalidate();
    toast.success("Details saved");
    onDone();
  };

  return (
    <SectionCard title="Edit details">
      <form onSubmit={save} className="grid gap-4">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Field label="Name" id="d-name">
            <Input
              id="d-name"
              {...sensitive("name")}
              value={f.name}
              onChange={set("name")}
              required
            />
          </Field>
          {contactPerson ? (
            <>
              <Field label="How you know them" id="d-how-known">
                <Input
                  id="d-how-known"
                  {...sensitive("note")}
                  maxLength={120}
                  value={f.howKnown}
                  onChange={set("howKnown")}
                  placeholder="Coffee shop, Church, Neighbor…"
                />
              </Field>
              <div className="grid content-start gap-1.5">
                <span className="text-xs font-semibold text-muted-foreground">List tier</span>
                <TierPicker value={listTier} onChange={setListTier} label="List tier" allowClear />
              </div>
              <div className="grid content-start gap-1.5">
                <span className="text-xs font-semibold text-muted-foreground">Heat</span>
                <RatingPicker value={rating} onChange={setRating} label="Heat" />
              </div>
            </>
          ) : (
            <>
              <Field
                label="Stage"
                id="d-stage"
                hint={!perms.canEditStage ? "Your sponsor updates your stage" : undefined}
              >
                <Select
                  value={f.stage}
                  onValueChange={(v) => setF((s) => ({ ...s, stage: v as PipelineStage }))}
                  disabled={!perms.canEditStage}
                >
                  <SelectTrigger id="d-stage">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {STAGES.map((s) => (
                      <SelectItem key={s} value={s}>
                        {bizClassLabel[s]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Sponsor" id="d-sponsor">
                <Select
                  value={f.sponsorId}
                  onValueChange={(v) => setF((s) => ({ ...s, sponsorId: v }))}
                  disabled={!perms.canEditStage}
                >
                  <SelectTrigger id="d-sponsor">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">No sponsor</SelectItem>
                    {!sponsorKnown && person.sponsorId && (
                      <SelectItem value={person.sponsorId}>Your upline</SelectItem>
                    )}
                    {sponsorOptions.map((p) => (
                      <SelectItem key={p.id} value={p.id}>
                        <Sensitive kind="name">{p.name}</Sensitive>
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            </>
          )}
          <Field label="Phone" id="d-phone">
            <PhoneInput
              id="d-phone"
              value={f.phone}
              onValueChange={(phone) => setF((s) => ({ ...s, phone }))}
            />
          </Field>
          <Field label="Email" id="d-email">
            <Input
              id="d-email"
              {...sensitive("email")}
              type="email"
              value={f.email}
              onChange={set("email")}
            />
          </Field>
          <Field label="Location" id="d-loc">
            <Input
              id="d-loc"
              {...sensitive("address")}
              value={f.location}
              onChange={set("location")}
              placeholder="City, State"
            />
          </Field>
          {!contactPerson && (
            <>
              <Field
                label={`IBO#${needsIds ? " (required)" : ""}`}
                id="d-ibo"
                warn={
                  needsIds && !f.iboNumber.trim() ? "Required for apprentices and IBOs" : undefined
                }
              >
                <Input
                  id="d-ibo"
                  {...sensitive("id-number")}
                  value={f.iboNumber}
                  onChange={set("iboNumber")}
                  disabled={!perms.canEditIds}
                />
              </Field>
              <Field
                label={`LTD#${needsIds ? " (required)" : ""}`}
                id="d-ltd"
                warn={
                  needsIds && !f.ltdNumber.trim() ? "Required for apprentices and IBOs" : undefined
                }
              >
                <Input
                  id="d-ltd"
                  {...sensitive("id-number")}
                  value={f.ltdNumber}
                  onChange={set("ltdNumber")}
                  disabled={!perms.canEditIds}
                />
              </Field>
              <Field
                label={`Business start date${f.stage === "apprentice" ? " (required)" : ""}`}
                id="d-start"
                warn={
                  f.stage === "apprentice" && !f.businessStartDate
                    ? "Apprentices become IBOs one year after this date"
                    : undefined
                }
              >
                <Input
                  id="d-start"
                  type="date"
                  value={f.businessStartDate}
                  onChange={set("businessStartDate")}
                  disabled={!perms.canEditIds}
                />
              </Field>
            </>
          )}
        </div>

        {showTags && (
          <Field label="Tags" id="d-tag">
            <div className="grid gap-2">
              {tags.length > 0 && (
                <TagList tags={tags} onRemove={(t) => setTags(tags.filter((x) => x !== t))} />
              )}
              <div className="flex gap-2">
                <Input
                  id="d-tag"
                  value={tagDraft}
                  onChange={(e) => setTagDraft(e.target.value)}
                  placeholder="Add a tag, e.g. Bilingual"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addTag();
                    }
                  }}
                />
                <Button
                  type="button"
                  variant="outline"
                  onClick={addTag}
                  disabled={!tagDraft.trim()}
                >
                  Add
                </Button>
              </div>
            </div>
          </Field>
        )}

        <Field label="Notes" id="d-notes">
          <Textarea
            id="d-notes"
            {...sensitive("note")}
            rows={4}
            value={f.notes}
            onChange={set("notes")}
          />
        </Field>

        <div className="flex flex-wrap justify-end gap-2 border-t border-line pt-4">
          <Button type="button" variant="outline" onClick={onDone}>
            Cancel
          </Button>
          <Button type="submit" disabled={!f.name.trim()}>
            Save
          </Button>
        </div>
      </form>
    </SectionCard>
  );
}

function Field({
  label,
  id,
  hint,
  warn,
  children,
}: {
  label: string;
  id: string;
  hint?: string;
  warn?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="grid content-start gap-1.5">
      <Label htmlFor={id} className="text-xs font-semibold text-muted-foreground">
        {label}
      </Label>
      {children}
      {(warn || hint) && (
        <p className={cn("text-[11.5px]", warn ? "text-warn-ink" : "text-faint")}>{warn ?? hint}</p>
      )}
    </div>
  );
}

export function DeletePersonDialog({
  person,
  open,
  onOpenChange,
  onDeleted,
}: {
  person: CrmPerson;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted: () => void;
}) {
  const me = useCurrentUser();
  const downline = useDownline(person.id, { directOnly: true });
  const customers = useCustomerCounts()[person.id] ?? 0;
  const chain = useSponsorChain(person.id, 1);
  const contactPerson = isContact(person);
  const sponsor = chain[0]?.id === person.sponsorId ? chain[0] : undefined;
  const heir = !person.sponsorId
    ? null
    : sponsor?.id === me.personId
      ? "you"
      : (sponsor?.name ?? "their sponsor");
  const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  const moves = [
    downline.length > 0 && plural(downline.length, "person they sponsor", "people they sponsor"),
    customers > 0 && plural(customers, "contact", "contacts"),
  ].filter(Boolean);
  const consequences = contactPerson
    ? "Their check-ins and purchases stop showing anywhere."
    : [
        moves.length > 0 &&
          (heir
            ? `${moves.join(" and ")} will move to ${heir}.`
            : `${moves.join(" and ")} will be left without a sponsor.`),
        "They come off every event roster, travel plan and shared cost.",
      ]
        .filter(Boolean)
        .join(" ");
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent className="w-[calc(100%-2rem)] rounded-card">
        <AlertDialogHeader>
          <AlertDialogTitle>
            Delete <Sensitive kind="name">{person.name}</Sensitive>?
          </AlertDialogTitle>
          <AlertDialogDescription>
            Removes their profile from your {contactPerson ? "contacts" : "team list"} for good.{" "}
            {consequences} This can't be undone.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Keep</AlertDialogCancel>
          <AlertDialogAction
            className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            onClick={() => {
              removePerson(person.id);
              toast.success(`Deleted ${person.name}`);
              onDeleted();
            }}
          >
            <Trash2 /> Delete
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

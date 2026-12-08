import { useMemo, useState } from "react";
import { useForm, useWatch } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { useNavigate } from "@tanstack/react-router";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Form,
  FormControl,
  FormDescription,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import {
  addPerson,
  effectiveBizClass,
  localDate,
  useCurrentUser,
  useUnlocks,
  useVisibleTeamMembers,
  type ContactRating,
  type CrmPerson,
  type ListTier,
} from "@/data";
import { cn } from "@/lib/utils";
import { PhoneInput, RatingPicker, STAGE_LABEL, Sensitive, TierPicker } from "@/components/brand";
import { sensitive, type SensitiveKind } from "@/lib/sensitive";
import { anniversaryOf, fullDate } from "./model";

const schema = z
  .object({
    path: z.enum(["contact", "team"]),
    stage: z.enum(["apprentice", "ibo"]),
    name: z.string().trim().min(1, "Enter a name"),
    email: z.union([z.literal(""), z.string().trim().email("Enter a valid email")]),
    phone: z.string().trim(),
    location: z.string().trim(),
    howKnown: z.string().trim().max(120, "Keep under 120 characters"),
    sponsorId: z.string(),
    iboNumber: z.string().trim(),
    ltdNumber: z.string().trim(),
    businessStartDate: z.string(),
    ownerId: z.string(),
    notes: z.string(),
  })
  .superRefine((v, ctx) => {
    const need = (path: keyof typeof v, message: string) =>
      ctx.addIssue({ code: z.ZodIssueCode.custom, path: [path], message });
    if (v.path === "contact") {
      if (!v.ownerId) need("ownerId", "Choose who owns this contact");
      return;
    }
    if (!v.sponsorId) need("sponsorId", "Choose a sponsor");
    if (!v.iboNumber) need("iboNumber", "Required for apprentices and IBOs");
    if (!v.ltdNumber) need("ltdNumber", "Required for apprentices and IBOs");
    if (v.stage === "apprentice" && !v.businessStartDate)
      need("businessStartDate", "Required for apprentices");
    if (v.businessStartDate && v.businessStartDate > localDate())
      need("businessStartDate", "Can't be in the future");
  });

type Values = z.infer<typeof schema>;

function blank(path: "contact" | "team", me: string): Values {
  return {
    path,
    stage: "apprentice",
    name: "",
    email: "",
    phone: "",
    location: "",
    howKnown: "",
    sponsorId: me,
    iboNumber: "",
    ltdNumber: "",
    businessStartDate: "",
    ownerId: me,
    notes: "",
  };
}

const opt = (s: string) => (s ? s : undefined);

/**
 * Quick-add a unified contact (list tier, heat, how known, no Joined date)
 * or a registered team member (apprentice / IBO).
 */
export function AddPersonDialog({
  open,
  onOpenChange,
  defaultPath,
  formKey,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  defaultPath: "contact" | "team";
  formKey: number;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] w-[calc(100%-2rem)] gap-5 overflow-y-auto rounded-card sm:max-w-xl">
        <DialogHeader className="text-left">
          <DialogTitle className="text-lg font-extrabold">
            {defaultPath === "contact" ? "Add contact" : "Add team member"}
          </DialogTitle>
          <DialogDescription>
            {defaultPath === "contact"
              ? "Add someone you know or met. You can track their purchases and recruiting progress on one profile."
              : "Add a registered apprentice or IBO to your team."}
          </DialogDescription>
        </DialogHeader>
        <AddPersonForm key={formKey} defaultPath={defaultPath} onDone={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function AddPersonForm({
  defaultPath,
  onDone,
}: {
  defaultPath: "contact" | "team";
  onDone: () => void;
}) {
  const user = useCurrentUser();
  const canSeeTeam = useUnlocks().can.team;
  const teamMembers = useVisibleTeamMembers();
  const navigate = useNavigate();
  const initialPath: "contact" | "team" = canSeeTeam ? defaultPath : "contact";
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: blank(initialPath, user.personId),
  });
  const [listTier, setListTier] = useState<ListTier | null>(null);
  const [rating, setRating] = useState<ContactRating | null>(null);
  const path = useWatch({ control: form.control, name: "path" });
  const stage = useWatch({ control: form.control, name: "stage" });
  const startDate = useWatch({ control: form.control, name: "businessStartDate" });

  const owners = useMemo(() => {
    const map = new Map<string, CrmPerson>();
    for (const m of teamMembers) map.set(m.id, m);
    if (!map.has(user.personId)) {
      map.set(user.personId, {
        id: user.personId,
        name: user.name,
        bizClass: user.role === "ibo" || user.role === "leader" ? "ibo" : "apprentice",
      } as CrmPerson);
    }
    return [...map.values()].sort((a, b) => a.name.localeCompare(b.name));
  }, [teamMembers, user.name, user.personId, user.role]);

  const nameOf = (id: string) =>
    id === user.personId ? `${user.name} (you)` : (owners.find((p) => p.id === id)?.name ?? "");

  const onSubmit = (v: Values) => {
    const base = {
      name: v.name,
      email: opt(v.email),
      phone: opt(v.phone),
      location: opt(v.location),
      notes: opt(v.notes),
    };
    const person: Omit<CrmPerson, "id"> =
      v.path === "contact"
        ? {
            ...base,
            bizClass: "contact",
            ownerId: v.ownerId || user.personId,
            sponsorId: v.ownerId || user.personId,
            addedBy: user.personId,
            listTier: listTier ?? undefined,
            rating: rating ?? undefined,
            howKnown: opt(v.howKnown),
          }
        : {
            ...base,
            bizClass: v.stage,
            pipelineStage: v.stage,
            sponsorId: v.sponsorId,
            iboNumber: v.iboNumber,
            ltdNumber: v.ltdNumber,
            businessStartDate: opt(v.businessStartDate),
          };
    const created = addPerson(person);
    toast.success(`Added ${created.name}`, {
      action: {
        label: "Open",
        onClick: () => navigate({ to: "/people/$id", params: { id: created.id } }),
      },
    });
    onDone();
  };

  const anniversary =
    stage === "apprentice" && startDate
      ? anniversaryOf({ businessStartDate: startDate } as CrmPerson)
      : undefined;

  return (
    <Form {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} className="grid gap-4" noValidate>
        {canSeeTeam && (
          <FormField
            control={form.control}
            name="path"
            render={({ field }) => (
              <FormItem>
                <FormLabel>Type</FormLabel>
                <div
                  role="radiogroup"
                  aria-label="Person type"
                  className="grid grid-cols-2 gap-0.5 rounded-[10px] bg-surface-2 p-[3px]"
                >
                  {(
                    [
                      ["contact", "Contact"],
                      ["team", "Team member"],
                    ] as const
                  ).map(([value, label]) => (
                    <button
                      key={value}
                      type="button"
                      role="radio"
                      aria-checked={field.value === value}
                      onClick={() => field.onChange(value)}
                      className={cn(
                        "rounded-lg py-1.5 text-[12.5px] font-semibold text-muted-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                        field.value === value && "bg-surface text-foreground shadow-xs",
                      )}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </FormItem>
            )}
          />
        )}

        <div className="grid gap-4 sm:grid-cols-2">
          <TextField
            form={form}
            name="name"
            label="Name"
            required
            autoFocus
            className="sm:col-span-2"
          />
          <TextField form={form} name="email" label="Email" type="email" />
          <FormField
            control={form.control}
            name="phone"
            render={({ field }) => (
              <FormItem>
                <FormLabel>Phone</FormLabel>
                <FormControl>
                  <PhoneInput
                    name={field.name}
                    value={field.value}
                    onValueChange={field.onChange}
                    onBlur={field.onBlur}
                  />
                </FormControl>
                <FormMessage />
              </FormItem>
            )}
          />
          <TextField
            form={form}
            name="location"
            label="Location"
            placeholder="City, State"
            className="sm:col-span-2"
          />
        </div>

        {path === "contact" ? (
          <div className="grid gap-4 rounded-card border border-line bg-surface-2/50 p-4">
            <TextField
              form={form}
              name="howKnown"
              label="How you know them"
              placeholder="e.g. Coffee shop, Church, Neighbor"
            />
            <div className="grid gap-2">
              <span className="text-sm font-medium">List tier</span>
              <TierPicker value={listTier} onChange={setListTier} label="List tier" allowClear />
            </div>
            <div className="grid gap-2">
              <span className="text-sm font-medium">Heat</span>
              <RatingPicker value={rating} onChange={setRating} label="Heat" />
            </div>
            {owners.length > 1 && (
              <PersonSelect
                form={form}
                name="ownerId"
                label="Owner"
                people={owners}
                nameOf={nameOf}
                placeholder="Choose who owns this contact"
              />
            )}
          </div>
        ) : (
          <div className="grid gap-4 rounded-card border border-line bg-surface-2/50 p-4 sm:grid-cols-2">
            <FormField
              control={form.control}
              name="stage"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>Stage</FormLabel>
                  <Select value={field.value} onValueChange={field.onChange}>
                    <FormControl>
                      <SelectTrigger>
                        <SelectValue />
                      </SelectTrigger>
                    </FormControl>
                    <SelectContent>
                      {(["apprentice", "ibo"] as const).map((s) => (
                        <SelectItem key={s} value={s}>
                          {STAGE_LABEL[s]}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </FormItem>
              )}
            />
            <PersonSelect
              form={form}
              name="sponsorId"
              label="Sponsor"
              people={owners}
              nameOf={nameOf}
              placeholder="Choose a sponsor"
            />
            <TextField form={form} name="iboNumber" label="IBO#" required />
            <TextField form={form} name="ltdNumber" label="LTD#" required />
            <TextField
              form={form}
              name="businessStartDate"
              label="Business start date"
              type="date"
              required={stage === "apprentice"}
              max={localDate()}
              description={
                anniversary
                  ? anniversary <= localDate()
                    ? "Their first year is complete, so they'll show as an IBO."
                    : `Becomes an IBO automatically on ${fullDate(anniversary)}.`
                  : stage === "apprentice"
                    ? "Apprentices become IBOs one year after this date."
                    : undefined
              }
              className="sm:col-span-2"
            />
          </div>
        )}

        <FormField
          control={form.control}
          name="notes"
          render={({ field }) => (
            <FormItem>
              <FormLabel>Notes</FormLabel>
              <FormControl>
                <Textarea rows={3} {...field} {...sensitive("note")} />
              </FormControl>
            </FormItem>
          )}
        />

        <DialogFooter className="gap-2 sm:gap-0">
          <Button type="button" variant="ghost" onClick={onDone}>
            Cancel
          </Button>
          <Button type="submit">{path === "contact" ? "Add contact" : "Add team member"}</Button>
        </DialogFooter>
      </form>
    </Form>
  );
}

type FormApi = ReturnType<typeof useForm<Values>>;

function TextField({
  form,
  name,
  label,
  required,
  description,
  className,
  ...input
}: {
  form: FormApi;
  name: keyof Values;
  label: string;
  required?: boolean;
  description?: string;
  className?: string;
} & Omit<React.ComponentProps<typeof Input>, "form" | "name" | "required">) {
  return (
    <FormField
      control={form.control}
      name={name}
      render={({ field }) => (
        <FormItem className={className}>
          <FormLabel>
            {label}
            {required && (
              <span className="text-muted-foreground" aria-hidden="true">
                {" "}
                *
              </span>
            )}
          </FormLabel>
          <FormControl>
            <Input
              {...input}
              {...field}
              {...(FIELD_KIND[name] ? sensitive(FIELD_KIND[name]) : {})}
              aria-required={required || undefined}
            />
          </FormControl>
          {description && <FormDescription>{description}</FormDescription>}
          <FormMessage />
        </FormItem>
      )}
    />
  );
}

const FIELD_KIND: Partial<Record<keyof Values, SensitiveKind>> = {
  name: "name",
  email: "email",
  location: "address",
  howKnown: "note",
  iboNumber: "id-number",
  ltdNumber: "id-number",
};

function PersonSelect({
  form,
  name,
  label,
  people,
  nameOf,
  placeholder,
  description,
}: {
  form: FormApi;
  name: "sponsorId" | "ownerId";
  label: string;
  people: CrmPerson[];
  nameOf: (id: string) => string;
  placeholder: string;
  description?: string;
}) {
  return (
    <FormField
      control={form.control}
      name={name}
      render={({ field }) => (
        <FormItem>
          <FormLabel>
            {label}
            <span className="text-muted-foreground" aria-hidden="true">
              {" "}
              *
            </span>
          </FormLabel>
          <Select value={field.value} onValueChange={field.onChange}>
            <FormControl>
              <SelectTrigger aria-required="true">
                <SelectValue placeholder={placeholder} />
              </SelectTrigger>
            </FormControl>
            <SelectContent className="max-h-72">
              {people.map((p) => (
                <SelectItem key={p.id} value={p.id}>
                  <Sensitive kind="name">{nameOf(p.id)}</Sensitive>
                  <span className="ml-2 text-xs text-muted-foreground">
                    {STAGE_LABEL[effectiveBizClass(p)]}
                  </span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {description && <FormDescription>{description}</FormDescription>}
          <FormMessage />
        </FormItem>
      )}
    />
  );
}

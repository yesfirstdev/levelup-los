import type { KeyboardEvent } from "react";
import { Shield } from "lucide-react";
import { SectionCard } from "@/components/brand";
import {
  setMyUplinePrivacy,
  useCurrentUser,
  useMyUplinePrivacy,
  type ContactsAccess,
  type RecruitingAccess,
  type SalesAccess,
} from "@/data";
import { cn } from "@/lib/utils";

interface Option<T extends string> {
  value: T;
  label: string;
}

const CONTACTS_OPTIONS: Option<ContactsAccess>[] = [
  { value: "edit", label: "View & edit" },
  { value: "view", label: "View only" },
  { value: "private", label: "Private" },
];

const SALES_OPTIONS: Option<SalesAccess>[] = [
  { value: "detailed", label: "Detailed orders & amounts" },
  { value: "totals_only", label: "Monthly totals only" },
];

const RECRUITING_OPTIONS: Option<RecruitingAccess>[] = [
  { value: "edit", label: "View & edit" },
  { value: "view", label: "View only" },
  { value: "private", label: "Private" },
];

/** Downline-owned controls deciding what their upline can view or edit. */
export function UplinePrivacyCard() {
  const user = useCurrentUser();
  const privacy = useMyUplinePrivacy();

  if (user.role === "candidate") return null;

  return (
    <SectionCard title="What your upline can see">
      <p className="flex items-start gap-2 rounded-[10px] bg-surface-2 px-3 py-2.5 text-[12.5px] text-muted-foreground">
        <Shield className="mt-0.5 size-3.5 shrink-0 text-primary-ink" aria-hidden="true" />
        Choose how much of your business your upline can see or help edit. You stay in control and
        can change this anytime.
      </p>
      <div className="grid">
        <PrivacyRow
          label="Contacts"
          description="People on your list, their details, and customer progress"
          value={privacy.contactsAccess}
          options={CONTACTS_OPTIONS}
          onChange={(contactsAccess) => setMyUplinePrivacy({ contactsAccess })}
        />
        <PrivacyRow
          label="Sales"
          description="Product orders, amounts, and monthly totals"
          value={privacy.salesAccess}
          options={SALES_OPTIONS}
          onChange={(salesAccess) => setMyUplinePrivacy({ salesAccess })}
        />
        <PrivacyRow
          label="Recruiting"
          description="Your recruiting board cards and progress"
          value={privacy.recruitingAccess}
          options={RECRUITING_OPTIONS}
          onChange={(recruitingAccess) => setMyUplinePrivacy({ recruitingAccess })}
        />
      </div>
    </SectionCard>
  );
}

function PrivacyRow<T extends string>({
  label,
  description,
  value,
  options,
  onChange,
}: {
  label: string;
  description: string;
  value: T;
  options: Option<T>[];
  onChange: (next: T) => void;
}) {
  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    let nextIdx: number | null = null;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") {
      nextIdx = (idx + 1) % options.length;
    } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
      nextIdx = (idx - 1 + options.length) % options.length;
    }
    if (nextIdx === null) return;
    e.preventDefault();
    const target = options[nextIdx];
    if (target) onChange(target.value);
    const buttons =
      e.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    buttons?.[nextIdx]?.focus();
  };

  return (
    <div className="grid gap-2 border-t border-line py-3 first:border-t-0 first:pt-0.5">
      <div className="min-w-0">
        <span className="block text-[13px] font-semibold">{label}</span>
        <p className="text-xs text-muted-foreground">{description}</p>
      </div>
      <div role="radiogroup" aria-label={label} className="flex flex-wrap gap-1.5">
        {options.map((o, idx) => {
          const active = value === o.value;
          return (
            <button
              key={o.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onChange(o.value)}
              onKeyDown={(e) => onKeyDown(e, idx)}
              className={cn(
                "rounded-lg border px-3 py-1.5 text-[12.5px] font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                active
                  ? "border-primary bg-primary-soft text-primary-ink"
                  : "border-line text-muted-foreground hover:bg-surface-2 hover:text-foreground",
              )}
            >
              {o.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

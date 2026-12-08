/**
 * Upline privacy controls — what a member's uplines (and their deputies) may
 * see or edit across Contacts, Sales, and Recruiting.
 *
 * Open by default when no row exists in `public.upline_privacy`.
 */

export type ContactsAccess = "edit" | "view" | "private";
export type SalesAccess = "detailed" | "totals_only";
export type RecruitingAccess = "edit" | "view" | "private";

export interface UplinePrivacy {
  personId: string;
  contactsAccess: ContactsAccess;
  salesAccess: SalesAccess;
  recruitingAccess: RecruitingAccess;
  updatedAt: string;
}

export type UplinePrivacyPatch = Partial<
  Pick<UplinePrivacy, "contactsAccess" | "salesAccess" | "recruitingAccess">
>;

export interface UplinePrivacyData {
  rows: UplinePrivacy[];
}

export const DEFAULT_UPLINE_PRIVACY = {
  contactsAccess: "edit" as ContactsAccess,
  salesAccess: "detailed" as SalesAccess,
  recruitingAccess: "edit" as RecruitingAccess,
} as const;

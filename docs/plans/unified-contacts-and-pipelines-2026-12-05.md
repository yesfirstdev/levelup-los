# Unified Contacts, Two-Tier People, Pipelines & Connected Agent Permissions (2026-12-05)

**Status:** IN PROGRESS (local branch `unified-contacts` off `audit-hardening`).

## Goal

Replace the fragmented `list_entries` + `people (customer)` + `people (prospect)` split with a clean two-tier CRM model, reversible contact archiving, an ultra-clean merged pipeline surface, opt-out upline privacy enforced in Postgres RLS, a Team Map radial menu, an admin-only feedback inbox with regular-Inbox reply threads, and full-parity connected agent permissions with safety guardrails.

## Two-Tier People, Unified Contacts & Reversible Contact Archive

1. **Tier 1 — Team (IBOs):** People in the business (`apprentice` and `ibo`). Org tree, Growth Path, unlocks, Team map, Chats, and Events stay intact. If someone leaves the team (for example, undoing a move to `Registered`), their `public.people` row returns to Contacts (`owner_id = sponsor_id`). Registered team members can never be archived.
2. **Tier 2 — Contacts:** Everyone not yet in the business is a single `public.people` row (`biz_class` in `'contact'`, `'prospect'`, `'customer'`, with symmetric `owner_id = sponsor_id` and `public.list_entries` + `people.referred_by_entry` retired and dropped).
   - **Connection closeness (`list_tier`):** `A` (know well) · `B` (know of) · `C` (yet to know / marketplace).
   - **Heat (`rating`):** `hot` · `warm` · `cold` (independent of A/B/C), displayed with subtle token-based card glow and Hot → Warm → Cold column sorting.
   - **Independent tracks:** One contact can participate in Customer pipeline, Recruiting pipeline, both, or neither — zero duplicate rows. Graduating to `Registered` promotes that same `people` row into Tier 1 (`apprentice`, `owner_id = null`, clearing any archive markers).
   - **Reversible Contact Archive (`archived_at`, `archived_by`):** Removing a contact archives them (`archived_at timestamptz`, `archived_by text`) instead of hard-deleting them. Check constraints strictly forbid archiving `apprentice`/`ibo` team members (`people_archived_contact_only`) and require `archived_by` to clear whenever `archived_at` is null (`people_archived_pair`). Archived contacts are excluded from active Contacts lists, active Pipelines, reminders, and default active agent lists, while staying viewable and restorable via an **Archived** filter/view in `/people` and via connected agent archive/restore tools. Historical `public.sales` rows remain intact so Growth Path PV and `downline_monthly_sales_totals()` stay exact.
3. **Unified People List (`/people`) & Profile (`/people/$id`):**
   - Two-tier People list (`Contacts` | `Team (IBOs)`), unlocked for new apprentices as Contacts-only until `first_sponsor`.
   - Contacts columns & URL-synced filters use **Customer status** and **Recruiting status** (never "product status"), alongside **A/B/C list**, **Heat**, **LTV (Lifetime Value / Lifetime Revenue)**, **Monthly Avg Spend**, and an **Archived** filter/view with Archive & Restore actions.
   - Former Customers tab is merged into `/people` and `/people/$id`: one unified person profile shows A/B/C list, heat, Customer status, purchase log, LTV, Monthly Avg Spend, Recruiting status, dual-board tasks & notes, referrals, check-ins, events, Archive/Restore controls, and details (with no manual `Joined` date field).

## Unified Pipelines, Goals & Revisit Flow

- **One ultra-clean `/pipeline` surface** (with `/customers` kept as a compatibility redirect):
  - Top switchers: **Customer Pipeline | Recruiting Pipeline**, **Whole Team | Just You** (plus viewing a specific downline's pipeline via `person:<id>` from Team Map), and **Board | List** view toggle.
  - **Removed clutter:** no Teams dropdown, no Add prospect button, no separate Conversions tab, and no redundant top metric strip. Primary elements are the adaptive **Goal header** and the **Pipeline**. Archived contacts are excluded from active boards and `+` pickers.
- **Adaptive Team & Personal Goals (`public.pipeline_team_settings`):**
  - Four nullable monthly goal columns (`integer`, check `1..9999`): `mg1_goal` (Recruiting Team), `personal_mg1_goal` (Recruiting Personal), `customer_meeting_goal` (Customer Team), and `personal_customer_meeting_goal` (Customer Personal).
  - Whole Team view displays the Team goal; Just You view displays the Personal goal. Inspecting a downline via Team Map lets uplines view that person's Team and Personal goals.
- **Inline Milestone Conversions & Hotspots:**
  - Step-to-step conversion percentages sit inline directly between milestones on **both** Customer Pipeline (`customer_person_counts()`) and Recruiting Pipeline (`pipeline_person_counts()`), with an interactive hotspots / per-person breakdown popover or drawer.
- **Left-to-right board columns on BOTH boards:**
  - Left: `Not contacted yet` → `Ready to revisit` (always visible on the left; active cards parked in `not_now`, `referral_source`, or `not_interested` automatically surface here once `revisit_at <= today`).
  - Middle: active milestone & custom step columns (including post-Registered steps on Recruiting).
  - Right outcome columns: `Not now`, `Referral source`, `Not interested`, `Do not contact`.
  - Per-column `+` picker shows active contacts with A/B/C badge, heat indicator, and current column pill, plus inline "New contact…".
- **"Take off the board" & Revisit Timer (`move_pipeline_card` & `move_customer_card`):**
  - Prompts for which outcome column (`Not now`, `Referral source`, `Not interested`, `Do not contact`) and when to revisit next (presets `1m`, `3m`, `6m`, `1y`, custom date, or "Never contact again" = `revisit_at = null`) plus an optional `revisit_note` (max 500 chars).
  - `revisit_at` and `revisit_note` are preserved (and updatable in place when either field changes) on `not_now`, `referral_source`, and `not_interested`; they are **always cleared** on `do_not_contact` ("lose this number", excluded from all reminders) and on all active columns. Undoing a move restores prior `revisit_at` and `revisit_note` from `booking_before`.

## Team Map Radial Menu (`/mindmap`)

- Clicking or tapping a person node on `/mindmap` opens a smooth, token-styled animated 3-option radial/pie menu (respecting glass mode and `prefers-reduced-motion`):
  1. **Profile** → `/people/$id`
  2. **Customer pipeline** → `/pipeline?board=customer&person=$id`
  3. **Recruiting pipeline** → `/pipeline?board=recruiting&person=$id`
- Replaces the removed Teams dropdown on Pipelines for inspecting downline pipelines and goals.

## Privacy ("What your upline can see", enforced in Postgres RLS)

Table `public.upline_privacy` (defaults open for coaching when no row exists; opt-out per person in Settings via `UplinePrivacyCard` using plain non-techy labels):
- `contacts_access`: `edit` (View & edit, default) · `view` (View only) · `private` (Private)
- `sales_access`: `detailed` (Detailed orders & amounts, default) · `totals_only` (Monthly totals only via `SECURITY DEFINER` RPC `public.downline_monthly_sales_totals()`; individual `sales` rows hidden from uplines while Growth Path group PV stays exact, including historical sales of archived contacts)
- `recruiting_access`: `edit` (View & edit, default) · `view` (View only) · `private` (Private)

## Admin-Only Feedback Inbox & Regular Inbox Reply Thread

- DB RLS restricts reading other people's feedback strictly to `is_app_admin()`.
- UI hides `FeedbackInboxCard`, `My feedback` links, and `/settings/feedback` triage from non-admins.
- When a regular member receives a `feedback_reply` or `feedback_outcome` notification in `/inbox` (or clicks it on Home `InboxCard` → `/inbox?feedback=<id>`), the conversation thread opens directly inside `/inbox` (inline/drawer) so they can read the outcome/reply and respond without leaving.
- `FeedbackDialog` displays reassurance copy after sending (`"Sent to the app team — if we reply, it'll appear in your Inbox."`) and an optional subtle last-sent footer.

## Connected Agent Delete Permissions, Live Access & Time-Boxed Downline Grant (Milestone 5)

Implemented in a dedicated follow-on migration (`supabase/migrations/20261121000200_agent_delete_permissions.sql`), Edge Function (`supabase/functions/agent/`), Settings/OAuth UI, and synchronized with `docs/plans/agent-connector-2026-11-14.md` (Milestone 1 leaves `public.agent_connections` untouched):

- **3-level live-editable access:** `Read only` (`read` / `crm:read`) · `Read & change` (`write` / `crm:write`) · `Read, change & delete` (`delete` / `crm:delete`), selectable at pairing / OAuth consent AND changeable anytime afterward on existing connections in Settings without re-pairing (`set_agent_connection_access`). Existing `read` and `write` connections are never silently escalated.
- **Full-parity management & delete:** Connected agents gain full parity with what the connected person can manage in the app — reversible contact archive/restore (`archive_contact`/`delete_contact`, `restore_contact`, `list_archived_contacts`), card tasks, card notes (author-only), manual check-ins, own learning entries, sales, events, and pipeline/customer moves & undo — strictly bounded by the same RLS/ownership rules and a non-negotiable safety floor: never delete or archive registered team members (`apprentice`/`ibo`), self, or accounts with logins in `public.members`; never expose IBO#/LTD# in responses or audit rows; write full sanitized `agent_audit` records; and mark destructive MCP tools with `destructiveHint: true`.
- **Time-boxed downline write/delete grant (4 hours max):** Per-connection `downline_write_until timestamptz` (off / `null` by default, capped at **4 hours max** enforced in Postgres and evaluated against `now()` in SQL). When null or expired, mutating/archiving/deleting downline records is refused so an agent cannot accidentally clean up a downline's data; when active (`<= 4h`), downline edits/deletes are allowed only where the downline's `upline_privacy` grants `edit` access (never overriding `upline_privacy`).

## Navigation, UI Cleanups & Milestone 1 Database Foundation

- **Navigation:** Rename `Personal growth` → `Personal`, move `People` (`Contacts` | `Team (IBOs)`) under `Personal`, merge Pipelines cleanly, and retire separate `Your list` and `Customers` nav items.
- **Completed form/dialog cleanups:** Shortened `CustomizeStepsDialog.tsx` helper copy; removed the manual `Joined` date field from `DetailsTab.tsx` and `AddPersonDialog.tsx`.
- **Milestone 1 database & pgTAP parity (`supabase/migrations/20261121000100_unified_contacts.sql`):**
  - Add `personal_mg1_goal` and `personal_customer_meeting_goal` (`1..9999`) to `public.pipeline_team_settings`.
  - Add reversible Contact Archive columns (`archived_at`, `archived_by`), check constraints (`people_archived_contact_only`, `people_archived_pair`), FK + partial archive indexes (`people_archived_by_idx`, `people_archived_idx`), `people_guard()` archive/restore/promotion guards, and `p.archived_at is null` default filters on active agent list tools (`agent_list_prospects`, `agent_list_customers`, `agent_list_cards`, `agent_list_card_tasks`, `agent_whoami` `open_tasks`).
  - Add recursive `contacts` walk to `public.visible_person_ids()` (keeps legacy/candidate-sponsored contacts visible to uplines while candidates see only themselves).
  - Restore `public.card_upline_ids()` parity with `public.is_upline_of()` (`visible_person_ids()` + `biz_class <> 'customer'`).
  - Preserve `revisit_at`/`revisit_note` on `not_now`, `referral_source`, and `not_interested` (always cleared on `do_not_contact` and active columns; same-column updates allowed when `revisit_at` or `revisit_note` changes; restored on move undo via `booking_before`).
  - Revoke `public.convert_card_followups()` from `public, anon, authenticated`.
  - Close upline-privacy gaps across dual-board agent tools (`agent_private.card_lookup`, `agent_private.card_docs`, `agent_update_customer`, `agent_list_customers`, `agent_list_prospects`, `agent_update_prospect`, `agent_move_pipeline_card`, `agent_list_pipeline_columns`), `sales` SELECT RLS, `agent_complete_card_task`, `public.contacts` check-in write RLS, `is_customer_upline()` / `missed_event_notes`, and `can_edit_contact()` on prospect insert.
  - Update `052`, `059`, `068` pgTAP suites (`051` and `053` pass untouched), add comprehensive `supabase/tests/073_unified_contacts.test.sql` (58/58 pgTAP passing), and regenerate `src/data/remote/database.types.ts` via `npm run db:types`.

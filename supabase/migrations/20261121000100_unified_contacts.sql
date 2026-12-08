-- Unified Contacts, Two-Tier People, Revisit Timers, Customer Conversions & Upline Privacy
--
--   1. Unify Contacts on public.people (retiring public.list_entries):
--      - Tier 1 (Team / IBOs): biz_class in ('apprentice', 'ibo')
--      - Tier 2 (Contacts):    biz_class in ('contact', 'prospect', 'customer')
--      - New columns on people: list_tier ('A'|'B'|'C'), rating ('hot'|'warm'|'cold'),
--        how_known, added_by.
--      - Migrate all existing list_entries rows into public.people (merging duplicates
--        linked via customer_id/prospect_id) and repoint customer_cards, customer_moves,
--        card_tasks, card_notes, and referrals directly to public.people(id).
--   2. Add 'not_now' outcome + revisit_at / revisit_note on both pipeline_cards and
--      customer_cards so parked contacts automatically surface in "Ready to revisit"
--      when revisit_at <= today; add personal customer_meeting_goal on pipeline_team_settings.
--   3. Add public.upline_privacy (contacts_access, sales_access, recruiting_access)
--      enforced in Postgres RLS, plus downline_monthly_sales_totals() RPC so
--      'totals_only' hides individual sales rows while keeping Growth Path PV accurate.
--   4. Add public.customer_person_counts() RPC for Customer pipeline Conversions.

-- ---------------------------------------------------------------------------
-- 1. Extend public.people for unified Contacts
-- ---------------------------------------------------------------------------

alter table public.people
  add column if not exists list_tier text
    constraint people_list_tier_check check (list_tier in ('A', 'B', 'C')),
  add column if not exists rating text
    constraint people_rating_check check (rating in ('hot', 'warm', 'cold')),
  add column if not exists how_known text,
  add column if not exists added_by text references public.people (id) on delete set null,
  add column if not exists archived_at timestamptz,
  add column if not exists archived_by text references public.people (id) on delete set null;

create index if not exists people_added_by_idx on public.people (added_by);
create index if not exists people_archived_by_idx on public.people (archived_by);
create index if not exists people_archived_idx on public.people (workspace_id, archived_at)
  where archived_at is not null;
create index if not exists people_list_tier_idx on public.people (workspace_id, list_tier)
  where list_tier is not null;

alter table public.people drop constraint if exists people_biz_class_check;
alter table public.people add constraint people_biz_class_check
  check (biz_class in ('contact', 'prospect', 'customer', 'apprentice', 'ibo'));

-- Relax the old mutual-exclusion constraints between owner_id and sponsor_id so
-- a single Contact row can be on the customer track, the recruiting track, or both.
alter table public.people drop constraint if exists people_check1;
alter table public.people drop constraint if exists people_check2;
alter table public.people add constraint people_team_no_owner
  check (biz_class in ('contact', 'prospect', 'customer') or owner_id is null);
alter table public.people add constraint people_archived_contact_only
  check (archived_at is null or biz_class in ('contact', 'prospect', 'customer'));
alter table public.people add constraint people_archived_pair
  check (archived_at is not null or archived_by is null);

-- Backfill rating from existing pipeline_cards where people.rating is null.
update public.people p
   set rating = c.rating
  from public.pipeline_cards c
 where c.person_id = p.id
   and c.rating is not null
   and p.rating is null;

-- Keep Contact ownership symmetric on existing prospect/customer rows so every
-- Contact has a consistent owner_id and sponsor_id.
update public.people
   set owner_id = coalesce(owner_id, sponsor_id),
       sponsor_id = coalesce(sponsor_id, owner_id)
 where biz_class in ('contact', 'prospect', 'customer')
   and (owner_id is null or sponsor_id is null)
   and coalesce(owner_id, sponsor_id) is not null;

-- ---------------------------------------------------------------------------
-- 2. Revisit timer columns on both pipeline boards & personal customer goal
-- ---------------------------------------------------------------------------

alter table public.pipeline_cards
  add column if not exists revisit_at date,
  add column if not exists revisit_note text
    constraint pipeline_cards_revisit_note_len check (revisit_note is null or char_length(revisit_note) <= 500);
alter table public.pipeline_cards drop constraint if exists pipeline_cards_revisit_column_check;
alter table public.pipeline_cards add constraint pipeline_cards_revisit_column_check
  check ((revisit_at is null and revisit_note is null)
         or column_id in ('not_now', 'referral_source', 'not_interested'));

alter table public.customer_cards
  add column if not exists revisit_at date,
  add column if not exists revisit_note text
    constraint customer_cards_revisit_note_len check (revisit_note is null or char_length(revisit_note) <= 500);
alter table public.customer_cards drop constraint if exists customer_cards_revisit_column_check;
alter table public.customer_cards add constraint customer_cards_revisit_column_check
  check ((revisit_at is null and revisit_note is null)
         or column_id in ('not_now', 'referral_source', 'not_interested'));

alter table public.pipeline_team_settings
  add column if not exists customer_meeting_goal integer
    constraint pipeline_team_settings_customer_meeting_goal_check
    check (customer_meeting_goal is null or (customer_meeting_goal >= 1 and customer_meeting_goal <= 9999)),
  add column if not exists personal_mg1_goal integer
    constraint pipeline_team_settings_personal_mg1_goal_check
    check (personal_mg1_goal is null or (personal_mg1_goal >= 1 and personal_mg1_goal <= 9999)),
  add column if not exists personal_customer_meeting_goal integer
    constraint pipeline_team_settings_personal_customer_meeting_goal_check
    check (personal_customer_meeting_goal is null or (personal_customer_meeting_goal >= 1 and personal_customer_meeting_goal <= 9999));

-- ---------------------------------------------------------------------------
-- 3. Upline privacy settings table & helpers
-- ---------------------------------------------------------------------------

create table public.upline_privacy (
  person_id text primary key references public.people (id) on delete cascade,
  workspace_id text not null default public.current_workspace_id()
    references public.workspaces (id) on delete cascade,
  contacts_access text not null default 'edit'
    check (contacts_access in ('edit', 'view', 'private')),
  sales_access text not null default 'detailed'
    check (sales_access in ('detailed', 'totals_only')),
  recruiting_access text not null default 'edit'
    check (recruiting_access in ('edit', 'view', 'private')),
  updated_at timestamptz not null default now()
);
comment on table public.upline_privacy is
  'Per-person opt-out controls for what their upline may see or edit. Absent row = defaults (edit / detailed / edit).';

create index upline_privacy_workspace_idx on public.upline_privacy (workspace_id);

-- Team business downline (apprentice & IBO only, plus self + deputy leaders).
create function public.visible_team_ids() returns setof text
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
    from public.members m
    where m.user_id = auth.uid()
    order by m.joined_at, m.workspace_id
    limit 1
  ),
  roots (id) as (
    select me.person_id from me where me.has_team
    union
    select d.leader_id
    from public.deputies d
    join me on d.deputy_id = me.person_id and d.workspace_id = me.workspace_id
    join public.members l
      on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
    where me.has_team
  ),
  team (id) as (
    select roots.id from roots
    union
    select c.id
    from public.people c
    join team t on c.sponsor_id = t.id
    where c.biz_class in ('apprentice', 'ibo')
      and c.workspace_id = (select me.workspace_id from me)
  )
  select me.person_id from me where not me.has_team
  union
  select team.id from team
$$;

-- Cycle-safe governing Tier-1 team member for a Contact (or the team member itself if already Tier-1),
-- scoped strictly to the caller's workspace and visible team subtree in O(depth) PK lookups.
create function public.contact_team_owner(p_person_id text) returns text
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  walk (id, biz_class, parent_id, workspace_id, path, depth) as (
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
      from public.people p
     where p.id = p_person_id
       and (public.is_service_caller()
            or p.workspace_id = (select me.workspace_id from me))
    union all
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  root as (
    select w.id, w.biz_class, w.workspace_id from walk w where w.depth = 0
  ),
  target as (
    select w.id, w.workspace_id
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1
  ),
  up (id, sponsor_id, workspace_id, path) as (
    select t.id, p.sponsor_id, t.workspace_id, array[t.id]
      from target t
      join public.people p on p.id = t.id
     where not public.is_service_caller()
       and exists (select 1 from me where me.has_team)
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  )
  select t.id
    from target t
    cross join root r
   where public.is_service_caller()
      or (
        exists (
          select 1
            from up u
            join me on me.workspace_id = u.workspace_id
           where u.id = me.person_id
              or exists (
                select 1 from public.deputies d
                join public.members l
                  on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                 where d.deputy_id = me.person_id
                   and d.workspace_id = me.workspace_id
                   and d.leader_id = u.id
              )
        )
        and (
          r.biz_class in ('apprentice', 'ibo')
          or (
            r.biz_class in ('contact', 'prospect', 'customer')
            and (
              not exists (
                select 1
                  from walk anc
                  join me on me.workspace_id = anc.workspace_id
                  left join public.upline_privacy u
                    on u.person_id = anc.id and u.workspace_id = anc.workspace_id
                 where anc.depth >= 1
                   and anc.id <> me.person_id
                   and coalesce(u.contacts_access, 'edit') = 'private'
              )
              or (
                (r.biz_class = 'prospect'
                 or exists (
                   select 1 from public.pipeline_cards pc
                    where pc.person_id = r.id
                      and pc.workspace_id = r.workspace_id
                      and pc.dropped_at is null
                 ))
                and not exists (
                  select 1
                    from walk anc
                    join me on me.workspace_id = anc.workspace_id
                    left join public.upline_privacy u
                      on u.person_id = anc.id and u.workspace_id = anc.workspace_id
                   where anc.depth >= 1
                     and anc.id <> me.person_id
                     and coalesce(u.recruiting_access, 'edit') = 'private'
                )
              )
            )
          )
        )
      )
$$;

-- O(depth) board-specific read/edit access check for recruiting & customer cards (exempts Tier-1 Team on recruiting;
-- enforces upline_privacy across every ancestor hop for Contacts; strictly workspace- & team-scoped).
create function public.board_card_access(
  p_board text,
  p_card_id text,
  p_require_edit boolean default false
) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  walk (id, biz_class, parent_id, workspace_id, path, depth) as (
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_card_id
       and p_board in ('recruiting', 'customer')
       and p_require_edit is not null
    union all
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  root_card as (
    select w.id, w.biz_class, w.workspace_id from walk w where w.depth = 0
  ),
  team_owner as (
    select w.id, w.workspace_id
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1
  ),
  up (id, sponsor_id, workspace_id, path) as (
    select t.id, p.sponsor_id, t.workspace_id, array[t.id]
      from team_owner t
      join public.people p on p.id = t.id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  in_team as (
    select exists (
      select 1
        from up u
        join me on me.workspace_id = u.workspace_id
       where u.id = me.person_id
          or exists (
            select 1 from public.deputies d
            join public.members l
              on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
             where d.deputy_id = me.person_id
               and d.workspace_id = me.workspace_id
               and d.leader_id = u.id
          )
    ) as ok
  )
  select exists (
    select 1
      from root_card rc
      cross join me
      cross join in_team it
     where it.ok
       and (
         (p_board = 'recruiting' and rc.biz_class in ('apprentice', 'ibo'))
         or (
           rc.biz_class in ('contact', 'prospect', 'customer')
           and not exists (
             select 1
               from walk anc
               left join public.upline_privacy u
                 on u.person_id = anc.id and u.workspace_id = anc.workspace_id
              where anc.depth >= 1
                and anc.id <> me.person_id
                and (
                  (p_board = 'recruiting'
                   and ((p_require_edit and coalesce(u.recruiting_access, 'edit') <> 'edit')
                        or (not p_require_edit and coalesce(u.recruiting_access, 'edit') = 'private')))
                  or ((p_board = 'customer'
                       or (p_board = 'recruiting'
                           and rc.biz_class in ('contact', 'customer')
                           and not exists (
                             select 1 from public.pipeline_cards pc
                              where pc.person_id = rc.id
                                and pc.workspace_id = rc.workspace_id
                                and pc.dropped_at is null
                           )))
                      and ((p_require_edit and coalesce(u.contacts_access, 'edit') <> 'edit')
                           or (not p_require_edit and coalesce(u.contacts_access, 'edit') = 'private')))
                )
           )
         )
       )
  )
$$;

-- O(depth) read visibility check for pipeline_moves ('recruiting'), customer_moves ('customer'),
-- and pipeline_step_cancellations ('cancellation'). Looks up the row by PK inside SECURITY DEFINER
-- so callers cannot spoof owner_id/card_id pairs; delegates existing people to board_card_access()
-- and checks upline_privacy across every ancestor hop of owner_id for historical/deleted cards.
create function public.board_move_visible(p_kind text, p_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  row_ref as (
    select 'recruiting'::text as board, pm.workspace_id, pm.person_id as card_id, pm.owner_id, true as hide_self
      from public.pipeline_moves pm
     where p_kind = 'recruiting' and pm.id = p_id
    union all
    select 'customer'::text, cm.workspace_id, cm.entry_id, cm.owner_id, false
      from public.customer_moves cm
     where p_kind = 'customer' and cm.id = p_id
    union all
    select sc.board, sc.workspace_id, sc.card_id, sc.owner_id, false
      from public.pipeline_step_cancellations sc
     where p_kind = 'cancellation' and sc.id = p_id
  ),
  checked as (
    select r.board, r.workspace_id, r.card_id, r.owner_id, r.hide_self,
           (r.card_id is not null and exists (
              select 1 from public.people p
               where p.id = r.card_id and p.workspace_id = r.workspace_id
           )) as card_exists
      from row_ref r
      join me on me.has_team and r.workspace_id = me.workspace_id
  ),
  walk (id, biz_class, parent_id, workspace_id, path, depth) as (
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
      from checked c
      join public.people p on p.id = c.owner_id and p.workspace_id = c.workspace_id
     where not c.card_exists
    union all
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  team_owner as (
    select w.id, w.workspace_id
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1
  ),
  up (id, sponsor_id, workspace_id, path) as (
    select t.id, p.sponsor_id, t.workspace_id, array[t.id]
      from team_owner t
      join public.people p on p.id = t.id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  in_team as (
    select exists (
      select 1
        from up u
        join me on me.workspace_id = u.workspace_id
       where u.id = me.person_id
          or exists (
            select 1 from public.deputies d
            join public.members l
              on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
             where d.deputy_id = me.person_id
               and d.workspace_id = me.workspace_id
               and d.leader_id = u.id
          )
    ) as ok
  )
  select exists (
    select 1
      from checked c
      cross join me
     where (
       c.card_exists
       and (not c.hide_self or c.card_id <> me.person_id)
       and public.board_card_access(c.board, c.card_id, false)
     ) or (
       not c.card_exists
       and (select it.ok from in_team it)
       and not exists (
         select 1
           from walk anc
           left join public.upline_privacy u
             on u.person_id = anc.id and u.workspace_id = anc.workspace_id
          where anc.id <> me.person_id
            and (
              (c.board = 'recruiting' and coalesce(u.recruiting_access, 'edit') = 'private')
              or (c.board = 'customer' and coalesce(u.contacts_access, 'edit') = 'private')
            )
       )
     )
  )
$$;

create function public.upline_contacts_access(p_owner_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select case
    when p_owner_id is null then 'private'
    when not (
      public.is_service_caller()
      or p_owner_id = public.current_person_id()
      or public.contact_team_owner(p_owner_id) is not null
    ) then 'private'
    else coalesce(
      (select u.contacts_access from public.upline_privacy u
        where u.person_id = p_owner_id
          and (public.is_service_caller() or u.workspace_id = public.current_workspace_id())),
      'edit'
    )
  end
$$;

create function public.upline_sales_access(p_owner_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select case
    when p_owner_id is null then 'totals_only'
    when not (
      public.is_service_caller()
      or p_owner_id = public.current_person_id()
      or public.contact_team_owner(p_owner_id) is not null
    ) then 'totals_only'
    else coalesce(
      (select u.sales_access from public.upline_privacy u
        where u.person_id = p_owner_id
          and (public.is_service_caller() or u.workspace_id = public.current_workspace_id())),
      'detailed'
    )
  end
$$;

create function public.upline_recruiting_access(p_owner_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select case
    when p_owner_id is null then 'private'
    when not (
      public.is_service_caller()
      or p_owner_id = public.current_person_id()
      or public.contact_team_owner(p_owner_id) is not null
    ) then 'private'
    else coalesce(
      (select u.recruiting_access from public.upline_privacy u
        where u.person_id = p_owner_id
          and (public.is_service_caller() or u.workspace_id = public.current_workspace_id())),
      'edit'
    )
  end
$$;

-- Helper: true when p_person_id is a Contact on the recruiting pipeline (has an active card or
-- legacy prospect), gated strictly by board_card_access('recruiting', ..., false) so private
-- recruiting status never leaks.
create function public.person_on_recruiting(p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select (public.is_service_caller() or public.board_card_access('recruiting', p_person_id, false))
     and exists (
       select 1 from public.people p
        where p.id = p_person_id
          and p.biz_class in ('contact', 'prospect', 'customer')
          and (public.is_service_caller() or p.workspace_id = public.current_workspace_id())
          and (
            p.biz_class = 'prospect'
            or exists (
              select 1 from public.pipeline_cards c
               where c.person_id = p.id
                 and c.workspace_id = p.workspace_id
                 and c.dropped_at is null
            )
          )
     )
$$;

-- Helper: may the caller edit this Contact (owner always; upline only when the relevant privacy
-- setting is 'edit' across every ancestor hop up to the governing Tier-1 team owner)?
-- Optional p_biz_class lets BEFORE INSERT / WITH CHECK recognize a newly inserted 'prospect'
-- before it exists in public.people. Always returns a strict non-null boolean and fails closed
-- to false under service_role / NULL auth.uid() and for non-Tier-1 p_owner_id without a real
-- owned p_person_id (zero hidden private Contact existence oracle).
create function public.can_edit_contact(
  p_owner_id text,
  p_person_id text,
  p_biz_class text default null
) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  walk (id, biz_class, parent_id, workspace_id, path, depth) as (
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_owner_id
    union all
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  owner_root as (
    select w.id, w.biz_class, w.workspace_id from walk w where w.depth = 0
  ),
  team_owner as (
    select w.id, w.workspace_id
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1
  ),
  up (id, sponsor_id, workspace_id, path) as (
    select t.id, p.sponsor_id, t.workspace_id, array[t.id]
      from team_owner t
      join public.people p on p.id = t.id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  in_team as (
    select exists (
      select 1
        from up u
        join me on me.workspace_id = u.workspace_id
       where u.id = me.person_id
          or exists (
            select 1 from public.deputies d
            join public.members l
              on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
             where d.deputy_id = me.person_id
               and d.workspace_id = me.workspace_id
               and d.leader_id = u.id
          )
    ) as ok
  )
  select exists (
    select 1
      from me
      cross join owner_root oroot
      cross join in_team it
     where it.ok
       and (
         oroot.biz_class in ('apprentice', 'ibo')
         or (
           p_person_id is not null
           and exists (
             select 1 from public.people pp
              where pp.id = p_person_id
                and pp.workspace_id = me.workspace_id
                and coalesce(pp.owner_id, pp.sponsor_id) = oroot.id
           )
         )
       )
       and (
         not exists (
           select 1
             from walk anc
             left join public.upline_privacy u
               on u.person_id = anc.id and u.workspace_id = anc.workspace_id
            where anc.id <> me.person_id
              and coalesce(u.contacts_access, 'edit') <> 'edit'
         )
         or (
           (
             case
               when p_biz_class is not null then
                 (
                   p_biz_class = 'prospect'
                   and (
                     oroot.biz_class in ('apprentice', 'ibo')
                     or exists (
                       select 1 from public.people pp
                        where pp.id = p_person_id
                          and pp.workspace_id = me.workspace_id
                          and coalesce(pp.owner_id, pp.sponsor_id) = oroot.id
                          and (
                            pp.biz_class = 'prospect'
                            or exists (
                              select 1 from public.pipeline_cards pc
                               where pc.person_id = pp.id
                                 and pc.workspace_id = me.workspace_id
                                 and pc.dropped_at is null
                            )
                          )
                     )
                   )
                 )
                 or (
                   p_biz_class in ('contact', 'customer')
                   and exists (
                     select 1 from public.pipeline_cards pc
                      where pc.person_id = p_person_id
                        and pc.workspace_id = me.workspace_id
                        and pc.dropped_at is null
                   )
                   and (
                     exists (
                       select 1 from public.people pp
                        where pp.id = p_person_id
                          and pp.workspace_id = me.workspace_id
                          and coalesce(pp.owner_id, pp.sponsor_id) = p_owner_id
                     )
                     or public.board_card_access('recruiting', p_person_id, true)
                   )
                 )
               else
                 public.person_on_recruiting(p_person_id)
                 and (
                   exists (
                     select 1 from public.people pp
                      where pp.id = p_person_id
                        and pp.workspace_id = me.workspace_id
                        and coalesce(pp.owner_id, pp.sponsor_id) = p_owner_id
                   )
                   or public.board_card_access('recruiting', p_person_id, true)
                 )
             end
           )
           and not exists (
             select 1
               from walk anc
               left join public.upline_privacy u
                 on u.person_id = anc.id and u.workspace_id = anc.workspace_id
              where anc.id <> me.person_id
                and coalesce(u.recruiting_access, 'edit') <> 'edit'
           )
         )
       )
  )
$$;

-- ---------------------------------------------------------------------------
-- 4. Migrate existing list_entries into public.people and drop list_entries
-- ---------------------------------------------------------------------------

do $$
declare
  rec record;
  v_target text;
begin
  create temp table _le_map (
    entry_id text primary key,
    person_id text not null
  ) on commit drop;

  for rec in select * from public.list_entries order by created_at, id loop
    if rec.prospect_id is not null
       and rec.customer_id is not null
       and rec.prospect_id <> rec.customer_id
       and exists (select 1 from public.people where id = rec.prospect_id) then
      -- Merge duplicate customer row into the prospect/team row without losing data or violating people_team_no_owner.
      v_target := rec.prospect_id;

      if exists (select 1 from public.people where id = rec.customer_id) then
        update public.people p
           set owner_id = case
                 when p.biz_class in ('contact', 'prospect', 'customer')
                   then coalesce(p.owner_id, c.owner_id, rec.owner_id)
                 else null
               end,
               sponsor_id = coalesce(
                 p.sponsor_id,
                 case when rec.owner_id <> p.id then rec.owner_id end
               ),
               how_known = coalesce(p.how_known, rec.how_known),
               rating = coalesce(p.rating, rec.rating),
               added_by = coalesce(p.added_by, rec.added_by),
               ditto_since = coalesce(p.ditto_since, c.ditto_since),
               monthly_volume = coalesce(p.monthly_volume, c.monthly_volume),
               phone = coalesce(p.phone, c.phone, rec.phone),
               email = coalesce(p.email, c.email, rec.email),
               location = coalesce(p.location, c.location),
               joined_date = coalesce(p.joined_date, c.joined_date),
               tags = coalesce(
                 (select array_agg(distinct t)
                    from unnest(coalesce(p.tags, '{}'::text[]) || coalesce(c.tags, '{}'::text[])) as t),
                 '{}'::text[]
               ),
               notes = (
                 select string_agg(part, E'\n')
                   from (
                     select distinct on (btrim(part)) part, ord
                       from (values (1, p.notes), (2, c.notes), (3, rec.notes)) as v(ord, part)
                      where part is not null and btrim(part) <> ''
                      order by btrim(part), ord
                   ) dedup
               )
          from public.people c
         where p.id = v_target and c.id = rec.customer_id;

        -- Repoint every child table referencing rec.customer_id before deleting it.
        update public.sales set customer_id = v_target where customer_id = rec.customer_id;
        update public.contacts set person_id = v_target where person_id = rec.customer_id;

        delete from public.attendances a
         where a.person_id = rec.customer_id
           and exists (
             select 1 from public.attendances a2
              where a2.event_id = a.event_id and a2.person_id = v_target
           );
        update public.attendances set person_id = v_target where person_id = rec.customer_id;
        update public.attendances set helper_id = v_target where helper_id = rec.customer_id;

        delete from public.logistics l
         where l.person_id = rec.customer_id
           and exists (
             select 1 from public.logistics l2
              where l2.event_id = l.event_id and l2.person_id = v_target
           );
        update public.logistics set person_id = v_target where person_id = rec.customer_id;

        update public.missed_event_notes set person_id = v_target where person_id = rec.customer_id;

        delete from public.shared_cost_members m
         where m.person_id = rec.customer_id
           and exists (
             select 1 from public.shared_cost_members m2
              where m2.cost_id = m.cost_id and m2.person_id = v_target
           );
        update public.shared_cost_members set person_id = v_target where person_id = rec.customer_id;

        delete from public.cost_overrides o
         where o.person_id = rec.customer_id
           and exists (
             select 1 from public.cost_overrides o2
              where o2.cost_id = o.cost_id and o2.person_id = v_target
           );
        update public.cost_overrides set person_id = v_target where person_id = rec.customer_id;

        delete from public.payments py
         where py.person_id = rec.customer_id
           and exists (
             select 1 from public.payments py2
              where py2.cost_id = py.cost_id and py2.person_id = v_target
           );
        update public.payments set person_id = v_target where person_id = rec.customer_id;

        update public.people set referred_by = v_target
         where referred_by = rec.customer_id and id <> v_target;
        update public.list_entries set referred_by = v_target
         where referred_by = rec.customer_id;
        update public.list_entries set customer_id = v_target
         where customer_id = rec.customer_id and id <> rec.id;

        update public.activity set related_person_id = v_target where related_person_id = rec.customer_id;
        update public.activity set entity_id = v_target
         where entity_id = rec.customer_id and entity_type = 'person';
        update public.card_tasks set person_id = v_target where person_id = rec.customer_id;
        update public.card_notes set person_id = v_target where person_id = rec.customer_id;
        update public.customer_moves set created_customer_id = v_target where created_customer_id = rec.customer_id;
        update public.invites set person_id = v_target where person_id = rec.customer_id;

        delete from public.people where id = rec.customer_id;
        -- Remove the synthetic 'Removed <name>' row inserted by people_before_delete during this merge.
        delete from public.activity
         where entity_id = rec.customer_id
           and kind = 'deleted'
           and actor_name = 'System'
           and "timestamp" >= now() - interval '5 seconds';
      else
        update public.people p
           set owner_id = case
                 when p.biz_class in ('contact', 'prospect', 'customer')
                   then coalesce(p.owner_id, rec.owner_id)
                 else null
               end,
               sponsor_id = coalesce(
                 p.sponsor_id,
                 case when rec.owner_id <> p.id then rec.owner_id end
               ),
               how_known = coalesce(p.how_known, rec.how_known),
               rating = coalesce(p.rating, rec.rating),
               added_by = coalesce(p.added_by, rec.added_by),
               phone = coalesce(p.phone, rec.phone),
               email = coalesce(p.email, rec.email),
               notes = coalesce(p.notes, rec.notes)
         where p.id = v_target;
      end if;
    elsif rec.prospect_id is not null and exists (select 1 from public.people where id = rec.prospect_id) then
      v_target := rec.prospect_id;
      update public.people p
         set owner_id = case
               when p.biz_class in ('contact', 'prospect', 'customer')
                 then coalesce(p.owner_id, rec.owner_id)
               else null
             end,
             sponsor_id = coalesce(
               p.sponsor_id,
               case when rec.owner_id <> p.id then rec.owner_id end
             ),
             how_known = coalesce(p.how_known, rec.how_known),
             rating = coalesce(p.rating, rec.rating),
             added_by = coalesce(p.added_by, rec.added_by),
             phone = coalesce(p.phone, rec.phone),
             email = coalesce(p.email, rec.email),
             notes = coalesce(p.notes, rec.notes)
       where p.id = v_target;
    elsif rec.customer_id is not null and exists (select 1 from public.people where id = rec.customer_id) then
      v_target := rec.customer_id;
      update public.people p
         set owner_id = case
               when p.biz_class in ('contact', 'prospect', 'customer')
                 then coalesce(p.owner_id, rec.owner_id)
               else null
             end,
             sponsor_id = coalesce(
               p.sponsor_id,
               case when rec.owner_id <> p.id then rec.owner_id end
             ),
             how_known = coalesce(p.how_known, rec.how_known),
             rating = coalesce(p.rating, rec.rating),
             added_by = coalesce(p.added_by, rec.added_by),
             phone = coalesce(p.phone, rec.phone),
             email = coalesce(p.email, rec.email),
             notes = coalesce(p.notes, rec.notes)
       where p.id = v_target;
    else
      v_target := rec.id;
      insert into public.people (
        id, workspace_id, name, phone, email, notes, biz_class,
        owner_id, sponsor_id, how_known, rating, added_by, joined_date, created_at
      )
      values (
        rec.id, rec.workspace_id, rec.name, rec.phone, rec.email, rec.notes, 'contact',
        rec.owner_id, rec.owner_id, rec.how_known, rec.rating, rec.added_by, rec.created_at::date, rec.created_at
      )
      on conflict (id) do nothing;
    end if;

    insert into _le_map (entry_id, person_id) values (rec.id, v_target)
    on conflict (entry_id) do nothing;
  end loop;

  -- Copy list_entries referrals onto the unified people rows.
  update public.people p
     set referred_by = coalesce(
           p.referred_by,
           le.referred_by,
           (select m2.person_id from _le_map m2 where m2.entry_id = le.referred_by_entry)
         )
    from public.list_entries le
    join _le_map m on m.entry_id = le.id
   where p.id = m.person_id
     and p.referred_by is null
     and coalesce(le.referred_by, (select m2.person_id from _le_map m2 where m2.entry_id = le.referred_by_entry)) is distinct from p.id;

  -- Convert people.referred_by_entry -> people.referred_by.
  update public.people p
     set referred_by = m.person_id
    from _le_map m
   where p.referred_by_entry = m.entry_id
     and p.referred_by is null
     and m.person_id <> p.id;

  -- Drop old FKs referencing public.list_entries before repointing IDs.
  alter table public.customer_cards drop constraint if exists customer_cards_entry_id_fkey;
  alter table public.card_tasks drop constraint if exists card_tasks_entry_id_fkey;
  alter table public.card_notes drop constraint if exists card_notes_entry_id_fkey;
  alter table public.people drop constraint if exists people_referred_by_entry_fkey;
  alter table public.people drop constraint if exists people_referred_by_one;

  -- Deduplicate customer_cards across all rows mapping to the same target person_id,
  -- keeping the already-mapped or most recently updated card.
  with ranked as (
    select c.entry_id,
           row_number() over (
             partition by coalesce(m.person_id, c.entry_id)
             order by (c.entry_id = coalesce(m.person_id, c.entry_id)) desc,
                      c.updated_at desc,
                      c.entered_at desc,
                      c.entry_id desc
           ) as rn
      from public.customer_cards c
      left join _le_map m on m.entry_id = c.entry_id
  )
  delete from public.customer_cards c
   using ranked r
   where c.entry_id = r.entry_id
     and r.rn > 1;

  update public.customer_cards c
     set entry_id = m.person_id
    from _le_map m
   where c.entry_id = m.entry_id and c.entry_id <> m.person_id;

  update public.customer_moves mv
     set entry_id = m.person_id
    from _le_map m
   where mv.entry_id = m.entry_id and mv.entry_id <> m.person_id;

  update public.card_tasks t
     set entry_id = m.person_id
    from _le_map m
   where t.entry_id = m.entry_id and t.entry_id <> m.person_id;

  update public.card_notes n
     set entry_id = m.person_id
    from _le_map m
   where n.entry_id = m.entry_id and n.entry_id <> m.person_id;

  update public.pipeline_step_cancellations sc
     set card_id = m.person_id
    from _le_map m
   where sc.board = 'customer'
     and sc.card_id = m.entry_id
     and sc.card_id <> m.person_id;

  update public.activity a
     set entity_id = m.person_id
    from _le_map m
   where a.entity_type = 'list_entry'
     and a.entity_id = m.entry_id
     and a.entity_id <> m.person_id;

  -- Remove any orphaned customer_cards/tasks/notes whose entry_id does not exist in people.
  delete from public.customer_cards c where not exists (select 1 from public.people p where p.id = c.entry_id);
  delete from public.card_tasks t where t.entry_id is not null and not exists (select 1 from public.people p where p.id = t.entry_id);
  delete from public.card_notes n where n.entry_id is not null and not exists (select 1 from public.people p where p.id = n.entry_id);

  -- Repoint FKs directly to public.people(id).
  alter table public.customer_cards
    add constraint customer_cards_entry_id_fkey
    foreign key (entry_id) references public.people (id) on delete cascade;
  alter table public.card_tasks
    add constraint card_tasks_entry_id_fkey
    foreign key (entry_id) references public.people (id) on delete cascade;
  alter table public.card_notes
    add constraint card_notes_entry_id_fkey
    foreign key (entry_id) references public.people (id) on delete cascade;
end
$$;

-- Recreate referral trigger without referred_by_entry BEFORE dropping the column.
create or replace function public.referral_guard() returns trigger
language plpgsql set search_path = ''
as $$
begin
  if not public.is_client_write() then
    return new;
  end if;
  if new.referred_by is not null
     and (tg_op = 'INSERT' or new.referred_by is distinct from old.referred_by)
     and not public.can_see_person(new.referred_by) then
    raise exception 'Referred by someone you can''t see' using errcode = '42501';
  end if;
  return new;
end $$;

drop trigger if exists people_referral_guard on public.people;
create trigger people_referral_guard
  before insert or update of referred_by on public.people
  for each row execute function public.referral_guard();

drop trigger if exists people_withdraw_invites on public.people;
create trigger people_withdraw_invites
  after update of biz_class, archived_at on public.people
  for each row
  when (((old.biz_class = any (array['apprentice'::text, 'ibo'::text]))
         and (new.biz_class = any (array['contact'::text, 'prospect'::text, 'customer'::text])))
        or (old.biz_class = 'prospect'::text
            and (new.biz_class = any (array['contact'::text, 'customer'::text])))
        or (old.archived_at is null and new.archived_at is not null))
  execute function public.people_withdraw_invites();

alter table public.people drop column if exists referred_by_entry;
drop table if exists public.list_entries cascade;
drop function if exists public.list_entries_guard();

-- Update functions that previously read public.list_entries.
create or replace function public.pipeline_step_cancellations_after_insert() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_person text;
  v_label text;
  v_why text;
begin
  v_person := new.card_id;
  if v_person is null or not exists (select 1 from public.people p where p.id = v_person) then
    return new;
  end if;
  -- The short name the app shows (bookingLabel): "First meeting (MG1)" -> "MG1".
  select coalesce(case when c.kind = 'milestone' then substring(c.label from '\(([^)]+)\)\s*$') end,
                  c.label) into v_label
    from public.board_columns(new.board, coalesce(new.owner_id, '')) c
   where c.id = new.column_id;
  if v_label is null then
    v_label := coalesce(
      (select s.label from public.pipeline_steps s where new.board = 'recruiting' and s.id = new.column_id),
      (select s.label from public.customer_steps s where new.board = 'customer' and s.id = new.column_id),
      'Next step');
  end if;
  v_why := case new.reason
    when 'they_cancelled' then 'They cancelled'
    when 'no_show' then 'No-show'
    when 'unreachable' then 'Couldn''t reach them'
    when 'not_interested' then 'Not interested anymore'
    else coalesce(nullif(trim(new.reason_text), ''), 'Other')
  end;
  insert into public.activity (id, workspace_id, "timestamp", actor_name, actor_id, entity_type,
                               entity_id, related_person_id, kind, summary, meta)
  values ('stepcancel-' || new.id, new.workspace_id, new.cancelled_at,
          coalesce((select p.name from public.people p where p.id = new.cancelled_by), 'Someone'),
          new.cancelled_by, 'person', v_person, v_person, 'note',
          v_label || ' cancelled · ' || v_why,
          jsonb_build_object('cancellationId', new.id, 'board', new.board, 'reason', new.reason))
  on conflict (id) do nothing;
  return new;
end $$;

create or replace function public.convert_card_followups() returns jsonb
language plpgsql set search_path = ''
as $$
declare
  v_tasks integer := 0;
  v_notes integer := 0;
  n integer;
begin
  -- Recruiting board: the contact's card; the owner is the sponsor/owner.
  with t as (
    select c.workspace_id, c.person_id, coalesce(p.sponsor_id, p.owner_id) as owner_id, c.updated_at, c.next_step_date,
           case when c.next_step_date is not null then c.next_step_time end as next_step_time,
           left(btrim(coalesce(
             (select b.label from public.board_columns('recruiting', coalesce(p.sponsor_id, p.owner_id, p.id)) b
               where b.id = c.next_column),
             (select s.label from public.pipeline_steps s where s.id = c.next_column),
             'Next step')), 200) as title
      from public.pipeline_cards c
      join public.people p on p.id = c.person_id
     where nullif(btrim(c.next_column), '') is not null
  ), ins as (
    insert into public.card_tasks (workspace_id, person_id, title, due_date, due_time, assignee_id,
                                   position, created_at, updated_at)
    select t.workspace_id, t.person_id, t.title, t.next_step_date, t.next_step_time, t.owner_id,
           (select coalesce(max(x.position) + 1, 0) from public.card_tasks x where x.person_id = t.person_id),
           t.updated_at, t.updated_at
      from t
     where not exists (
       select 1 from public.card_tasks x
        where x.person_id = t.person_id and x.title = t.title
          and x.due_date is not distinct from t.next_step_date
          and x.due_time is not distinct from t.next_step_time)
    returning 1
  )
  select count(*) into n from ins;
  v_tasks := v_tasks + n;

  -- Customer board: the contact's card; the owner is owner_id/sponsor_id.
  with t as (
    select c.workspace_id, c.entry_id, coalesce(e.owner_id, e.sponsor_id) as owner_id, c.updated_at, c.next_step_date,
           case when c.next_step_date is not null then c.next_step_time end as next_step_time,
           left(btrim(coalesce(
             (select b.label from public.board_columns('customer', coalesce(e.owner_id, e.sponsor_id, e.id)) b where b.id = c.next_column),
             (select s.label from public.customer_steps s where s.id = c.next_column),
             'Next step')), 200) as title
      from public.customer_cards c
      join public.people e on e.id = c.entry_id
     where nullif(btrim(c.next_column), '') is not null
  ), ins as (
    insert into public.card_tasks (workspace_id, entry_id, title, due_date, due_time, assignee_id,
                                   position, created_at, updated_at)
    select t.workspace_id, t.entry_id, t.title, t.next_step_date, t.next_step_time, t.owner_id,
           (select coalesce(max(x.position) + 1, 0) from public.card_tasks x where x.entry_id = t.entry_id),
           t.updated_at, t.updated_at
      from t
     where not exists (
       select 1 from public.card_tasks x
        where x.entry_id = t.entry_id and x.title = t.title
          and x.due_date is not distinct from t.next_step_date
          and x.due_time is not distinct from t.next_step_time)
    returning 1
  )
  select count(*) into n from ins;
  v_tasks := v_tasks + n;

  -- Notes.
  with t as (
    select c.workspace_id, c.person_id, coalesce(p.sponsor_id, p.owner_id) as owner_id, c.updated_at, left(btrim(c.note), 2000) as body
      from public.pipeline_cards c
      join public.people p on p.id = c.person_id
     where nullif(btrim(c.note), '') is not null
  ), ins as (
    insert into public.card_notes (workspace_id, person_id, author_id, body, created_at)
    select t.workspace_id, t.person_id, t.owner_id, t.body, t.updated_at
      from t
     where not exists (select 1 from public.card_notes x where x.person_id = t.person_id and x.body = t.body)
    returning 1
  )
  select count(*) into n from ins;
  v_notes := v_notes + n;

  with t as (
    select c.workspace_id, c.entry_id, coalesce(e.owner_id, e.sponsor_id) as owner_id, c.updated_at, left(btrim(c.note), 2000) as body
      from public.customer_cards c
      join public.people e on e.id = c.entry_id
     where nullif(btrim(c.note), '') is not null
  ), ins as (
    insert into public.card_notes (workspace_id, entry_id, author_id, body, created_at)
    select t.workspace_id, t.entry_id, t.owner_id, t.body, t.updated_at
      from t
     where not exists (select 1 from public.card_notes x where x.entry_id = t.entry_id and x.body = t.body)
    returning 1
  )
  select count(*) into n from ins;
  v_notes := v_notes + n;

  return jsonb_build_object('tasks', v_tasks, 'notes', v_notes);
end;
$$;

-- ---------------------------------------------------------------------------
-- 5. Updated visibility & privacy-aware RLS policies
-- ---------------------------------------------------------------------------

-- Unified visibility:
--   - Candidates see only themselves.
--   - Team (apprentice/ibo) in your downline (or deputy leader's downline) are always visible.
--   - Contacts (contact/prospect/customer) owned by you are always visible.
--   - Contacts owned by your downline (or deputy leader) are visible unless the owner opted
--     out via public.upline_privacy.
create or replace function public.visible_person_ids() returns setof text
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
    from public.members m
    where m.user_id = auth.uid()
    order by m.joined_at, m.workspace_id
    limit 1
  ),
  team (id) as (
    select vt.id from public.visible_team_ids() as vt(id)
  ),
  priv as (
    select u.person_id, u.contacts_access, u.recruiting_access
    from public.upline_privacy u, me
    where u.workspace_id = me.workspace_id
  ),
  rec_cards as (
    select pc.person_id
    from public.pipeline_cards pc, me
    where pc.workspace_id = me.workspace_id
      and pc.dropped_at is null
  ),
  contacts (id, biz_class, team_owner, contacts_ok, recruiting_ok, path) as (
    -- Base step: Contacts directly owned/sponsored by me or my visible team.
    -- Traverse whenever EITHER track is open so non-recruiting intermediates do not
    -- prematurely prune recruiting descendants; apply the per-row filter in the outer SELECT.
    select c.id,
           c.biz_class,
           coalesce(c.owner_id, c.sponsor_id) as team_owner,
           (coalesce(c.owner_id, c.sponsor_id) = me.person_id
            or coalesce(po.contacts_access, 'edit') <> 'private') as contacts_ok,
           (coalesce(c.owner_id, c.sponsor_id) = me.person_id
            or coalesce(po.recruiting_access, 'edit') <> 'private') as recruiting_ok,
           array[c.id] as path
    from public.people c
    cross join me
    left join priv po on po.person_id = coalesce(c.owner_id, c.sponsor_id)
    where me.has_team
      and c.workspace_id = me.workspace_id
      and c.biz_class in ('contact', 'prospect', 'customer')
      and (
        coalesce(c.owner_id, c.sponsor_id) = me.person_id
        or (
          coalesce(c.owner_id, c.sponsor_id) in (select team.id from team)
          and (
            coalesce(po.contacts_access, 'edit') <> 'private'
            or coalesce(po.recruiting_access, 'edit') <> 'private'
          )
        )
      )
    union all
    -- Recursive step: Contacts sponsored/owned by another Contact in the subtree
    -- (e.g. legacy/candidate-sponsored prospects like ctpo under candidate ctc),
    -- carrying per-track ancestor privacy flags across every hop and pruning only when both tracks close.
    select c.id,
           c.biz_class,
           k.team_owner,
           (k.contacts_ok and coalesce(pk.contacts_access, 'edit') <> 'private') as contacts_ok,
           (k.recruiting_ok and coalesce(pk.recruiting_access, 'edit') <> 'private') as recruiting_ok,
           k.path || c.id
    from public.people c
    join contacts k
      on (c.owner_id = k.id or (c.owner_id is null and c.sponsor_id = k.id))
    join me on c.workspace_id = me.workspace_id
    left join priv pk on pk.person_id = k.id
    where me.has_team
      and c.biz_class in ('contact', 'prospect', 'customer')
      and not (c.id = any(k.path))
      and (
        (k.contacts_ok and coalesce(pk.contacts_access, 'edit') <> 'private')
        or (k.recruiting_ok and coalesce(pk.recruiting_access, 'edit') <> 'private')
      )
  )
  select team.id from team
  union
  select contacts.id
    from contacts
   where contacts.contacts_ok
      or ((contacts.biz_class = 'prospect'
           or exists (select 1 from rec_cards rc where rc.person_id = contacts.id))
          and contacts.recruiting_ok)
$$;

-- Scope pre-existing SECURITY DEFINER lookup helpers to workspace + visibility (zero private
-- Contact or cross-workspace existence oracles while preserving service callers and Tier-1 room-splits).
create or replace function public.can_own_list(p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1 from public.people p
     where p.id = p_person_id
       and p.biz_class in ('apprentice', 'ibo')
       and (public.is_service_caller() or p.workspace_id = public.current_workspace_id())
  )
$$;

create or replace function public.person_workspace(p_person_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select p.workspace_id
    from public.people p
   where p.id = p_person_id
     and (
       public.is_service_caller()
       or (
         p.workspace_id = public.current_workspace_id()
         and (
           p.id = public.current_person_id()
           or p.biz_class in ('apprentice', 'ibo')
           or p.id in (select public.visible_person_ids())
         )
       )
     )
$$;

create or replace function public.has_paid(p_cost_id text, p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1
      from public.payments pay
      join public.shared_costs sc on sc.id = pay.cost_id
     where pay.cost_id = p_cost_id
       and pay.person_id = p_person_id
       and (
         public.is_service_caller()
         or (
           sc.workspace_id = public.current_workspace_id()
           and (
             pay.person_id = public.current_person_id()
             or pay.person_id in (select public.visible_person_ids())
             or (
               public.can_own_list(pay.person_id)
               and public.person_workspace(pay.person_id) = public.current_workspace_id()
             )
           )
         )
       )
  )
$$;

create or replace function public.customer_move_is_latest(p_move_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1 from public.customer_moves m
     where m.id = p_move_id
       and (
         public.is_service_caller()
         or (
           m.workspace_id = public.current_workspace_id()
           and public.board_move_visible('customer', m.id)
         )
       )
       and not exists (
         select 1 from public.customer_moves l
          where l.entry_id = m.entry_id
            and (l.moved_at, l.id) > (m.moved_at, m.id)
       )
  )
$$;

create or replace function public.pipeline_move_is_latest(p_move_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1 from public.pipeline_moves m
     where m.id = p_move_id
       and (
         public.is_service_caller()
         or (
           m.workspace_id = public.current_workspace_id()
           and public.board_move_visible('recruiting', m.id)
         )
       )
       and not exists (
         select 1 from public.pipeline_moves l
          where l.person_id = m.person_id
            and (l.moved_at, l.id) > (m.moved_at, m.id)
       )
  )
$$;

-- The people the caller is an upline of: exact set form of public.is_upline_of().
create or replace function public.card_upline_ids() returns setof text
language sql stable security definer set search_path = ''
as $$
  select v.id
    from public.visible_person_ids() v (id)
   where v.id is distinct from public.current_person_id()
     and v.id not in (select public.deputy_leader_ids())
     and exists (select 1 from public.people p
                  where p.id = v.id
                    and p.biz_class <> 'customer'
                    and p.workspace_id = public.current_workspace_id())
$$;

-- Downline IDs starting from p_root: cycle-safe, workspace-scoped, and strictly filtered
-- through visible_person_ids() for non-service callers so private Contacts/Prospects never leak,
-- while preserving unconditional Tier-1 traversal for cycle detection, deputies, and invites.
create or replace function public.downline_ids(p_root text) returns setof text
language sql stable security definer set search_path = ''
as $$
  with recursive team (id, workspace_id, path) as (
    select p.id, p.workspace_id, array[p.id]
      from public.people p
     where p.id = p_root
       and (
         public.is_service_caller()
         or (
           p.workspace_id = public.current_workspace_id()
           and (
             p.id = public.current_person_id()
             or p.id in (select public.visible_person_ids())
           )
         )
       )
    union all
    select c.id, c.workspace_id, t.path || c.id
      from public.people c
      join team t on c.sponsor_id = t.id and c.workspace_id = t.workspace_id
     where c.biz_class <> 'customer'
       and not (c.id = any(t.path))
  )
  select distinct t.id
    from team t
   where public.is_service_caller()
      or t.id = public.current_person_id()
      or t.id in (select public.visible_person_ids())
$$;

-- The sponsor line of a person, root first (depth 0), ending with the person.
-- Cycle-safe, workspace-scoped, and omits hidden private intermediate Contacts (no ID or PII
-- name leak) while preserving Tier-1 upline chains and dense 0-based depth.
create or replace function public.sponsor_chain(p_person_id text)
returns table (person_id text, depth integer, name text)
language sql stable security definer set search_path = ''
as $$
  with recursive up (id, biz_class, sponsor, workspace_id, path, d) as (
    select p.id, p.biz_class, coalesce(p.sponsor_id, p.owner_id), p.workspace_id, array[p.id], 0
      from public.people p
     where p.id = p_person_id
       and (
         public.is_service_caller()
         or (
           p.workspace_id = public.current_workspace_id()
           and (
             p_person_id = public.current_person_id()
             or public.can_see_person(p_person_id)
           )
         )
       )
    union all
    select s.id, s.biz_class, coalesce(s.sponsor_id, s.owner_id), up.workspace_id, up.path || s.id, up.d + 1
      from public.people s
      join up on s.id = up.sponsor and s.workspace_id = up.workspace_id
     where up.d < 100
       and up.sponsor is not null
       and not (s.id = any(up.path))
  ),
  filtered as (
    select up.id, up.d, p.name
      from up
      join public.people p on p.id = up.id
     where public.is_service_caller()
        or up.id = p_person_id
        or up.biz_class in ('apprentice', 'ibo')
        or public.can_see_person(up.id)
  )
  select f.id as person_id,
         (row_number() over (order by f.d desc) - 1)::integer as depth,
         f.name
    from filtered f
   order by depth
$$;

-- Helper: may the caller write person-level CRM records (e.g. check-ins in public.contacts,
-- missed_event_notes) for p_person_id? Team members always if visible; Contacts only when editable.
create function public.can_edit_person_contact(p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1
      from public.people p
     where p.id = p_person_id
       and p.workspace_id = public.current_workspace_id()
       and p.id in (select public.visible_person_ids())
       and (
         p.biz_class in ('apprentice', 'ibo')
         or public.can_edit_contact(coalesce(p.owner_id, p.sponsor_id), p.id, p.biz_class)
       )
  )
$$;

-- Customer missed-event follow-up: owner always; uplines only when contacts_access = 'edit' across all hops.
create or replace function public.is_customer_upline(p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1 from public.people p
     where p.id = p_person_id
       and p.biz_class = 'customer'
       and p.workspace_id = public.current_workspace_id()
       and coalesce(p.owner_id, p.sponsor_id) is not null
       and (
         coalesce(p.owner_id, p.sponsor_id) = public.current_person_id()
         or (
           public.is_upline_of(coalesce(p.owner_id, p.sponsor_id))
           and public.board_card_access('customer', p.id, true)
         )
       )
  )
$$;

-- O(depth) read/write access check for sales attributed to p_customer_id:
--   - Tier-1 buyers (apprentice/ibo): self always; visible team uplines/deputies only when
--     the buyer's sales_access = 'detailed'.
--   - Contacts (contact/prospect/customer): caller must be in the governing Tier-1 owner's
--     team subtree (or deputy of a leader above it), and EVERY ancestor hop
--     (anc.depth >= 1 and anc.id <> me.person_id) must allow sales_access = 'detailed'
--     plus contacts_access ('edit' when p_require_edit = true, else <> 'private').
--   - Fails strictly closed to false on NULL args, candidates, crossline, cross-workspace,
--     cycles, or non-existent IDs (zero direct-RPC existence/privacy oracle).
create function public.sales_customer_access(
  p_customer_id text,
  p_require_edit boolean default false
) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  walk (id, biz_class, parent_id, workspace_id, path, depth) as (
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_customer_id
       and p_require_edit is not null
    union all
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  root_cust as (
    select w.id, w.biz_class, w.workspace_id from walk w where w.depth = 0
  ),
  team_owner as (
    select w.id, w.workspace_id
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1
  ),
  up (id, sponsor_id, workspace_id, path) as (
    select t.id, p.sponsor_id, t.workspace_id, array[t.id]
      from team_owner t
      join public.people p on p.id = t.id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  in_team as (
    select exists (
      select 1
        from up u
        join me on me.workspace_id = u.workspace_id
       where u.id = me.person_id
          or exists (
            select 1 from public.deputies d
            join public.members l
              on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
             where d.deputy_id = me.person_id
               and d.workspace_id = me.workspace_id
               and d.leader_id = u.id
          )
    ) as ok
  )
  select exists (
    select 1
      from root_cust rc
      cross join me
      cross join in_team it
     where it.ok
       and (
         (
           rc.biz_class in ('apprentice', 'ibo')
           and (
             rc.id = me.person_id
             or not exists (
               select 1
                 from public.upline_privacy u
                where u.person_id = rc.id
                  and u.workspace_id = rc.workspace_id
                  and coalesce(u.sales_access, 'detailed') <> 'detailed'
             )
           )
         )
         or (
           rc.biz_class in ('contact', 'prospect', 'customer')
           and not exists (
             select 1
               from walk anc
               left join public.upline_privacy u
                 on u.person_id = anc.id and u.workspace_id = anc.workspace_id
              where anc.depth >= 1
                and anc.id <> me.person_id
                and (
                  coalesce(u.sales_access, 'detailed') <> 'detailed'
                  or (p_require_edit and coalesce(u.contacts_access, 'edit') <> 'edit')
                  or (not p_require_edit and coalesce(u.contacts_access, 'edit') = 'private')
                )
           )
         )
       )
  )
$$;

-- Helper: may the caller log/edit/delete sales for p_customer_id?
create function public.sales_can_write_customer(p_customer_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select public.sales_customer_access(p_customer_id, true)
$$;

-- Helper: shields pre-registration Contact sales (person_id IS DISTINCT FROM customer_id)
-- on Tier-1 team members (apprentice/ibo) whenever the target's immediate Tier-1 sponsor
-- (anc.depth = 1, matching pre-reg sales_customer_access() scope without bleeding unrelated
-- higher Tier-1 ancestors' privacy) OR any historical pipeline/customer move/cancellation
-- owner in the caller's visible team subtree (within that owner's Contact->Tier-1 governing
-- scope, excluding caller and caller's upline chain) carries active contacts_access or
-- sales_access privacy restrictions. Zero hidden-sale existence oracle on move_pipeline_card().
-- For Contact targets, delegates to sales_customer_access() so direct RPC calls have zero oracle.
-- Always returns strict non-null boolean; fails closed to false on NULL, candidate, crossline,
-- cross-workspace, cycles, or service_role.
create function public.sales_pre_reg_access(
  p_customer_id text,
  p_require_edit boolean default false
) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  me_up (id, sponsor_id, workspace_id, path) as (
    select p.id, p.sponsor_id, p.workspace_id, array[p.id]
      from public.people p
      join me on me.has_team and p.id = me.person_id and p.workspace_id = me.workspace_id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from me_up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and not (p.id = any(u.path))
  ),
  rc as (
    select p.id, p.biz_class, p.sponsor_id, p.workspace_id
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_customer_id
       and p_require_edit is not null
  ),
  up (id, sponsor_id, workspace_id, path, depth) as (
    select r.id, r.sponsor_id, r.workspace_id, array[r.id], 0
      from rc r
     where r.biz_class in ('apprentice', 'ibo')
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id, u.depth + 1
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  matched_root as (
    select min(u.depth) as root_depth
      from up u
      join me on me.workspace_id = u.workspace_id
     where u.depth >= 1
       and (
         u.id = me.person_id
         or exists (
           select 1 from public.deputies d
           join public.members l
             on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
            where d.deputy_id = me.person_id
              and d.workspace_id = me.workspace_id
              and d.leader_id = u.id
         )
       )
  ),
  mv_seeds (seed_id, workspace_id) as (
    select distinct s.owner_id, r.workspace_id
      from rc r
      cross join me
      join (
        select pm.owner_id, pm.workspace_id
          from public.pipeline_moves pm
         where pm.person_id = p_customer_id
           and pm.owner_id is not null
        union all
        select cm.owner_id, cm.workspace_id
          from public.customer_moves cm
         where cm.entry_id = p_customer_id
           and cm.owner_id is not null
        union all
        select sc.owner_id, sc.workspace_id
          from public.pipeline_step_cancellations sc
         where sc.card_id = p_customer_id
           and sc.owner_id is not null
      ) s on s.workspace_id = r.workspace_id
     where r.biz_class in ('apprentice', 'ibo')
       and r.id <> me.person_id
       and s.owner_id <> me.person_id
       and s.owner_id not in (select mu.id from me_up mu)
  ),
  mv_walk (seed_id, id, biz_class, parent_id, workspace_id, path, depth, in_owner_scope, reached_tier1) as (
    select s.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           p.workspace_id,
           array[p.id],
           0,
           true,
           p.biz_class in ('apprentice', 'ibo')
      from mv_seeds s
      join public.people p
        on p.id = s.seed_id
       and p.workspace_id = s.workspace_id
    union all
    select w.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           w.workspace_id,
           w.path || p.id,
           w.depth + 1,
           not w.reached_tier1,
           w.reached_tier1 or (p.biz_class in ('apprentice', 'ibo'))
      from mv_walk w
      join public.people p
        on p.id = w.parent_id
       and p.workspace_id = w.workspace_id
     where w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  mv_roots as (
    select w.seed_id,
           min(w.depth) filter (
             where w.id = me.person_id
                or exists (
                  select 1 from public.deputies d
                  join public.members l
                    on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                   where d.deputy_id = me.person_id
                     and d.workspace_id = me.workspace_id
                     and d.leader_id = w.id
                )
           ) as root_depth
      from mv_walk w
      cross join me
     group by w.seed_id
  )
  select exists (
    select 1
      from rc r
      cross join me
      cross join matched_root mr
     where (
       r.id = me.person_id
       or (
         r.biz_class in ('contact', 'prospect', 'customer')
         and public.sales_customer_access(r.id, p_require_edit)
       )
       or (
         r.biz_class in ('apprentice', 'ibo')
         and mr.root_depth is not null
         and not exists (
           select 1
             from up anc
             join public.upline_privacy u
               on u.person_id = anc.id and u.workspace_id = anc.workspace_id
            where anc.depth = 1
              and anc.id <> me.person_id
              and (
                coalesce(u.sales_access, 'detailed') <> 'detailed'
                or (p_require_edit and coalesce(u.contacts_access, 'edit') <> 'edit')
                or (not p_require_edit and coalesce(u.contacts_access, 'edit') = 'private')
              )
         )
         and not exists (
           select 1
             from mv_seeds s
             join mv_roots r2 on r2.seed_id = s.seed_id
            where r2.root_depth is not null
              and exists (
                select 1
                  from mv_walk w
                  join public.upline_privacy u
                    on u.person_id = w.id and u.workspace_id = w.workspace_id
                 where w.seed_id = s.seed_id
                   and w.depth <= r2.root_depth
                   and w.in_owner_scope
                   and w.id <> me.person_id
                   and (
                     not (
                       r.sponsor_id = me.person_id
                       or exists (
                         select 1 from public.deputies d
                         join public.members l
                           on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                          where d.deputy_id = me.person_id
                            and d.workspace_id = me.workspace_id
                            and d.leader_id = r.sponsor_id
                       )
                     )
                     or w.biz_class in ('contact', 'prospect', 'customer')
                   )
                   and (
                     coalesce(u.sales_access, 'detailed') <> 'detailed'
                     or (p_require_edit and coalesce(u.contacts_access, 'edit') <> 'edit')
                     or (not p_require_edit and coalesce(u.contacts_access, 'edit') = 'private')
                   )
              )
         )
       )
     )
  )
$$;

-- Helper: may the caller hard-delete a Contact (which cascades cards, notes, tasks, and sales,
-- and reparents Contact children via people_before_delete)?
-- First verifies target + in_team + unrestricted ancestor walk BEFORE inspecting subtree/sub_seeds
-- (zero hidden-target existence oracle on private downlines). Then walks the cycle-safe Contact
-- subtree (depth < 64) and blocks deletion if any node (depth >= 0) carries active upline_privacy
-- (other than caller), unwritable historical sales (as customer_id or seller person_id), or
-- restricted provenance (strict moves/cancellations or non-strict notes/tasks/added_by excluding
-- caller's upline chain and non-strict crossline actors per It10-D2).
-- Always returns a strict non-null boolean; fails closed to false on NULL, spoofed p_owner_id,
-- self, Tier-1, candidate, crossline, cross-workspace, cycles, or service_role.
create function public.can_delete_contact(
  p_owner_id text,
  p_person_id text
) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  me_up (id, sponsor_id, workspace_id, path) as (
    select p.id, p.sponsor_id, p.workspace_id, array[p.id]
      from public.people p
      join me on me.has_team and p.id = me.person_id and p.workspace_id = me.workspace_id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from me_up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and not (p.id = any(u.path))
  ),
  target as (
    select p.id, p.workspace_id
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_person_id
       and p.id <> me.person_id
       and p.biz_class in ('contact', 'prospect', 'customer')
       and p_owner_id is not null
       and coalesce(p.owner_id, p.sponsor_id) = p_owner_id
  ),
  walk (id, biz_class, parent_id, workspace_id, path, depth) as (
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[t.id, p.id], 0
      from target t
      join public.people p on p.id = p_owner_id and p.workspace_id = t.workspace_id
     where p.id <> t.id
    union all
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  team_owner as (
    select w.id, w.workspace_id
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1
  ),
  up (id, sponsor_id, workspace_id, path) as (
    select t.id, p.sponsor_id, t.workspace_id, array[t.id]
      from team_owner t
      join public.people p on p.id = t.id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  in_team as (
    select exists (
      select 1
        from up u
        join me on me.workspace_id = u.workspace_id
       where u.id = me.person_id
          or exists (
            select 1 from public.deputies d
            join public.members l
              on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
             where d.deputy_id = me.person_id
               and d.workspace_id = me.workspace_id
               and d.leader_id = u.id
          )
    ) as ok
  ),
  subtree (id, workspace_id, path, depth) as (
    select t.id, t.workspace_id, array[t.id], 0
      from target t
      cross join me
      cross join in_team it
     where it.ok
       and not exists (
         select 1
           from walk anc
           left join public.upline_privacy u
             on u.person_id = anc.id and u.workspace_id = anc.workspace_id
          where anc.id <> me.person_id
            and (
              coalesce(u.contacts_access, 'edit') <> 'edit'
              or coalesce(u.recruiting_access, 'edit') <> 'edit'
              or coalesce(u.sales_access, 'detailed') <> 'detailed'
            )
       )
    union all
    select p.id, st.workspace_id, st.path || p.id, st.depth + 1
      from subtree st
      join public.people p
        on p.workspace_id = st.workspace_id
       and p.biz_class in ('contact', 'prospect', 'customer')
       and coalesce(p.owner_id, p.sponsor_id) = st.id
     where not (p.id = any(st.path))
       and st.depth < 64
  ),
  sub_seeds (seed_id, workspace_id, is_strict) as (
    select s.owner_id, st.workspace_id, bool_or(s.is_strict) as is_strict
      from subtree st
      cross join me
      join lateral (
        select pm.owner_id, pm.workspace_id, true as is_strict
          from public.pipeline_moves pm
         where pm.person_id = st.id
           and pm.owner_id is not null
        union all
        select cm.owner_id, cm.workspace_id, true as is_strict
          from public.customer_moves cm
         where cm.entry_id = st.id
           and cm.owner_id is not null
        union all
        select sc.owner_id, sc.workspace_id, true as is_strict
          from public.pipeline_step_cancellations sc
         where sc.card_id = st.id
           and sc.owner_id is not null
        union all
        select cn.author_id, cn.workspace_id, false as is_strict
          from public.card_notes cn
         where (cn.person_id = st.id or cn.entry_id = st.id)
           and cn.author_id is not null
        union all
        select ct.created_by, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = st.id or ct.entry_id = st.id)
           and ct.created_by is not null
        union all
        select ct.assignee_id, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = st.id or ct.entry_id = st.id)
           and ct.assignee_id is not null
        union all
        select p2.added_by, p2.workspace_id, false as is_strict
          from public.people p2
         where p2.id = st.id
           and p2.added_by is not null
           and exists (
             select 1 from public.people ap
              where ap.id = p2.added_by
                and ap.workspace_id = p2.workspace_id
           )
      ) s on s.workspace_id = st.workspace_id
     where s.owner_id <> me.person_id
       and (s.is_strict or s.owner_id not in (select mu.id from me_up mu))
     group by s.owner_id, st.workspace_id
  ),
  sub_walk (seed_id, id, biz_class, parent_id, workspace_id, path, depth) as (
    select s.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           p.workspace_id,
           array[p.id],
           0
      from sub_seeds s
      join public.people p
        on p.id = s.seed_id
       and p.workspace_id = s.workspace_id
    union all
    select w.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           w.workspace_id,
           w.path || p.id,
           w.depth + 1
      from sub_walk w
      join public.people p
        on p.id = w.parent_id
       and p.workspace_id = w.workspace_id
     where w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  sub_roots as (
    select w.seed_id,
           min(w.depth) filter (
             where w.id = me.person_id
                or exists (
                  select 1 from public.deputies d
                  join public.members l
                    on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                   where d.deputy_id = me.person_id
                     and d.workspace_id = me.workspace_id
                     and d.leader_id = w.id
                )
           ) as root_depth
      from sub_walk w
      cross join me
     group by w.seed_id
  )
  select exists (
    select 1
      from subtree root
      cross join me
     where root.depth = 0
       and not exists (
         select 1
           from subtree st
           join public.upline_privacy u
             on u.person_id = st.id and u.workspace_id = st.workspace_id
          where st.id <> me.person_id
            and (
              coalesce(u.contacts_access, 'edit') <> 'edit'
              or coalesce(u.recruiting_access, 'edit') <> 'edit'
              or coalesce(u.sales_access, 'detailed') <> 'detailed'
            )
       )
       and not exists (
         select 1
           from subtree st
           join public.sales s
             on s.workspace_id = st.workspace_id
            and s.customer_id = st.id
          where s.person_id is not null
            and s.person_id <> me.person_id
            and not (
              public.sales_can_write_customer(s.person_id)
              and public.upline_sales_access(s.person_id) = 'detailed'
              and (
                s.person_id = s.customer_id
                or public.upline_contacts_access(s.person_id) = 'edit'
              )
            )
       )
       and not exists (
         select 1
           from subtree st
           join public.sales s
             on s.workspace_id = st.workspace_id
            and s.person_id = st.id
            and s.customer_id is distinct from st.id
          where not (
            public.sales_can_write_customer(s.customer_id)
            and public.sales_pre_reg_access(s.customer_id, true)
          )
       )
       and not exists (
         select 1
           from sub_seeds s
           left join sub_roots r on r.seed_id = s.seed_id
          where (s.is_strict and r.root_depth is null)
             or (
               r.root_depth is not null
               and exists (
                 select 1
                   from sub_walk w
                   join public.upline_privacy u
                     on u.person_id = w.id and u.workspace_id = w.workspace_id
                  where w.seed_id = s.seed_id
                    and w.depth <= r.root_depth
                    and w.id <> me.person_id
                    and (
                      coalesce(u.contacts_access, 'edit') <> 'edit'
                      or coalesce(u.recruiting_access, 'edit') <> 'edit'
                      or coalesce(u.sales_access, 'detailed') <> 'detailed'
                    )
               )
             )
       )
   )
$$;

-- Helper: verifies that p_person_id is a visible Tier-1 team member in the caller's subtree
-- with no active upline_privacy restrictions on p_person_id, any Tier-1 ancestor up to caller /
-- active deputy leader, OR any provenance owner/actor (pipeline_moves, customer_moves,
-- pipeline_step_cancellations as strict card-owner seeds; card_notes.author_id,
-- card_tasks.created_by/assignee_id, and people.added_by as actor seeds excluding caller's own
-- upline chain so an upline-authored note/task never blocks downlines). Runs SECURITY DEFINER so
-- caller RLS cannot blind the guard. Fails strictly closed to non-null false on NULL,
-- service_role, self, non-Tier-1, candidate, deputy's own leader, crossline, cross-workspace,
-- or cycles (zero existence oracle).
create function public.move_owners_all_editable(
  p_person_id text
) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  me_up (id, sponsor_id, workspace_id, path) as (
    select p.id, p.sponsor_id, p.workspace_id, array[p.id]
      from public.people p
      join me on me.has_team and p.id = me.person_id and p.workspace_id = me.workspace_id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from me_up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and not (p.id = any(u.path))
  ),
  target as (
    select p.id, p.workspace_id, p.sponsor_id
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_person_id
       and p.id <> me.person_id
       and p.biz_class in ('apprentice', 'ibo')
  ),
  up (id, sponsor_id, workspace_id, path, depth) as (
    select t.id, t.sponsor_id, t.workspace_id, array[t.id], 0
      from target t
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id, u.depth + 1
      from up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  matched_root as (
    select min(u.depth) as root_depth
      from up u
      join me on me.workspace_id = u.workspace_id
     where u.depth >= 1
       and (
         u.id = me.person_id
         or exists (
           select 1 from public.deputies d
           join public.members l
             on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
            where d.deputy_id = me.person_id
              and d.workspace_id = me.workspace_id
              and d.leader_id = u.id
         )
       )
  ),
  seeds (seed_id, workspace_id, is_strict) as (
    select s.owner_id, t.workspace_id, bool_or(s.is_strict) as is_strict
      from target t
      cross join me
      join (
        select pm.owner_id, pm.workspace_id, true as is_strict
          from public.pipeline_moves pm
         where pm.person_id = p_person_id
           and pm.owner_id is not null
        union all
        select cm.owner_id, cm.workspace_id, true as is_strict
          from public.customer_moves cm
         where cm.entry_id = p_person_id
           and cm.owner_id is not null
        union all
        select sc.owner_id, sc.workspace_id, true as is_strict
          from public.pipeline_step_cancellations sc
         where sc.card_id = p_person_id
           and sc.owner_id is not null
        union all
        select cn.author_id, cn.workspace_id, false as is_strict
          from public.card_notes cn
         where (cn.person_id = p_person_id or cn.entry_id = p_person_id)
           and cn.author_id is not null
        union all
        select ct.created_by, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = p_person_id or ct.entry_id = p_person_id)
           and ct.created_by is not null
        union all
        select ct.assignee_id, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = p_person_id or ct.entry_id = p_person_id)
           and ct.assignee_id is not null
        union all
        select t2.added_by, t2.workspace_id, false as is_strict
          from public.people t2
         where t2.id = p_person_id
           and t2.added_by is not null
           and exists (
             select 1 from public.people ap
              where ap.id = t2.added_by
                and ap.workspace_id = t2.workspace_id
           )
      ) s on s.workspace_id = t.workspace_id
     where s.owner_id <> me.person_id
       and (s.is_strict or s.owner_id not in (select mu.id from me_up mu))
     group by s.owner_id, t.workspace_id
  ),
  mo_walk (seed_id, id, biz_class, parent_id, workspace_id, path, depth) as (
    select s.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           p.workspace_id,
           array[p.id],
           0
      from seeds s
      join public.people p
        on p.id = s.seed_id
       and p.workspace_id = s.workspace_id
    union all
    select w.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           w.workspace_id,
           w.path || p.id,
           w.depth + 1
      from mo_walk w
      join public.people p
        on p.id = w.parent_id
       and p.workspace_id = w.workspace_id
     where w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  mo_roots as (
    select w.seed_id,
           min(w.depth) filter (
             where w.id = me.person_id
                or exists (
                  select 1 from public.deputies d
                  join public.members l
                    on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                   where d.deputy_id = me.person_id
                     and d.workspace_id = me.workspace_id
                     and d.leader_id = w.id
                )
           ) as root_depth
      from mo_walk w
      cross join me
     group by w.seed_id
  )
  select exists (
    select 1
      from target t
      cross join me
      cross join matched_root mr
     where mr.root_depth is not null
       and not exists (
         select 1
           from up anc
           join public.upline_privacy u
             on u.person_id = anc.id and u.workspace_id = anc.workspace_id
          where anc.depth <= mr.root_depth
            and anc.id <> me.person_id
            and (
              coalesce(u.contacts_access, 'edit') <> 'edit'
              or coalesce(u.recruiting_access, 'edit') <> 'edit'
              or coalesce(u.sales_access, 'detailed') <> 'detailed'
            )
       )
       and not exists (
         select 1
           from seeds s
           left join mo_roots r on r.seed_id = s.seed_id
          where (s.is_strict and r.root_depth is null)
             or (
               r.root_depth is not null
               and exists (
                 select 1
                   from mo_walk w
                   join public.upline_privacy u
                     on u.person_id = w.id and u.workspace_id = w.workspace_id
                  where w.seed_id = s.seed_id
                    and w.depth <= r.root_depth
                    and w.id <> me.person_id
                    and (
                      coalesce(u.contacts_access, 'edit') <> 'edit'
                      or coalesce(u.recruiting_access, 'edit') <> 'edit'
                      or coalesce(u.sales_access, 'detailed') <> 'detailed'
                    )
               )
             )
       )
  )
$$;

-- Helper: may the caller hard-delete or demote a Tier-1 team member (apprentice/ibo)?
-- Fails strictly closed to false on NULL, self, non-Tier-1, candidate, deputy's own leader,
-- crossline, downline, cross-workspace, cycles, or service_role.
-- Unconditionally blocks deletion/demotion if move_owners_all_editable(p_person_id) is false, OR if
-- p_person_id or any recursive Contact descendant carries active upline_privacy, restricted
-- provenance, an unwritable non-caller seller's historical sale (customer_id = st.id), OR is the
-- attributed seller (person_id = st.id) on an unwritable customer's sale (prevents ON DELETE SET NULL
-- PV forgery).
create function public.can_delete_team_member(p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  me_up (id, sponsor_id, workspace_id, path) as (
    select p.id, p.sponsor_id, p.workspace_id, array[p.id]
      from public.people p
      join me on me.has_team and p.id = me.person_id and p.workspace_id = me.workspace_id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from me_up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and not (p.id = any(u.path))
  ),
  subtree (id, biz_class, workspace_id, path, depth) as (
    select p.id, p.biz_class, p.workspace_id, array[p.id], 0
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_person_id
       and public.move_owners_all_editable(p.id)
    union all
    select p.id, p.biz_class, st.workspace_id, st.path || p.id, st.depth + 1
      from subtree st
      join public.people p
        on p.workspace_id = st.workspace_id
       and p.biz_class in ('contact', 'prospect', 'customer')
       and coalesce(p.owner_id, p.sponsor_id) = st.id
     where not (p.id = any(st.path))
       and st.depth < 64
  ),
  sub_seeds (seed_id, workspace_id, is_strict) as (
    select s.owner_id, st.workspace_id, bool_or(s.is_strict) as is_strict
      from subtree st
      cross join me
      join lateral (
        select pm.owner_id, pm.workspace_id, true as is_strict
          from public.pipeline_moves pm
         where pm.person_id = st.id
           and pm.owner_id is not null
        union all
        select cm.owner_id, cm.workspace_id, true as is_strict
          from public.customer_moves cm
         where cm.entry_id = st.id
           and cm.owner_id is not null
        union all
        select sc.owner_id, sc.workspace_id, true as is_strict
          from public.pipeline_step_cancellations sc
         where sc.card_id = st.id
           and sc.owner_id is not null
        union all
        select cn.author_id, cn.workspace_id, false as is_strict
          from public.card_notes cn
         where (cn.person_id = st.id or cn.entry_id = st.id)
           and cn.author_id is not null
        union all
        select ct.created_by, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = st.id or ct.entry_id = st.id)
           and ct.created_by is not null
        union all
        select ct.assignee_id, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = st.id or ct.entry_id = st.id)
           and ct.assignee_id is not null
        union all
        select p2.added_by, p2.workspace_id, false as is_strict
          from public.people p2
         where p2.id = st.id
           and p2.added_by is not null
           and exists (
             select 1 from public.people ap
              where ap.id = p2.added_by
                and ap.workspace_id = p2.workspace_id
           )
      ) s on s.workspace_id = st.workspace_id
     where st.depth >= 1
       and s.owner_id <> me.person_id
       and (s.is_strict or s.owner_id not in (select mu.id from me_up mu))
     group by s.owner_id, st.workspace_id
  ),
  sub_walk (seed_id, id, biz_class, parent_id, workspace_id, path, depth) as (
    select s.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           p.workspace_id,
           array[p.id],
           0
      from sub_seeds s
      join public.people p
        on p.id = s.seed_id
       and p.workspace_id = s.workspace_id
    union all
    select w.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           w.workspace_id,
           w.path || p.id,
           w.depth + 1
      from sub_walk w
      join public.people p
        on p.id = w.parent_id
       and p.workspace_id = w.workspace_id
     where w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  sub_roots as (
    select w.seed_id,
           min(w.depth) filter (
             where w.id = me.person_id
                or exists (
                  select 1 from public.deputies d
                  join public.members l
                    on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                   where d.deputy_id = me.person_id
                     and d.workspace_id = me.workspace_id
                     and d.leader_id = w.id
                )
           ) as root_depth
      from sub_walk w
      cross join me
     group by w.seed_id
  )
  select exists (
    select 1
      from subtree root
      cross join me
     where root.depth = 0
       and not exists (
         select 1
           from subtree st
           join public.upline_privacy u
             on u.person_id = st.id and u.workspace_id = st.workspace_id
          where st.depth >= 1
            and (
              coalesce(u.contacts_access, 'edit') <> 'edit'
              or coalesce(u.recruiting_access, 'edit') <> 'edit'
              or coalesce(u.sales_access, 'detailed') <> 'detailed'
            )
       )
       and not exists (
         select 1
           from subtree st
           join public.sales s
             on s.workspace_id = st.workspace_id
            and s.customer_id = st.id
          where s.person_id is not null
            and s.person_id <> me.person_id
            and not (
              public.sales_can_write_customer(s.person_id)
              and public.upline_sales_access(s.person_id) = 'detailed'
              and (
                s.person_id = s.customer_id
                or public.upline_contacts_access(s.person_id) = 'edit'
              )
            )
       )
       and not exists (
         select 1
           from subtree st
           join public.sales s
             on s.workspace_id = st.workspace_id
            and s.person_id = st.id
            and s.customer_id is distinct from st.id
          where not (
            public.sales_can_write_customer(s.customer_id)
            and public.sales_pre_reg_access(s.customer_id, true)
          )
       )
       and not exists (
         select 1
           from sub_seeds s
           left join sub_roots r on r.seed_id = s.seed_id
          where (s.is_strict and r.root_depth is null)
             or (
               r.root_depth is not null
               and exists (
                 select 1
                   from sub_walk w
                   join public.upline_privacy u
                     on u.person_id = w.id and u.workspace_id = w.workspace_id
                  where w.seed_id = s.seed_id
                    and w.depth <= r.root_depth
                    and w.id <> me.person_id
                    and (
                      coalesce(u.contacts_access, 'edit') <> 'edit'
                      or coalesce(u.recruiting_access, 'edit') <> 'edit'
                      or coalesce(u.sales_access, 'detailed') <> 'detailed'
                    )
               )
             )
       )
  )
$$;

-- Helper: may the caller assign Contact p_person_id (with target biz_class p_new_biz_class) to
-- destination owner p_new_owner_id? First verifies the caller already has full all-track access to
-- p_person_id (zero existence oracle on hidden cards / moves / tasks / notes / sales / descendants),
-- walks p_person_id and all recursive Contact descendants (subtree), refuses if any descendant has
-- active upline_privacy, restricted provenance, or unwritable sales, and enforces destination-owner
-- (and ancestor up to caller/active deputy leader) recruiting_access = 'edit' when the subtree
-- enters or carries any prospect/archived/recruiting artifact, contacts_access = 'edit' when the
-- subtree enters contact/customer, demotes from Tier-1, or carries any contact/customer/archived/
-- customer-board/sale artifact, and sales_access = 'detailed' when the subtree carries any sale.
-- Fails closed to non-null false on NULL, self-owner, service_role, hidden IDs, crossline, or cycles.
create function public.can_assign_contact_owner(
  p_person_id text,
  p_new_biz_class text,
  p_new_owner_id text
) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  me_up (id, sponsor_id, workspace_id, path) as (
    select p.id, p.sponsor_id, p.workspace_id, array[p.id]
      from public.people p
      join me on me.has_team and p.id = me.person_id and p.workspace_id = me.workspace_id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from me_up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and not (p.id = any(u.path))
  ),
  target as (
    select p.id, p.biz_class, p.archived_at, p.ditto_since, p.monthly_volume, p.workspace_id, p.owner_id, p.sponsor_id
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_person_id
       and p.id <> me.person_id
       and p_new_biz_class in ('contact', 'prospect', 'customer')
       and p_new_owner_id is not null
       and p_new_owner_id <> p_person_id
       and (
         (
           p.biz_class in ('contact', 'prospect', 'customer')
           and (
             coalesce(p.owner_id, p.sponsor_id) = me.person_id
             or (
               public.board_card_access('customer', p.id, true)
               and public.board_card_access('recruiting', p.id, true)
               and public.sales_customer_access(p.id, true)
             )
           )
         )
         or (
           p.biz_class in ('apprentice', 'ibo')
           and public.can_delete_team_member(p.id)
         )
       )
  ),
  subtree (id, biz_class, archived_at, ditto_since, monthly_volume, workspace_id, path, depth) as (
    select t.id, t.biz_class, t.archived_at, t.ditto_since, t.monthly_volume, t.workspace_id, array[t.id], 0
      from target t
    union all
    select p.id, p.biz_class, p.archived_at, p.ditto_since, p.monthly_volume, st.workspace_id, st.path || p.id, st.depth + 1
      from subtree st
      join public.people p
        on p.workspace_id = st.workspace_id
       and p.biz_class in ('contact', 'prospect', 'customer')
       and coalesce(p.owner_id, p.sponsor_id) = st.id
     where not (p.id = any(st.path))
       and st.depth < 64
  ),
  sub_seeds (seed_id, workspace_id, is_strict) as (
    select s.owner_id, st.workspace_id, bool_or(s.is_strict) as is_strict
      from subtree st
      cross join me
      join lateral (
        select pm.owner_id, pm.workspace_id, true as is_strict
          from public.pipeline_moves pm
         where pm.person_id = st.id
           and pm.owner_id is not null
        union all
        select cm.owner_id, cm.workspace_id, true as is_strict
          from public.customer_moves cm
         where cm.entry_id = st.id
           and cm.owner_id is not null
        union all
        select sc.owner_id, sc.workspace_id, true as is_strict
          from public.pipeline_step_cancellations sc
         where sc.card_id = st.id
           and sc.owner_id is not null
        union all
        select cn.author_id, cn.workspace_id, false as is_strict
          from public.card_notes cn
         where (cn.person_id = st.id or cn.entry_id = st.id)
           and cn.author_id is not null
        union all
        select ct.created_by, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = st.id or ct.entry_id = st.id)
           and ct.created_by is not null
        union all
        select ct.assignee_id, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = st.id or ct.entry_id = st.id)
           and ct.assignee_id is not null
        union all
        select p2.added_by, p2.workspace_id, false as is_strict
          from public.people p2
         where p2.id = st.id
           and p2.added_by is not null
           and exists (
             select 1 from public.people ap
              where ap.id = p2.added_by
                and ap.workspace_id = p2.workspace_id
           )
      ) s on s.workspace_id = st.workspace_id
     where s.owner_id <> me.person_id
       and (s.is_strict or s.owner_id not in (select mu.id from me_up mu))
     group by s.owner_id, st.workspace_id
  ),
  sub_walk (seed_id, id, biz_class, parent_id, workspace_id, path, depth) as (
    select s.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           p.workspace_id,
           array[p.id],
           0
      from sub_seeds s
      join public.people p
        on p.id = s.seed_id
       and p.workspace_id = s.workspace_id
    union all
    select w.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           w.workspace_id,
           w.path || p.id,
           w.depth + 1
      from sub_walk w
      join public.people p
        on p.id = w.parent_id
       and p.workspace_id = w.workspace_id
     where w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  sub_roots as (
    select w.seed_id,
           min(w.depth) filter (
             where w.id = me.person_id
                or exists (
                  select 1 from public.deputies d
                  join public.members l
                    on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                   where d.deputy_id = me.person_id
                     and d.workspace_id = me.workspace_id
                     and d.leader_id = w.id
                )
           ) as root_depth
      from sub_walk w
      cross join me
     group by w.seed_id
  ),
  dst_walk (id, biz_class, parent_id, workspace_id, path, depth) as (
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
      from public.people p
      join me on me.has_team and p.workspace_id = me.workspace_id
     where p.id = p_new_owner_id
       and public.can_see_person(p.id)
    union all
    select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from dst_walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  dst_team as (
    select w.id, w.workspace_id
      from dst_walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1
  ),
  dst_up (id, sponsor_id, workspace_id, path, depth) as (
    select d.id, p.sponsor_id, d.workspace_id, array[d.id], 0
      from dst_team d
      join public.people p on p.id = d.id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id, u.depth + 1
      from dst_up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and p.biz_class in ('apprentice', 'ibo')
       and not (p.id = any(u.path))
  ),
  matched_root as (
    select min(u.depth) as root_depth
      from dst_up u
      join me on me.workspace_id = u.workspace_id
     where u.id = me.person_id
        or exists (
          select 1 from public.deputies d
          join public.members l
            on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
           where d.deputy_id = me.person_id
             and d.workspace_id = me.workspace_id
             and d.leader_id = u.id
        )
  ),
  dst_anc (id, workspace_id) as (
    select w.id, w.workspace_id
      from dst_walk w
     where w.biz_class in ('contact', 'prospect', 'customer')
    union
    select u.id, u.workspace_id
      from dst_up u
      cross join matched_root mr
     where mr.root_depth is not null
       and u.depth <= mr.root_depth
  ),
  needs as (
    select t.id,
           (
             p_new_biz_class = 'prospect'
             or exists (
               select 1 from subtree st
                where (st.depth >= 1 and st.biz_class = 'prospect')
                   or st.archived_at is not null
             )
             or exists (
               select 1 from public.pipeline_cards pc
                where pc.workspace_id = t.workspace_id
                  and pc.person_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.pipeline_moves pm
                where pm.workspace_id = t.workspace_id
                  and pm.person_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.card_tasks ct
                where ct.workspace_id = t.workspace_id
                  and ct.person_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.card_notes cn
                where cn.workspace_id = t.workspace_id
                  and cn.person_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.pipeline_step_cancellations sc
                where sc.workspace_id = t.workspace_id
                  and sc.board = 'recruiting'
                  and sc.card_id in (select st.id from subtree st)
             )
           ) as need_recruiting,
           (
             p_new_biz_class in ('contact', 'customer')
             or t.biz_class in ('apprentice', 'ibo')
             or exists (
               select 1 from subtree st
                where (st.depth >= 1 and st.biz_class in ('contact', 'customer'))
                   or st.archived_at is not null
                   or st.ditto_since is not null
                   or coalesce(st.monthly_volume, 0) <> 0
             )
             or exists (
               select 1 from public.customer_cards cc
                where cc.workspace_id = t.workspace_id
                  and cc.entry_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.customer_moves cm
                where cm.workspace_id = t.workspace_id
                  and cm.entry_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.card_tasks ct
                where ct.workspace_id = t.workspace_id
                  and ct.entry_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.card_notes cn
                where cn.workspace_id = t.workspace_id
                  and cn.entry_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.pipeline_step_cancellations sc
                where sc.workspace_id = t.workspace_id
                  and sc.board = 'customer'
                  and sc.card_id in (select st.id from subtree st)
             )
             or exists (
               select 1 from public.sales s
                where s.workspace_id = t.workspace_id
                  and (s.customer_id in (select st.id from subtree st)
                       or s.person_id in (select st.id from subtree st))
             )
           ) as need_contacts,
           exists (
             select 1 from public.sales s
              where s.workspace_id = t.workspace_id
                and (s.customer_id in (select st.id from subtree st)
                     or s.person_id in (select st.id from subtree st))
           ) as need_sales
      from target t
  )
  select exists (
    select 1
      from needs n
      cross join me
      cross join matched_root mr
     where not exists (
       select 1
         from subtree st
         join public.upline_privacy u
           on u.person_id = st.id and u.workspace_id = st.workspace_id
        where st.id <> me.person_id
          and (
            coalesce(u.contacts_access, 'edit') <> 'edit'
            or coalesce(u.recruiting_access, 'edit') <> 'edit'
            or coalesce(u.sales_access, 'detailed') <> 'detailed'
          )
     )
       and not exists (
         select 1
           from subtree st
           join public.sales s
             on s.workspace_id = st.workspace_id
            and s.customer_id = st.id
          where s.person_id is not null
            and s.person_id <> me.person_id
            and not (
              public.sales_can_write_customer(s.person_id)
              and public.upline_sales_access(s.person_id) = 'detailed'
              and (
                s.person_id = s.customer_id
                or public.upline_contacts_access(s.person_id) = 'edit'
              )
            )
       )
       and not exists (
         select 1
           from subtree st
           join public.sales s
             on s.workspace_id = st.workspace_id
            and s.person_id = st.id
            and s.customer_id is distinct from st.id
          where not (
            public.sales_can_write_customer(s.customer_id)
            and public.sales_pre_reg_access(s.customer_id, true)
          )
       )
       and not exists (
         select 1
           from sub_seeds s
           left join sub_roots r on r.seed_id = s.seed_id
          where (s.is_strict and r.root_depth is null)
             or (
               r.root_depth is not null
               and exists (
                 select 1
                   from sub_walk w
                   join public.upline_privacy u
                     on u.person_id = w.id and u.workspace_id = w.workspace_id
                  where w.seed_id = s.seed_id
                    and w.depth <= r.root_depth
                    and w.id <> me.person_id
                    and (
                      coalesce(u.contacts_access, 'edit') <> 'edit'
                      or coalesce(u.recruiting_access, 'edit') <> 'edit'
                      or coalesce(u.sales_access, 'detailed') <> 'detailed'
                    )
               )
             )
       )
       and (
         p_new_owner_id = me.person_id
         or (
           mr.root_depth is not null
           and (
             not n.need_recruiting
             or not exists (
               select 1
                 from dst_anc a
                 join public.upline_privacy u
                   on u.person_id = a.id and u.workspace_id = a.workspace_id
                where a.id <> me.person_id
                  and coalesce(u.recruiting_access, 'edit') <> 'edit'
             )
           )
           and (
             not n.need_contacts
             or not exists (
               select 1
                 from dst_anc a
                 join public.upline_privacy u
                   on u.person_id = a.id and u.workspace_id = a.workspace_id
                where a.id <> me.person_id
                  and coalesce(u.contacts_access, 'edit') <> 'edit'
             )
           )
           and (
             not n.need_sales
             or not exists (
               select 1
                 from dst_anc a
                 join public.upline_privacy u
                   on u.person_id = a.id and u.workspace_id = a.workspace_id
                where a.id <> me.person_id
                  and coalesce(u.sales_access, 'detailed') <> 'detailed'
             )
           )
         )
       )
  )
$$;

-- upline_privacy RLS
alter table public.upline_privacy enable row level security;

create policy "read own and downline upline privacy" on public.upline_privacy
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      person_id = (select public.current_person_id())
      or person_id in (select public.visible_team_ids())
    )
  );

create policy "set own upline privacy" on public.upline_privacy
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and person_id = (select public.current_person_id())
    and not (select public.is_candidate())
  );

create policy "update own upline privacy" on public.upline_privacy
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id = (select public.current_person_id())
    and not (select public.is_candidate())
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and person_id = (select public.current_person_id())
    and not (select public.is_candidate())
  );

create policy "reset own upline privacy" on public.upline_privacy
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id = (select public.current_person_id())
  );

revoke all on table public.upline_privacy from public, anon, authenticated;
grant select, insert, update, delete on table public.upline_privacy to authenticated;

-- Update people_guard for unified Contacts & upline edit privacy.
create or replace function public.people_guard() returns trigger
language plpgsql set search_path = ''
as $$
declare
  v_me text;
  v_owner text;
  v_new_owner text;
begin
  if tg_op = 'UPDATE' then
    new.last_updated_at := now();
  end if;

  -- Returning an apprentice/IBO to Contacts sets their owner & clears pipeline_stage.
  if tg_op = 'UPDATE'
     and old.biz_class in ('apprentice', 'ibo')
     and new.biz_class in ('contact', 'prospect', 'customer') then
    v_owner := coalesce(new.owner_id, new.sponsor_id, old.sponsor_id, public.current_person_id());
    new.owner_id := v_owner;
    new.sponsor_id := v_owner;
    if new.biz_class = 'contact' then
      new.pipeline_stage := null;
    end if;
  elsif new.biz_class in ('contact', 'prospect', 'customer') then
    if tg_op = 'UPDATE'
       and new.owner_id is distinct from old.owner_id
       and new.sponsor_id is not distinct from old.sponsor_id then
      new.sponsor_id := new.owner_id;
    elsif tg_op = 'UPDATE'
       and new.sponsor_id is distinct from old.sponsor_id
       and new.owner_id is not distinct from old.owner_id then
      new.owner_id := new.sponsor_id;
    else
      v_owner := coalesce(new.owner_id, new.sponsor_id);
      if v_owner is not null then
        new.owner_id := v_owner;
        new.sponsor_id := v_owner;
      end if;
    end if;
  else
    new.owner_id := null;
  end if;

  -- Promoting a Contact to Team automatically unarchives them.
  -- Do NOT clear archived_at when old.biz_class is already apprentice/ibo (or on team INSERT),
  -- so people_archived_contact_only strictly raises 23514 if anyone tries to archive a team member.
  if tg_op = 'UPDATE'
     and old.biz_class in ('contact', 'prospect', 'customer')
     and new.biz_class in ('apprentice', 'ibo') then
    new.archived_at := null;
    new.archived_by := null;
  end if;
  -- Auto-clear archived_by ONLY on restore (old was archived, new is unarchived, and caller did not
  -- pass a different archived_by), so explicit invalid (archived_at=null, archived_by='x') still
  -- fails people_archived_pair (23514).
  if tg_op = 'UPDATE'
     and old.archived_at is not null
     and new.archived_at is null
     and new.archived_by is not distinct from old.archived_by then
    new.archived_by := null;
  end if;

  if not public.is_client_write() then
    return new;
  end if;
  v_me := public.current_person_id();

  if btrim(coalesce(new.name, '')) = '' then
    raise exception 'A name is required' using errcode = '23514';
  end if;

  if tg_op = 'INSERT' and public.is_candidate() then
    raise exception 'Candidates cannot add people' using errcode = '42501';
  end if;

  if tg_op = 'INSERT' then
    new.added_by := v_me;
  end if;

  if tg_op = 'INSERT' and new.id = v_me and new.archived_at is not null then
    raise exception 'You cannot archive yourself' using errcode = '42501';
  end if;

  if tg_op = 'INSERT' and new.biz_class in ('contact', 'prospect', 'customer') then
    v_owner := coalesce(new.owner_id, new.sponsor_id, v_me);
    new.owner_id := v_owner;
    new.sponsor_id := v_owner;
    if v_owner <> v_me then
      if new.biz_class = 'prospect' and new.id <> v_me then
        if public.upline_recruiting_access(v_owner) <> 'edit'
           or exists (
             with recursive anc (id, biz_class, parent_id, path) as (
               select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), array[p.id]
                 from public.people p
                where p.id = v_owner and p.workspace_id = new.workspace_id
               union all
               select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), a.path || p.id
                 from anc a
                 join public.people p on p.id = a.parent_id and p.workspace_id = new.workspace_id
                where a.biz_class in ('contact', 'prospect', 'customer')
                  and a.parent_id is not null
                  and not (p.id = any(a.path))
             )
             select 1
               from anc a
              where a.id <> v_me
                and public.upline_recruiting_access(a.id) <> 'edit'
           ) then
          raise exception 'Recruiting pipeline for this person is view-only or private'
            using errcode = '42501';
        end if;
      end if;
      if public.can_see_person(v_owner)
         and exists (
           select 1 from public.people s
            where s.id = v_owner
              and s.workspace_id = new.workspace_id
              and s.biz_class not in ('apprentice', 'ibo')
         ) then
        raise exception 'A sponsor must be an apprentice or IBO' using errcode = '23514';
      end if;
      if not public.can_edit_contact(v_owner, new.id, new.biz_class) then
        raise exception 'This person''s contacts are view-only or private' using errcode = '42501';
      end if;
      if new.biz_class = 'prospect'
         and new.id <> v_me
         and (new.ditto_since is not null or coalesce(new.monthly_volume, 0) <> 0) then
        if public.upline_contacts_access(v_owner) <> 'edit'
           or exists (
             with recursive t1_up (id, sponsor_id, path, depth) as (
               select p.id, p.sponsor_id, array[p.id], 0
                 from public.people p
                where p.id = v_owner
                  and p.workspace_id = new.workspace_id
               union all
               select p.id, p.sponsor_id, u.path || p.id, u.depth + 1
                 from t1_up u
                 join public.people p
                   on p.id = u.sponsor_id
                  and p.workspace_id = new.workspace_id
                where u.sponsor_id is not null
                  and p.biz_class in ('apprentice', 'ibo')
                  and not (p.id = any(u.path))
             ),
             matched as (
               select min(u.depth) as root_depth
                 from t1_up u
                where u.id = v_me
                   or exists (
                     select 1 from public.deputies d
                     join public.members l
                       on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                      where d.deputy_id = v_me
                        and d.workspace_id = new.workspace_id
                        and d.leader_id = u.id
                   )
             )
             select 1
               from t1_up u
               cross join matched m
              where m.root_depth is null
                 or (
                   u.depth <= m.root_depth
                   and u.id <> v_me
                   and public.upline_contacts_access(u.id) <> 'edit'
                 )
           ) then
          raise exception 'This person''s contacts are view-only or private'
            using errcode = '42501';
        end if;
      end if;
      if new.archived_at is not null and new.id <> v_me then
        if public.upline_contacts_access(v_owner) <> 'edit'
           or public.upline_recruiting_access(v_owner) <> 'edit'
           or exists (
             with recursive t1_up (id, sponsor_id, path, depth) as (
               select p.id, p.sponsor_id, array[p.id], 0
                 from public.people p
                where p.id = v_owner
                  and p.workspace_id = new.workspace_id
               union all
               select p.id, p.sponsor_id, u.path || p.id, u.depth + 1
                 from t1_up u
                 join public.people p
                   on p.id = u.sponsor_id
                  and p.workspace_id = new.workspace_id
                where u.sponsor_id is not null
                  and p.biz_class in ('apprentice', 'ibo')
                  and not (p.id = any(u.path))
             ),
             matched as (
               select min(u.depth) as root_depth
                 from t1_up u
                where u.id = v_me
                   or exists (
                     select 1 from public.deputies d
                     join public.members l
                       on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                      where d.deputy_id = v_me
                        and d.workspace_id = new.workspace_id
                        and d.leader_id = u.id
                   )
             )
             select 1
               from t1_up u
               cross join matched m
              where m.root_depth is null
                 or (
                   u.depth <= m.root_depth
                   and u.id <> v_me
                   and (
                     public.upline_contacts_access(u.id) <> 'edit'
                     or public.upline_recruiting_access(u.id) <> 'edit'
                   )
                 )
           ) then
          raise exception 'Cannot add an archived contact while upline privacy restrictions are active'
            using errcode = '42501';
        end if;
      end if;
    end if;
    if new.archived_at is not null then
      new.archived_by := v_me;
    end if;
  end if;

  if tg_op = 'UPDATE' then
    if new.id <> old.id or new.workspace_id <> old.workspace_id then
      raise exception 'id and workspace_id cannot change' using errcode = '42501';
    end if;
    -- added_by is immutable on client updates (zero cross-workspace/private FK existence oracle).
    new.added_by := old.added_by;
    if old.id = v_me
       and old.biz_class in ('apprentice', 'ibo')
       and new.biz_class in ('contact', 'prospect', 'customer') then
      raise exception 'You cannot demote yourself to a contact' using errcode = '42501';
    end if;
    if new.id = v_me and not public.is_leader()
       and (new.biz_class is distinct from old.biz_class
            or new.sponsor_id is distinct from old.sponsor_id
            or new.owner_id is distinct from old.owner_id) then
      raise exception 'You cannot change your own stage or sponsor' using errcode = '42501';
    end if;
    if public.is_candidate()
       and (new.archived_at is distinct from old.archived_at
            or new.archived_by is distinct from old.archived_by) then
      raise exception 'Candidates cannot archive or restore contacts' using errcode = '42501';
    end if;
    if new.id = v_me and new.archived_at is not null then
      raise exception 'You cannot archive yourself' using errcode = '42501';
    end if;
    if old.biz_class in ('contact', 'prospect', 'customer') then
      v_owner := coalesce(old.owner_id, old.sponsor_id);
      if v_owner is not null and v_owner <> v_me and old.id <> v_me
         and not public.can_edit_contact(v_owner, old.id, old.biz_class) then
        raise exception 'This person''s contacts are view-only or private' using errcode = '42501';
      end if;
      -- Toggling a downline Contact onto or off the recruiting track ('prospect') requires
      -- recruiting edit access across every ancestor hop (blocks reverse-asymmetry write bypass).
      if new.biz_class in ('contact', 'prospect', 'customer')
         and v_owner is not null and v_owner <> v_me and old.id <> v_me
         and (old.biz_class = 'prospect') is distinct from (new.biz_class = 'prospect')
         and not public.board_card_access('recruiting', old.id, true) then
        raise exception 'Recruiting pipeline for this person is view-only or private'
          using errcode = '42501';
      end if;
      -- Toggling a downline Contact onto or off the customer/contact track ('customer'/'contact')
      -- or editing customer-specific fields (ditto_since, monthly_volume) requires customer edit
      -- access across every ancestor hop (blocks forward-asymmetry customer injection & wipe).
      if new.biz_class in ('contact', 'prospect', 'customer')
         and v_owner is not null and v_owner <> v_me and old.id <> v_me
         and (
           (old.biz_class = 'customer') is distinct from (new.biz_class = 'customer')
           or (old.biz_class = 'contact') is distinct from (new.biz_class = 'contact')
           or new.ditto_since is distinct from old.ditto_since
           or new.monthly_volume is distinct from old.monthly_volume
         )
         and not public.board_card_access('customer', old.id, true) then
        raise exception 'This person''s contacts are view-only or private'
          using errcode = '42501';
      end if;
      -- Archiving or restoring a downline Contact hides/unhides it across BOTH active Contacts &
      -- Recruiting pipelines: require BOTH customer AND recruiting edit access unconditionally
      -- (zero existence oracle on hidden customer_cards/pipeline_cards; matches can_delete_contact()).
      if new.biz_class in ('contact', 'prospect', 'customer')
         and v_owner is not null and v_owner <> v_me and old.id <> v_me
         and new.archived_at is distinct from old.archived_at then
        if not public.board_card_access('customer', old.id, true) then
          raise exception 'This person''s contacts are view-only or private'
            using errcode = '42501';
        end if;
        if not public.board_card_access('recruiting', old.id, true) then
          raise exception 'Recruiting pipeline for this person is view-only or private'
            using errcode = '42501';
        end if;
      end if;
      -- Transferring ownership of a downline Contact requires full edit/detailed access across
      -- all tracks on every ancestor hop (zero existence oracle on hidden cards or sales).
      if new.biz_class in ('contact', 'prospect', 'customer')
         and v_owner is not null and v_owner <> v_me and old.id <> v_me
         and coalesce(new.owner_id, new.sponsor_id) is distinct from v_owner
         and not (
           public.board_card_access('customer', old.id, true)
           and public.board_card_access('recruiting', old.id, true)
           and public.sales_customer_access(old.id, true)
         ) then
        raise exception 'Cannot transfer a contact while any upline privacy restriction is active'
          using errcode = '42501';
      end if;
      -- Direct client promotion of a downline Contact to Team requires full all-track access
      -- (zero existence oracle; legitimate recruiting registration under contacts=private uses
      -- SECURITY DEFINER move_pipeline_card(person_id, 'registered')). Re-sponsoring during
      -- direct promotion also enforces subtree privacy, sales, and provenance via
      -- can_assign_contact_owner().
      if new.biz_class in ('apprentice', 'ibo') and v_owner is not null then
        if not public.board_card_access('recruiting', old.id, true) then
          raise exception 'Recruiting pipeline for this person is view-only or private'
            using errcode = '42501';
        end if;
        if v_owner <> v_me
           and not (
             public.board_card_access('customer', old.id, true)
             and public.sales_customer_access(old.id, true)
           ) then
          raise exception 'Cannot directly promote a contact while upline privacy restrictions are active'
            using errcode = '42501';
        end if;
        if new.sponsor_id is distinct from v_owner
           and not public.can_assign_contact_owner(old.id, old.biz_class, v_me) then
          raise exception 'Cannot reassign sponsor or ownership while upline privacy restrictions are active'
            using errcode = '42501';
        end if;
      end if;
      if new.biz_class in ('apprentice', 'ibo') and old.id <> v_me
         and (
           public.upline_sales_access(old.id) <> 'detailed'
           or public.upline_contacts_access(old.id) <> 'edit'
         ) then
        raise exception 'Cannot directly promote a contact while upline privacy restrictions are active'
          using errcode = '42501';
      end if;
    elsif old.biz_class in ('apprentice', 'ibo') then
      -- Block Tier-1 returning to Contacts (including demote-to-self owner_id = v_me) whenever
      -- can_delete_team_member(old.id) is false (enforces target/ancestor privacy, all move
      -- owners via move_owners_all_editable(old.id), AND historical/cross-seller sales protection).
      if old.id <> v_me
         and new.biz_class in ('contact', 'prospect', 'customer')
         and not public.can_delete_team_member(old.id) then
        raise exception 'Cannot reassign sponsor or ownership while upline privacy restrictions are active'
          using errcode = '42501';
      end if;
      -- Block Tier-1 customer-track mutations (ditto_since, monthly_volume) while target, any
      -- Tier-1 ancestor up to caller/effective leader, or any provenance owner has an active
      -- upline_privacy restriction (closes register -> mutate/wipe -> undo bypass under privacy).
      if old.id <> v_me
         and (new.ditto_since is distinct from old.ditto_since
              or new.monthly_volume is distinct from old.monthly_volume)
         and not public.move_owners_all_editable(old.id) then
        raise exception 'This person''s contacts are view-only or private'
          using errcode = '42501';
      end if;
      -- Block Tier-1 sponsor reassignment (including detaching to NULL) whenever
      -- can_delete_team_member(old.id) is false (subsumes move_owners_all_editable(old.id) AND
      -- enforces Contact subtree privacy/provenance and sales protection on 2-step promotion).
      if old.id <> v_me
         and new.biz_class in ('apprentice', 'ibo')
         and new.sponsor_id is distinct from old.sponsor_id
         and not public.can_delete_team_member(old.id) then
        raise exception 'Cannot reassign sponsor or ownership while upline privacy restrictions are active'
          using errcode = '42501';
      end if;
    end if;
    -- Validate destination owner privacy on any Contact re-ownership (including to self) or Tier-1
    -- demotion (closes reverse-asymmetry recruiting injection, forward-asymmetry customer/ditto_since/
    -- monthly_volume injection, pre-archived transfer, 1-step transfer+archive, & demote+archive).
    if new.biz_class in ('contact', 'prospect', 'customer') then
      v_new_owner := coalesce(new.owner_id, new.sponsor_id);
      if v_new_owner is not null
         and (
           old.biz_class in ('apprentice', 'ibo')
           or v_new_owner is distinct from coalesce(old.owner_id, old.sponsor_id)
         )
         and (
           not public.can_assign_contact_owner(old.id, new.biz_class, v_new_owner)
           or (
             new.archived_at is not null
             and not (
               public.can_assign_contact_owner(old.id, 'contact', v_new_owner)
               and public.can_assign_contact_owner(old.id, 'prospect', v_new_owner)
             )
           )
           or (
             (new.ditto_since is not null or coalesce(new.monthly_volume, 0) <> 0)
             and not public.can_assign_contact_owner(old.id, 'contact', v_new_owner)
           )
         ) then
        raise exception 'Cannot assign contact to an owner with active upline privacy restrictions'
          using errcode = '42501';
      end if;
    end if;
    if new.archived_at is not null and new.biz_class in ('contact', 'prospect', 'customer') then
      if old.archived_at is null then
        new.archived_by := v_me;
      else
        new.archived_by := old.archived_by;
      end if;
    end if;
  end if;

  if tg_op = 'INSERT'
     or new.sponsor_id is distinct from old.sponsor_id
     or (old.biz_class in ('contact', 'prospect', 'customer')
         and new.biz_class in ('apprentice', 'ibo')) then
    if new.sponsor_id is null then
      if not public.is_leader() and new.biz_class not in ('contact', 'prospect', 'customer') then
        raise exception 'Only leaders can add someone without a sponsor' using errcode = '42501';
      end if;
    else
      if not public.can_see_person(new.sponsor_id) then
        raise exception 'Sponsor not found' using errcode = '42501';
      end if;
      if not exists (
        select 1 from public.people s
         where s.id = new.sponsor_id
           and s.workspace_id = new.workspace_id
           and s.biz_class in ('apprentice', 'ibo')
      ) then
        raise exception 'A sponsor must be an apprentice or IBO' using errcode = '23514';
      end if;
      if tg_op = 'UPDATE' and new.sponsor_id in (select public.downline_ids(new.id)) then
        raise exception 'Someone cannot be sponsored by their own downline' using errcode = '23514';
      end if;
    end if;
  end if;

  if new.owner_id is not null and (tg_op = 'INSERT' or new.owner_id is distinct from old.owner_id) then
    if not public.can_see_person(new.owner_id) then
      raise exception 'Owner not found' using errcode = '42501';
    end if;
    if not exists (
      select 1 from public.people o
       where o.id = new.owner_id
         and o.workspace_id = new.workspace_id
         and o.biz_class in ('apprentice', 'ibo')
    ) then
      raise exception 'A contact belongs to an apprentice or IBO' using errcode = '23514';
    end if;
  end if;

  return new;
end;
$$;

-- Reparent direct Tier-1 downline and re-attribute personal/seller sales to v_heir when a
-- team member returns to Contacts (both direct UPDATE and registration undo via
-- pipeline_moves_after_delete) so no team subtree, PV, or pre-registration sales privacy shield
-- is lost.
create or replace function public.people_after_demote() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_start text;
  v_heir text;
  v_heir_name text;
  v_actor text := public.current_person_id();
  v_actor_name text;
  r record;
begin
  v_start := coalesce(
    old.sponsor_id,
    case when new.sponsor_id is not null and new.sponsor_id <> old.id then new.sponsor_id else null end
  );
  if v_start is not null then
    with recursive walk (id, biz_class, parent_id, path, depth) as (
      select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), array[old.id, p.id], 0
        from public.people p
       where p.id = v_start
         and p.workspace_id = old.workspace_id
         and p.id <> old.id
      union all
      select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), w.path || p.id, w.depth + 1
        from walk w
        join public.people p on p.id = w.parent_id and p.workspace_id = old.workspace_id
       where w.biz_class in ('contact', 'prospect', 'customer')
         and w.parent_id is not null
         and not (p.id = any(w.path))
    )
    select w.id into v_heir
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1;
  end if;

  if v_heir is not null then
    select p.name into v_heir_name
      from public.people p
     where p.id = v_heir and p.workspace_id = old.workspace_id;
  end if;
  select coalesce((select p.name from public.people p where p.id = v_actor), 'System') into v_actor_name;

  for r in
    update public.people p
       set sponsor_id = case when v_heir is not null and p.id <> v_heir then v_heir else null end
     where p.workspace_id = old.workspace_id
       and p.biz_class in ('apprentice', 'ibo')
       and p.sponsor_id = old.id
    returning p.id
  loop
    insert into public.activity (workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary)
    values (old.workspace_id, v_actor_name, v_actor, 'person', r.id, r.id, 'updated',
            case when v_heir_name is not null
                 then format('Moved under %s (%s left the team)', v_heir_name, old.name)
                 else format('Sponsor %s left the team', old.name) end);
  end loop;

  -- Maintain the Contact-seller attribution invariant (matching sales_attribute() and the
  -- migration backfill): once a team member returns to Contacts, any sales attributed to
  -- them (person_id = old.id) belong to their governing Tier-1 upline (v_heir).
  if v_heir is not null then
    update public.sales s
       set person_id = v_heir
     where s.workspace_id = old.workspace_id
       and s.person_id = old.id;
  end if;

  return new;
end;
$$;

drop trigger if exists people_after_demote on public.people;
create trigger people_after_demote
  after update of biz_class on public.people
  for each row
  when (old.biz_class in ('apprentice', 'ibo')
        and new.biz_class in ('contact', 'prospect', 'customer'))
  execute function public.people_after_demote();

create or replace function public.people_before_delete() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_heir text;
  v_heir_name text;
  v_actor text := public.current_person_id();
  v_actor_name text;
  r record;
begin
  if old.biz_class in ('apprentice', 'ibo') then
    v_heir := old.sponsor_id;
  else
    with recursive walk (id, biz_class, parent_id, path, depth) as (
      select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), array[old.id, p.id], 0
        from public.people p
       where p.id = coalesce(old.owner_id, old.sponsor_id)
         and p.workspace_id = old.workspace_id
         and p.id <> old.id
      union all
      select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), w.path || p.id, w.depth + 1
        from walk w
        join public.people p on p.id = w.parent_id and p.workspace_id = old.workspace_id
       where w.biz_class in ('contact', 'prospect', 'customer')
         and w.parent_id is not null
         and not (p.id = any(w.path))
    )
    select w.id into v_heir
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.depth
     limit 1;
  end if;

  if v_heir is not null then
    select p.name into v_heir_name
      from public.people p
     where p.id = v_heir and p.workspace_id = old.workspace_id;
  end if;
  select coalesce((select p.name from public.people p where p.id = v_actor), 'System') into v_actor_name;

  for r in
    update public.people p
       set sponsor_id = case when v_heir is not null and p.id <> v_heir then v_heir else null end,
           owner_id = case
             when p.biz_class in ('contact', 'prospect', 'customer')
             then case when v_heir is not null and p.id <> v_heir then v_heir else null end
             else p.owner_id
           end
     where p.workspace_id = old.workspace_id
       and (
         (p.biz_class in ('apprentice', 'ibo') and p.sponsor_id = old.id)
         or (p.biz_class in ('contact', 'prospect', 'customer') and coalesce(p.owner_id, p.sponsor_id) = old.id)
       )
    returning p.id, p.biz_class
  loop
    if r.biz_class <> 'customer' then
      insert into public.activity (workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary)
      values (old.workspace_id, v_actor_name, v_actor, 'person', r.id, r.id, 'updated',
              case when v_heir_name is not null
                   then format('Moved under %s (%s was removed)', v_heir_name, old.name)
                   else format('Sponsor %s was removed', old.name) end);
    end if;
  end loop;

  if old.biz_class in ('apprentice', 'ibo') and v_heir is not null then
    update public.shared_costs c
       set owner_id = v_heir
     where c.workspace_id = old.workspace_id
       and c.owner_id = old.id;
  end if;

  insert into public.activity (workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary)
  values (old.workspace_id, v_actor_name, v_actor, 'person', old.id, old.id, 'deleted', format('Removed %s', old.name));
  return old;
end;
$$;

create or replace function public.sales_attribute() returns trigger
language plpgsql set search_path = ''
as $$
declare
  v_seller text;
begin
  select case
           when c.biz_class in ('contact', 'prospect', 'customer')
           then coalesce(public.contact_team_owner(c.id), c.owner_id, c.sponsor_id)
           else c.id
         end
    into v_seller
    from public.people c
   where c.id = new.customer_id;
  if not found then
    return new;
  end if;
  if new.person_id is null then
    new.person_id := v_seller;
  elsif public.is_client_write() and new.person_id is distinct from v_seller then
    raise exception 'A sale counts toward the contact''s owner, or the buyer for a personal order'
      using errcode = '23514';
  end if;
  return new;
end $$;

-- One-time idempotent backfill: resolve any pre-existing Contact-attributed sales rows
-- (e.g. legacy candidate-attributed sales where person_id is contact/prospect/customer)
-- to their governing Tier-1 team owner (apprentice/ibo) in the same workspace.
with recursive walk (sale_id, cur_id, biz_class, parent_id, workspace_id, path, depth) as (
  select s.id, p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
    from public.sales s
    join public.people p on p.id = s.person_id and p.workspace_id = s.workspace_id
   where s.person_id is not null
     and p.biz_class in ('contact', 'prospect', 'customer')
  union all
  select w.sale_id, p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
    from walk w
    join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
   where w.biz_class in ('contact', 'prospect', 'customer')
     and w.parent_id is not null
     and not (p.id = any(w.path))
),
resolved as (
  select distinct on (w.sale_id) w.sale_id, w.cur_id as team_person_id
    from walk w
   where w.biz_class in ('apprentice', 'ibo')
   order by w.sale_id, w.depth
)
update public.sales s
   set person_id = r.team_person_id
  from resolved r
 where s.id = r.sale_id
   and s.person_id is distinct from r.team_person_id;

-- Update people RLS using EXACT existing policy names.
drop policy if exists "add people to your team" on public.people;
drop policy if exists "add people to your downline" on public.people;
create policy "add people to your team" on public.people
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and (
      (biz_class in ('contact', 'prospect', 'customer')
       and coalesce(owner_id, sponsor_id) in (select public.visible_team_ids())
       and public.can_edit_contact(coalesce(owner_id, sponsor_id), id, biz_class))
      or (biz_class in ('apprentice', 'ibo')
          and (sponsor_id in (select public.visible_team_ids())
               or (sponsor_id is null and (select public.acts_as_leader()))))
    )
  );

drop policy if exists "edit visible people" on public.people;
create policy "edit visible people" on public.people
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and id in (select public.visible_person_ids())
    and (
      biz_class in ('apprentice', 'ibo')
      or id = (select public.current_person_id())
      or public.can_edit_contact(coalesce(owner_id, sponsor_id), id, biz_class)
    )
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and (
      biz_class in ('apprentice', 'ibo')
      or id = (select public.current_person_id())
      or public.can_edit_contact(coalesce(owner_id, sponsor_id), id, biz_class)
    )
  );

drop policy if exists "remove visible people" on public.people;
drop policy if exists "delete visible people except yourself" on public.people;
create policy "remove visible people" on public.people
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and id in (select public.visible_person_ids())
    and id <> (select public.current_person_id())
    and not (select public.is_candidate())
    and (
      (biz_class in ('apprentice', 'ibo') and public.can_delete_team_member(id))
      or public.can_delete_contact(coalesce(owner_id, sponsor_id), id)
    )
  );

-- Enforce upline_privacy edit rights on check-ins (public.contacts) & missed_event_notes.
drop policy if exists "log contacts with visible people" on public.contacts;
create policy "log contacts with visible people" on public.contacts
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.can_edit_person_contact(person_id)
    and (by_id = (select public.current_person_id())
         or by_id in (select public.visible_person_ids()))
  );

drop policy if exists "edit contacts with visible people" on public.contacts;
create policy "edit contacts with visible people" on public.contacts
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.can_edit_person_contact(person_id)
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.can_edit_person_contact(person_id)
    and (
      by_id is null
      or by_id = (select public.current_person_id())
      or by_id in (select public.visible_person_ids())
    )
  );

drop policy if exists "delete contacts with visible people" on public.contacts;
create policy "delete contacts with visible people" on public.contacts
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.can_edit_person_contact(person_id)
  );

drop policy if exists "uplines note a missed event" on public.missed_event_notes;
create policy "uplines note a missed event" on public.missed_event_notes
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and (public.is_upline_of(person_id) or public.is_customer_upline(person_id))
    and public.can_edit_person_contact(person_id)
  );

-- Enforce upline_privacy read/write rights on activity, CRM child tables, and invites.
drop policy if exists "read activity" on public.activity;
create policy "read activity" on public.activity
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (related_person_id is null or related_person_id in (select public.visible_person_ids()))
    and (
      not (
        coalesce(meta ->> 'board', '') in ('recruiting', 'customer')
        or coalesce(meta ? 'cancellationId', false)
        or id like 'stepcancel-%'
      )
      or (
        related_person_id is not null
        and (
          coalesce(meta ->> 'board', '') not in ('recruiting', 'customer')
          or public.board_card_access(meta ->> 'board', related_person_id, false)
        )
        and (
          not coalesce(meta ? 'cancellationId', false)
          or public.board_move_visible('cancellation', meta ->> 'cancellationId')
        )
        and (
          id not like 'stepcancel-%'
          or public.board_move_visible('cancellation', substring(id from 12))
        )
      )
    )
  );

drop policy if exists "log activity" on public.activity;
create policy "log activity" on public.activity
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and (actor_id is null or actor_id = (select public.current_person_id()))
    and id not like 'stepcancel-%'
    and not coalesce(meta ? 'cancellationId', false)
    and (
      related_person_id is null
      or related_person_id = (select public.current_person_id())
      or public.can_edit_person_contact(related_person_id)
    )
    and (
      coalesce(meta ->> 'board', '') not in ('recruiting', 'customer')
      or (related_person_id is not null and public.board_card_access(meta ->> 'board', related_person_id, true))
    )
  );

drop policy if exists "attendance of visible people" on public.attendances;
create policy "read attendance of visible people" on public.attendances
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id in (select public.visible_person_ids())
  );
create policy "log attendance of visible people" on public.attendances
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
    and public.event_workspace(event_id) = workspace_id
    and (helper_id is null or public.person_workspace(helper_id) = workspace_id)
  );
create policy "edit attendance of visible people" on public.attendances
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
    and public.event_workspace(event_id) = workspace_id
    and (helper_id is null or public.person_workspace(helper_id) = workspace_id)
  );
create policy "delete attendance of visible people" on public.attendances
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );

drop policy if exists "travel plans of visible people" on public.logistics;
create policy "read travel plans of visible people" on public.logistics
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id in (select public.visible_person_ids())
  );
create policy "log travel plans of visible people" on public.logistics
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
    and public.event_workspace(event_id) = workspace_id
  );
create policy "edit travel plans of visible people" on public.logistics
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
    and public.event_workspace(event_id) = workspace_id
  );
create policy "delete travel plans of visible people" on public.logistics
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );

drop policy if exists "learning of visible people" on public.learning;
create policy "read learning of visible people" on public.learning
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id in (select public.visible_person_ids())
  );
create policy "log learning of visible people" on public.learning
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );
create policy "edit learning of visible people" on public.learning
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );
create policy "delete learning of visible people" on public.learning
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );

drop policy if exists "learning goals of visible people" on public.learning_goals;
create policy "read learning goals of visible people" on public.learning_goals
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id in (select public.visible_person_ids())
  );
create policy "log learning goals of visible people" on public.learning_goals
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );
create policy "edit learning goals of visible people" on public.learning_goals
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );
create policy "delete learning goals of visible people" on public.learning_goals
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (person_id = (select public.current_person_id()) or public.can_edit_person_contact(person_id))
  );

drop policy if exists "uplines set a month's pv" on public.pv_overrides;
create policy "uplines set a month's pv" on public.pv_overrides
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  );
drop policy if exists "uplines change a month's pv" on public.pv_overrides;
create policy "uplines change a month's pv" on public.pv_overrides
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  );
drop policy if exists "uplines clear a month's pv" on public.pv_overrides;
create policy "uplines clear a month's pv" on public.pv_overrides
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  );

drop policy if exists "uplines mark milestones" on public.milestone_marks;
create policy "uplines mark milestones" on public.milestone_marks
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  );
drop policy if exists "uplines change marks" on public.milestone_marks;
create policy "uplines change marks" on public.milestone_marks
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  );
drop policy if exists "uplines remove marks" on public.milestone_marks;
create policy "uplines remove marks" on public.milestone_marks
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.is_upline_of(person_id)
    and public.can_edit_person_contact(person_id)
  );

drop policy if exists "the person and their uplines record history" on public.milestone_history;
create policy "the person and their uplines record history" on public.milestone_history
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and (
      person_id = (select public.current_person_id())
      or (public.is_upline_of(person_id) and public.can_edit_person_contact(person_id))
    )
  );
drop policy if exists "the person and their uplines update history" on public.milestone_history;
create policy "the person and their uplines update history" on public.milestone_history
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and (
      person_id = (select public.current_person_id())
      or (public.is_upline_of(person_id) and public.can_edit_person_contact(person_id))
    )
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and (
      person_id = (select public.current_person_id())
      or (public.is_upline_of(person_id) and public.can_edit_person_contact(person_id))
    )
  );

-- Shared event costs, overrides, and payments: preserve workspace-wide Tier-1 room-split access
-- and candidate self-access while hiding private Contacts and blocking view-only Contact writes.
drop policy if exists "read cost members" on public.shared_cost_members;
create policy "read cost members" on public.shared_cost_members
  for select to authenticated
  using (
    public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and (
      person_id = (select public.current_person_id())
      or person_id in (select public.visible_person_ids())
      or (
        public.can_own_list(person_id)
        and public.person_workspace(person_id) = (select public.current_workspace_id())
      )
    )
  );

drop policy if exists "opt in" on public.shared_cost_members;
create policy "opt in" on public.shared_cost_members
  for insert to authenticated
  with check (
    public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and (
      person_id = (select public.current_person_id())
      or (
        public.cost_owner(cost_id) = (select public.current_person_id())
        and public.can_edit_person_contact(person_id)
      )
    )
  );

drop policy if exists "opt out unless paid" on public.shared_cost_members;
create policy "opt out unless paid" on public.shared_cost_members
  for delete to authenticated
  using (
    public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and (
      person_id = (select public.current_person_id())
      or (
        public.cost_owner(cost_id) = (select public.current_person_id())
        and (
          public.can_edit_person_contact(person_id)
          or (
            public.can_own_list(person_id)
            and public.person_workspace(person_id) = (select public.current_workspace_id())
          )
        )
      )
    )
    and not public.has_paid(cost_id, person_id)
  );

drop policy if exists "read cost overrides" on public.cost_overrides;
create policy "read cost overrides" on public.cost_overrides
  for select to authenticated
  using (
    public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and (
      person_id = (select public.current_person_id())
      or person_id in (select public.visible_person_ids())
      or (
        public.can_own_list(person_id)
        and public.person_workspace(person_id) = (select public.current_workspace_id())
      )
    )
  );

drop policy if exists "organizer inserts overrides" on public.cost_overrides;
create policy "organizer inserts overrides" on public.cost_overrides
  for insert to authenticated
  with check (
    public.cost_owner(cost_id) = (select public.current_person_id())
    and public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and not public.has_paid(cost_id, person_id)
    and (
      person_id = (select public.current_person_id())
      or public.can_edit_person_contact(person_id)
      or (
        public.can_own_list(person_id)
        and public.person_workspace(person_id) = (select public.current_workspace_id())
      )
    )
  );

drop policy if exists "organizer updates overrides" on public.cost_overrides;
create policy "organizer updates overrides" on public.cost_overrides
  for update to authenticated
  using (
    public.cost_owner(cost_id) = (select public.current_person_id())
    and public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and not public.has_paid(cost_id, person_id)
    and (
      person_id = (select public.current_person_id())
      or public.can_edit_person_contact(person_id)
      or (
        public.can_own_list(person_id)
        and public.person_workspace(person_id) = (select public.current_workspace_id())
      )
    )
  )
  with check (
    public.cost_owner(cost_id) = (select public.current_person_id())
    and public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and not public.has_paid(cost_id, person_id)
    and (
      person_id = (select public.current_person_id())
      or public.can_edit_person_contact(person_id)
      or (
        public.can_own_list(person_id)
        and public.person_workspace(person_id) = (select public.current_workspace_id())
      )
    )
  );

drop policy if exists "organizer deletes overrides" on public.cost_overrides;
create policy "organizer deletes overrides" on public.cost_overrides
  for delete to authenticated
  using (
    public.cost_owner(cost_id) = (select public.current_person_id())
    and public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and not public.has_paid(cost_id, person_id)
    and (
      person_id = (select public.current_person_id())
      or public.can_edit_person_contact(person_id)
      or (
        public.can_own_list(person_id)
        and public.person_workspace(person_id) = (select public.current_workspace_id())
      )
    )
  );

drop policy if exists "read payments" on public.payments;
create policy "read payments" on public.payments
  for select to authenticated
  using (
    public.cost_workspace(cost_id) = (select public.current_workspace_id())
    and (
      person_id = (select public.current_person_id())
      or person_id in (select public.visible_person_ids())
      or (
        public.can_own_list(person_id)
        and public.person_workspace(person_id) = (select public.current_workspace_id())
      )
    )
  );

-- Harden person-bound invites & leader invite visibility against upline_privacy and 'contact' rows.
create or replace function public.can_invite_person(p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1
      from public.people p
     where p.id = p_person_id
       and p.workspace_id = public.current_workspace_id()
       and p.biz_class in ('prospect', 'apprentice', 'ibo')
       and p.archived_at is null
       and p.id <> public.current_person_id()
       and not public.is_candidate()
       and p.id in (select public.visible_person_ids())
       and (
         p.biz_class in ('apprentice', 'ibo')
         or public.board_card_access('recruiting', p.id, true)
       )
       and (
         public.acts_as_leader()
         or p.id in (select public.downline_ids(public.current_person_id()))
       )
       and not exists (
         select 1 from public.members m
          where m.person_id = p.id
            and m.workspace_id = p.workspace_id
            and m.user_id is not null
       )
  )
$$;

create or replace function public.invites_for_person() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_person public.people;
begin
  if new.person_id is null then
    return new;
  end if;
  select * into v_person from public.people p where p.id = new.person_id;
  if not found or v_person.workspace_id <> new.workspace_id then
    return new;
  end if;
  new.sponsor_person_id := v_person.sponsor_id;
  -- Leave stage unchanged for non-invitable 'contact'/'customer' rows so invites_stage_check
  -- never leaks a 23514 existence oracle ahead of RLS WITH CHECK (42501).
  new.stage := case when v_person.biz_class in ('contact', 'customer') then new.stage else v_person.biz_class end;
  new.name := v_person.name;
  new.email := btrim(new.email);
  delete from public.invites i where i.person_id = new.person_id and i.used_at is null;
  return new;
end $$;

-- Preview before signing in (anon may call this). For person-bound invites, is_valid also
-- requires the target to remain unarchived and invitable (prospect/apprentice/ibo).
create or replace function public.get_invite(p_token text)
returns table (
  workspace_id text,
  workspace_name text,
  sponsor_name text,
  stage text,
  name text,
  email text,
  expires_at timestamptz,
  is_valid boolean,
  for_person boolean
)
language sql stable security definer set search_path = ''
as $$
  select i.workspace_id, w.name, s.name, i.stage, i.name,
         case when i.person_id is null then i.email else public.mask_email(i.email) end,
         i.expires_at,
         i.used_at is null and i.expires_at > now()
           and (i.person_id is null
                or (exists (select 1 from public.people p
                            where p.id = i.person_id
                              and p.workspace_id = i.workspace_id
                              and p.archived_at is null
                              and p.biz_class in ('prospect', 'apprentice', 'ibo'))
                    and not exists (select 1 from public.members m
                                    where m.person_id = i.person_id
                                      and m.workspace_id = i.workspace_id
                                      and m.user_id is not null))),
         i.person_id is not null
  from public.invites i
  join public.workspaces w on w.id = i.workspace_id
  left join public.people s on s.id = i.sponsor_person_id
  where i.token = p_token
$$;

-- Reject archived and non-invitable Contacts in accept_invite() (defense-in-depth alongside
-- people_withdraw_invites).
create or replace function public.accept_invite(p_token text) returns text
language plpgsql security definer set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_inv public.invites;
  v_email text;
  v_meta jsonb;
  v_name text;
  v_today date;
  v_person text;
  v_confirmed timestamptz;
  v_target public.people;
begin
  if v_uid is null then
    raise exception 'Sign in before accepting an invite' using errcode = '28000';
  end if;

  select * into v_inv from public.invites i where i.token = p_token for update;
  if not found then
    raise exception 'Invite not found' using errcode = 'P0002';
  end if;
  if v_inv.used_at is not null then
    raise exception 'This invite has already been used' using errcode = '22023';
  end if;
  if v_inv.expires_at <= now() then
    raise exception 'This invite has expired' using errcode = '22023';
  end if;
  if exists (select 1 from public.members m where m.user_id = v_uid and m.workspace_id = v_inv.workspace_id) then
    raise exception 'You are already a member of this team' using errcode = '23505';
  end if;

  select u.email, u.raw_user_meta_data, u.email_confirmed_at
    into v_email, v_meta, v_confirmed from auth.users u where u.id = v_uid;

  if v_inv.person_id is not null then
    -- Sign in to the existing person.
    select * into v_target from public.people p
     where p.id = v_inv.person_id and p.workspace_id = v_inv.workspace_id for update;
    if not found or v_target.archived_at is not null
       or v_target.biz_class not in ('prospect', 'apprentice', 'ibo') then
      raise exception 'Person not found: they are no longer on the team' using errcode = 'P0002';
    end if;
    if exists (select 1 from public.members m
               where m.person_id = v_target.id and m.workspace_id = v_target.workspace_id
                 and m.user_id is not null) then
      raise exception 'This person already has a sign-in' using errcode = '22023';
    end if;
    -- The inviter confirmed this address: only that account may claim the record.
    if v_confirmed is null then
      raise exception 'Confirm your email address first' using errcode = '42501';
    end if;
    if lower(btrim(coalesce(v_email, ''))) <> lower(btrim(v_inv.email)) then
      raise exception 'This invite was sent to a different email address' using errcode = '42501';
    end if;

    update public.members m set user_id = v_uid
     where m.workspace_id = v_target.workspace_id and m.person_id = v_target.id and m.user_id is null;
    if not found then
      insert into public.members (workspace_id, person_id, user_id, role)
      values (v_target.workspace_id, v_target.id, v_uid, 'member');
    end if;

    if nullif(btrim(coalesce(v_target.email, '')), '') is null then
      update public.people p set email = v_inv.email where p.id = v_target.id;
    end if;

    update public.invites set used_at = now(), used_by = v_uid where id = v_inv.id;

    insert into public.activity (workspace_id, actor_name, actor_id, entity_type, entity_id,
                                 related_person_id, kind, summary)
    values (v_target.workspace_id, v_target.name, v_target.id, 'person', v_target.id, v_target.id, 'created',
            'Joined from an invite link');

    return v_target.id;
  end if;

  v_name := coalesce(nullif(trim(v_inv.name), ''), nullif(trim(v_meta ->> 'name'), ''),
                     nullif(trim(v_meta ->> 'full_name'), ''), split_part(coalesce(v_email, 'New member'), '@', 1));
  v_today := public.workspace_today(v_inv.workspace_id);

  insert into public.people (workspace_id, name, email, biz_class, pipeline_stage, sponsor_id,
                             joined_date, business_start_date, stage_history)
  values (v_inv.workspace_id, v_name, coalesce(v_inv.email, v_email), v_inv.stage, v_inv.stage,
          v_inv.sponsor_person_id, v_today,
          case when v_inv.stage <> 'prospect' then v_today end,
          jsonb_build_array(jsonb_build_object('stage', v_inv.stage, 'at', now())))
  returning id into v_person;

  insert into public.members (workspace_id, person_id, user_id, role)
  values (v_inv.workspace_id, v_person, v_uid, 'member');

  update public.invites set used_at = now(), used_by = v_uid where id = v_inv.id;

  insert into public.activity (workspace_id, actor_name, actor_id, entity_type, entity_id,
                               related_person_id, kind, summary)
  values (v_inv.workspace_id, v_name, v_person, 'person', v_person, v_person, 'created',
          'Joined from an invite link');

  return v_person;
end;
$$;

drop policy if exists "invite into your team" on public.invites;
create policy "invite into your team" on public.invites
  for insert to authenticated
  with check (
    person_id is null
    and workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and created_by = (select public.current_person_id())
    and sponsor_person_id in (select public.visible_person_ids())
    and exists (
      select 1 from public.people p
       where p.id = sponsor_person_id
         and p.biz_class in ('apprentice', 'ibo')
    )
    and (
      stage <> 'prospect'
      or sponsor_person_id = (select public.current_person_id())
      or public.upline_recruiting_access(sponsor_person_id) = 'edit'
    )
  );

drop policy if exists "read own invites" on public.invites;
create policy "read own invites" on public.invites
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      created_by = (select public.current_person_id())
      or sponsor_person_id = (select public.current_person_id())
      or (
        (select public.is_leader())
        and (
          (
            person_id is not null
            and public.can_see_person(person_id)
            and public.board_card_access('recruiting', person_id, false)
          )
          or (
            person_id is null
            and (
              stage <> 'prospect'
              or sponsor_person_id is null
              or sponsor_person_id = (select public.current_person_id())
              or public.upline_recruiting_access(sponsor_person_id) <> 'private'
            )
          )
        )
      )
    )
  );

drop policy if exists "withdraw own invites" on public.invites;
create policy "withdraw own invites" on public.invites
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      created_by = (select public.current_person_id())
      or (
        (select public.is_leader())
        and (
          (person_id is not null and public.can_invite_person(person_id))
          or (
            person_id is null
            and (
              stage <> 'prospect'
              or sponsor_person_id is null
              or sponsor_person_id = (select public.current_person_id())
              or public.upline_recruiting_access(sponsor_person_id) = 'edit'
            )
          )
        )
      )
    )
  );

-- Update ALL sales RLS policies to enforce upline_sales_access & upline_contacts_access
-- across all ancestor hops, including pre-registration customer sales after registration
-- and any pre-existing or service-inserted Contact-attributed rows.
drop policy if exists "sales of visible customers or sellers" on public.sales;
create policy "sales of visible customers or sellers" on public.sales
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      person_id is not distinct from customer_id
      or public.sales_pre_reg_access(customer_id, false)
    )
    and (
      (
        person_id is null
        and public.sales_customer_access(customer_id, false)
      )
      or (
        person_id is not null
        and (
          person_id = (select public.current_person_id())
          or (
            public.sales_customer_access(person_id, false)
            and public.upline_sales_access(person_id) = 'detailed'
            and (
              person_id = customer_id
              or public.upline_contacts_access(person_id) <> 'private'
            )
          )
        )
        and (
          public.sales_customer_access(customer_id, false)
          or (
            customer_id in (select public.visible_team_ids())
            and exists (
              select 1 from public.people cp
               where cp.id = customer_id
                 and cp.workspace_id = (select public.current_workspace_id())
                 and cp.biz_class in ('apprentice', 'ibo')
            )
          )
        )
      )
    )
  );

drop policy if exists "log sales of visible customers" on public.sales;
create policy "log sales of visible customers" on public.sales
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.sales_can_write_customer(customer_id)
    and (
      person_id is null
      or person_id = (select public.current_person_id())
      or (
        public.sales_can_write_customer(person_id)
        and public.upline_sales_access(person_id) = 'detailed'
        and (
          person_id = customer_id
          or public.upline_contacts_access(person_id) = 'edit'
        )
      )
    )
  );

drop policy if exists "edit sales of visible customers" on public.sales;
create policy "edit sales of visible customers" on public.sales
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.sales_can_write_customer(customer_id)
    and (
      person_id is not distinct from customer_id
      or public.sales_pre_reg_access(customer_id, true)
    )
    and (
      person_id is null
      or person_id = (select public.current_person_id())
      or (
        public.sales_can_write_customer(person_id)
        and public.upline_sales_access(person_id) = 'detailed'
        and (
          person_id = customer_id
          or public.upline_contacts_access(person_id) = 'edit'
        )
      )
    )
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.sales_can_write_customer(customer_id)
    and (
      person_id is not distinct from customer_id
      or public.sales_pre_reg_access(customer_id, true)
    )
    and (
      person_id is null
      or person_id = (select public.current_person_id())
      or (
        public.sales_can_write_customer(person_id)
        and public.upline_sales_access(person_id) = 'detailed'
        and (
          person_id = customer_id
          or public.upline_contacts_access(person_id) = 'edit'
        )
      )
    )
  );

drop policy if exists "delete sales of visible customers" on public.sales;
create policy "delete sales of visible customers" on public.sales
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.sales_can_write_customer(customer_id)
    and (
      person_id is not distinct from customer_id
      or public.sales_pre_reg_access(customer_id, true)
    )
    and (
      person_id is null
      or person_id = (select public.current_person_id())
      or (
        public.sales_can_write_customer(person_id)
        and public.upline_sales_access(person_id) = 'detailed'
        and (
          person_id = customer_id
          or public.upline_contacts_access(person_id) = 'edit'
        )
      )
    )
  );

-- Aggregate monthly PV & revenue per visible team member (works even when sales_access = 'totals_only',
-- and resolves any pre-existing candidate-attributed sales to their governing Tier-1 team owner).
create function public.downline_monthly_sales_totals()
returns table (
  person_id text,
  month text,
  total_pv numeric,
  total_amount numeric,
  sale_count integer
)
language sql stable security definer set search_path = ''
as $$
  with recursive vt as (
    select t.id from public.visible_team_ids() t(id)
  ),
  walk (sale_id, cur_id, biz_class, parent_id, workspace_id, path, depth) as (
    select s.id, p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
      from public.sales s
      join public.people p on p.id = s.person_id and p.workspace_id = s.workspace_id
     where s.workspace_id = public.current_workspace_id()
       and s.person_id is not null
       and not public.is_candidate()
       and p.biz_class in ('contact', 'prospect', 'customer')
    union all
    select w.sale_id, p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
      from walk w
      join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
     where w.biz_class in ('contact', 'prospect', 'customer')
       and w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  cand_owner as (
    select distinct on (w.sale_id) w.sale_id, w.cur_id as team_person_id
      from walk w
     where w.biz_class in ('apprentice', 'ibo')
     order by w.sale_id, w.depth
  ),
  attributed as (
    select coalesce(co.team_person_id, s.person_id) as team_person_id,
           s.date, s.pv, s.amount
      from public.sales s
      left join cand_owner co on co.sale_id = s.id
     where s.workspace_id = public.current_workspace_id()
       and s.person_id is not null
       and not public.is_candidate()
  )
  select a.team_person_id as person_id,
         to_char(a.date, 'YYYY-MM') as month,
         coalesce(sum(a.pv), 0)::numeric as total_pv,
         coalesce(sum(a.amount), 0)::numeric as total_amount,
         count(*)::integer as sale_count
    from attributed a
   where a.team_person_id in (select vt.id from vt)
   group by a.team_person_id, to_char(a.date, 'YYYY-MM')
$$;

-- ---------------------------------------------------------------------------
-- 6. Update helpers, customer_cards, pipeline_cards, card_tasks, card_notes
-- ---------------------------------------------------------------------------

create or replace function public.list_entry_visible(p_entry_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select public.board_card_access('customer', p_entry_id, false)
$$;

create or replace function public.card_entry_ids() returns setof text
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
    from public.members m
    where m.user_id = auth.uid()
    order by m.joined_at, m.workspace_id
    limit 1
  ),
  team (id) as (
    select vt.id from public.visible_team_ids() as vt(id)
  ),
  priv as (
    select u.person_id, u.contacts_access
    from public.upline_privacy u, me
    where u.workspace_id = me.workspace_id
  ),
  contacts (id, team_owner, path) as (
    select c.id,
           coalesce(c.owner_id, c.sponsor_id) as team_owner,
           array[c.id] as path
    from public.people c
    cross join me
    left join priv po on po.person_id = coalesce(c.owner_id, c.sponsor_id)
    where me.has_team
      and c.workspace_id = me.workspace_id
      and c.biz_class in ('contact', 'prospect', 'customer')
      and (
        coalesce(c.owner_id, c.sponsor_id) = me.person_id
        or (
          coalesce(c.owner_id, c.sponsor_id) in (select team.id from team)
          and coalesce(po.contacts_access, 'edit') <> 'private'
        )
      )
    union all
    select c.id,
           k.team_owner,
           k.path || c.id
    from public.people c
    join contacts k
      on (c.owner_id = k.id or (c.owner_id is null and c.sponsor_id = k.id))
    join me on c.workspace_id = me.workspace_id
    left join priv pt on pt.person_id = k.team_owner
    left join priv pk on pk.person_id = k.id
    where me.has_team
      and c.biz_class in ('contact', 'prospect', 'customer')
      and not (c.id = any(k.path))
      and (k.team_owner = me.person_id or coalesce(pt.contacts_access, 'edit') <> 'private')
      and coalesce(pk.contacts_access, 'edit') <> 'private'
  )
  select distinct contacts.id from contacts
$$;

create or replace function public.card_owner(p_person_id text, p_entry_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select coalesce(p.owner_id, p.sponsor_id)
    from public.people p
   where p.id = coalesce(p_person_id, p_entry_id)
     and p.workspace_id = public.current_workspace_id()
     and p.id in (select public.visible_person_ids())
$$;

create or replace function public.step_card_owner(p_board text, p_card_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select coalesce(p.owner_id, p.sponsor_id, p.id)
    from public.people p
   where p.id = p_card_id
     and (
       public.is_service_caller()
       or (p.workspace_id = public.current_workspace_id()
           and p.id in (select public.visible_person_ids()))
     )
$$;

create or replace function public.step_card_visible(p_board text, p_card_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select public.board_card_access(p_board, p_card_id, false)
$$;

-- A card's person/entry, column, entry time, and revisit timer only change through moves.
create or replace function public.pipeline_cards_guard() returns trigger
language plpgsql set search_path = ''
as $$
begin
  if public.is_client_write()
     and (new.person_id is distinct from old.person_id or new.workspace_id is distinct from old.workspace_id
          or new.column_id is distinct from old.column_id or new.entered_at is distinct from old.entered_at
          or new.revisit_at is distinct from old.revisit_at or new.revisit_note is distinct from old.revisit_note) then
    raise exception 'A card moves only through move_pipeline_card()' using errcode = '42501';
  end if;
  new.updated_at := now();
  return new;
end $$;

create or replace function public.customer_cards_guard() returns trigger
language plpgsql set search_path = ''
as $$
begin
  if public.is_client_write()
     and (new.entry_id is distinct from old.entry_id or new.workspace_id is distinct from old.workspace_id
          or new.column_id is distinct from old.column_id or new.entered_at is distinct from old.entered_at
          or new.revisit_at is distinct from old.revisit_at or new.revisit_note is distinct from old.revisit_note) then
    raise exception 'A card moves only through move_customer_card()' using errcode = '42501';
  end if;
  new.updated_at := now();
  return new;
end $$;

create or replace function public.card_notes_guard() returns trigger
language plpgsql set search_path = ''
as $$
declare
  v_me text := public.current_person_id();
  v_ws text;
  v_biz text;
  v_id text := coalesce(new.person_id, new.entry_id);
begin
  new.body := btrim(new.body);
  select p.workspace_id, p.biz_class into v_ws, v_biz
    from public.people p where p.id = v_id;
  if v_ws is null and public.is_client_write() then
    raise exception 'No such card' using errcode = '42501';
  end if;
  if v_ws is not null and v_ws is distinct from new.workspace_id then
    raise exception 'The card is in another team' using errcode = '23514';
  end if;
  if public.is_client_write() then
    if v_biz in ('contact', 'prospect', 'customer') then
      if new.person_id is not null and not public.board_card_access('recruiting', new.person_id, true) then
        raise exception 'Recruiting cards for this person are view-only' using errcode = '42501';
      elsif new.entry_id is not null and not public.board_card_access('customer', new.entry_id, true) then
        raise exception 'Customer cards for this person are view-only' using errcode = '42501';
      end if;
    end if;
    new.author_id := v_me;
    new.created_at := now();
  end if;
  return new;
end;
$$;

create or replace function public.card_tasks_guard() returns trigger
language plpgsql set search_path = ''
as $$
declare
  v_me text := public.current_person_id();
  v_client boolean := public.is_client_write();
  v_ws text;
  v_owner text;
  v_biz text;
  v_id text := coalesce(new.person_id, new.entry_id);
begin
  new.title := btrim(new.title);
  select p.workspace_id, coalesce(p.owner_id, p.sponsor_id), p.biz_class
    into v_ws, v_owner, v_biz
    from public.people p where p.id = v_id;

  if v_ws is null and v_client then
    raise exception 'No such card' using errcode = '42501';
  end if;
  if v_ws is not null and v_ws is distinct from new.workspace_id then
    raise exception 'The card is in another team' using errcode = '23514';
  end if;

  if v_client and v_biz in ('contact', 'prospect', 'customer') then
    if new.person_id is not null and not public.board_card_access('recruiting', new.person_id, true) then
      raise exception 'Recruiting cards for this person are view-only' using errcode = '42501';
    elsif new.entry_id is not null and not public.board_card_access('customer', new.entry_id, true) then
      raise exception 'Customer cards for this person are view-only' using errcode = '42501';
    end if;
  end if;

  if tg_op = 'INSERT' then
    if v_client then
      if new.person_id is not null
         and v_biz not in ('contact', 'prospect', 'customer')
         and not (coalesce(v_biz in ('apprentice', 'ibo'), false)
                  and public.pipeline_registered_in_progress(new.person_id)) then
        raise exception 'Only a contact has a card on the recruiting board' using errcode = '23514';
      end if;
      new.created_by := v_me;
      new.created_at := now();
      new.updated_at := now();
    end if;
  elsif v_client and (new.id is distinct from old.id or new.workspace_id is distinct from old.workspace_id
                      or new.person_id is distinct from old.person_id or new.entry_id is distinct from old.entry_id
                      or new.created_by is distinct from old.created_by or new.created_at is distinct from old.created_at) then
    raise exception 'A task cannot move to another card, and who made it and when cannot change' using errcode = '42501';
  end if;

  if v_client and new.assignee_id is not null
     and (tg_op = 'INSERT' or new.assignee_id is distinct from old.assignee_id) then
    if not (new.assignee_id = v_me or new.assignee_id is not distinct from v_owner)
       or not public.card_task_registered(new.assignee_id) then
      raise exception 'A task goes to the card''s owner or to you' using errcode = '42501';
    end if;
  end if;

  if tg_op = 'INSERT' then
    if new.done then
      if v_client or new.done_at is null then
        new.done_at := now();
        new.done_by := case when v_client then v_me else coalesce(new.done_by, v_me) end;
      end if;
    else
      new.done_at := null;
      new.done_by := null;
    end if;
  elsif not new.done then
    new.done_at := null;
    new.done_by := null;
  elsif not old.done then
    if v_client or new.done_at is null then
      new.done_at := now();
      new.done_by := case when v_client then v_me else coalesce(new.done_by, v_me) end;
    end if;
  elsif v_client then
    new.done_at := old.done_at;
    new.done_by := old.done_by;
  end if;
  if tg_op = 'UPDATE' then
    new.updated_at := now();
  end if;
  return new;
end;
$$;

create or replace function public.customer_moves_after_delete() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if old.from_column is null then
    delete from public.customer_cards c
     where c.entry_id = old.entry_id and c.column_id = old.to_column;
  else
    update public.customer_cards c
       set column_id = old.from_column,
           entered_at = coalesce((select max(m.moved_at) from public.customer_moves m
                                  where m.entry_id = old.entry_id), c.entered_at),
           next_column = case when old.booking_before is null then c.next_column
                              else old.booking_before ->> 'next_column' end,
           next_step_date = case when old.booking_before is null then c.next_step_date
                                 else (old.booking_before ->> 'next_step_date')::date end,
           next_step_time = case when old.booking_before is null then c.next_step_time
                                 else (old.booking_before ->> 'next_step_time')::time end,
           revisit_at = case when old.booking_before is null then null
                             else (old.booking_before ->> 'revisit_at')::date end,
           revisit_note = case when old.booking_before is null then null
                               else old.booking_before ->> 'revisit_note' end,
           updated_at = now()
     where c.entry_id = old.entry_id and c.column_id = old.to_column;
  end if;

  if old.set_ditto then
    update public.people p set ditto_since = null
     where p.id = old.entry_id;
  end if;
  return old;
end $$;

create or replace function public.pipeline_moves_after_delete() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_actor text := public.current_person_id();
  v_prev_class text;
  v_prev_stage text;
begin
  if old.from_column is null then
    delete from public.pipeline_cards c
     where c.person_id = old.person_id and c.column_id = old.to_column;
  else
    update public.pipeline_cards c
       set column_id = old.from_column,
           entered_at = coalesce((select max(m.moved_at) from public.pipeline_moves m
                                  where m.person_id = old.person_id), c.entered_at),
           next_column = case when old.booking_before is null then c.next_column
                              else old.booking_before ->> 'next_column' end,
           next_step_date = case when old.booking_before is null then c.next_step_date
                                 else (old.booking_before ->> 'next_step_date')::date end,
           next_step_time = case when old.booking_before is null then c.next_step_time
                                 else (old.booking_before ->> 'next_step_time')::time end,
           revisit_at = case when old.booking_before is null then null
                             else (old.booking_before ->> 'revisit_at')::date end,
           revisit_note = case when old.booking_before is null then null
                               else old.booking_before ->> 'revisit_note' end,
           updated_at = now()
     where c.person_id = old.person_id and c.column_id = old.to_column;
  end if;

  if old.to_column = 'registered'
     and (
       coalesce(old.booking_before ->> 'from_biz_class', '') in ('contact', 'prospect', 'customer')
       or not exists (select 1 from public.pipeline_moves m
                       where m.person_id = old.person_id and m.milestone = 'registered'
                         and (m.moved_at, m.id) < (old.moved_at, old.id))
     ) then
    v_prev_class := case
      when old.booking_before ->> 'from_biz_class' in ('contact', 'prospect', 'customer')
      then old.booking_before ->> 'from_biz_class'
      else 'prospect'
    end;
    v_prev_stage := case
      when old.booking_before ? 'from_pipeline_stage' then
        case when old.booking_before ->> 'from_pipeline_stage' in ('prospect', 'apprentice', 'ibo')
             then old.booking_before ->> 'from_pipeline_stage'
             else null end
      when v_prev_class = 'prospect' then 'prospect'
      else null
    end;
    update public.people p
       set biz_class = v_prev_class,
           owner_id = coalesce(
             (select s.id from public.people s
               where s.id = old.owner_id
                 and s.workspace_id = old.workspace_id
                 and s.biz_class in ('apprentice', 'ibo')),
             p.sponsor_id
           ),
           sponsor_id = coalesce(
             (select s.id from public.people s
               where s.id = old.owner_id
                 and s.workspace_id = old.workspace_id
                 and s.biz_class in ('apprentice', 'ibo')),
             p.sponsor_id
           ),
           pipeline_stage = v_prev_stage,
           business_start_date = null,
           stage_history = coalesce(p.stage_history, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
             'stage', v_prev_class,
             'at', to_char(now() at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')))
     where p.id = old.person_id and p.biz_class = 'apprentice';
    if found then
      insert into public.activity (workspace_id, actor_name, actor_id, entity_type, entity_id,
                                   related_person_id, kind, summary, meta)
      values (old.workspace_id,
              coalesce((select p.name from public.people p where p.id = v_actor), 'Someone'), v_actor,
              'person', old.person_id, old.person_id, 'stage_changed', 'Pipeline → ' || v_prev_class,
              jsonb_build_object('from', 'apprentice', 'to', v_prev_class));
    end if;
  end if;
  return old;
end $$;

-- Update customer_cards & customer_moves RLS for upline_contacts_access.
drop policy if exists "add a card to a name on the list" on public.customer_cards;
create policy "add a card to a name on the list" on public.customer_cards
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and column_id = 'not_contacted'
    and public.board_card_access('customer', entry_id, true)
  );

drop policy if exists "edit customer cards of your team" on public.customer_cards;
create policy "edit customer cards of your team" on public.customer_cards
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.board_card_access('customer', entry_id, true)
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and public.board_card_access('customer', entry_id, false)
  );

drop policy if exists "remove customer cards of your team" on public.customer_cards;
create policy "remove customer cards of your team" on public.customer_cards
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.board_card_access('customer', entry_id, true)
  );

drop policy if exists "read moves of your team's lists" on public.customer_moves;
drop policy if exists "read customer moves of your team" on public.customer_moves;
create policy "read customer moves of your team" on public.customer_moves
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.board_move_visible('customer', id)
  );

drop policy if exists "undo your latest customer move within the hour" on public.customer_moves;
create policy "undo your latest customer move within the hour" on public.customer_moves
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and moved_by = (select public.current_person_id())
    and moved_at > now() - interval '1 hour'
    and public.customer_move_is_latest(id)
    and public.board_card_access('customer', entry_id, true)
  );

-- Update pipeline_cards & pipeline_moves RLS for upline_recruiting_access.
drop policy if exists "read cards of visible people" on public.pipeline_cards;
create policy "read cards of visible people" on public.pipeline_cards
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id in (select public.visible_person_ids())
    and public.board_card_access('recruiting', person_id, false)
  );

drop policy if exists "edit cards of visible people" on public.pipeline_cards;
create policy "edit cards of visible people" on public.pipeline_cards
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id <> (select public.current_person_id())
    and person_id in (select public.visible_person_ids())
    and public.board_card_access('recruiting', person_id, true)
  )
  with check (workspace_id = (select public.current_workspace_id()));

drop policy if exists "remove cards of visible people" on public.pipeline_cards;
create policy "remove cards of visible people" on public.pipeline_cards
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and person_id <> (select public.current_person_id())
    and person_id in (select public.visible_person_ids())
    and public.board_card_access('recruiting', person_id, true)
  );

drop policy if exists "read moves of your team" on public.pipeline_moves;
create policy "read moves of your team" on public.pipeline_moves
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.board_move_visible('recruiting', id)
  );

-- Helper: may the caller undo pipeline_moves row p_move_id? Preserves all existing 1-hour /
-- latest-move / moved_by / non-self / board_card_access preconditions, and for ANY move into
-- 'registered' OR ANY move on a Tier-1 target (apprentice/ibo):
--   1. unconditionally blocks undoing any pre-registration move (milestone <> 'registered') once
--      the target is Tier-1 (closes non-registered provenance laundering while preserving 013 & 059),
--   2. target has no active own upline_privacy restriction,
--   3. move owner and current sponsor (plus all Contact/Tier-1 ancestors up to caller / active
--      deputy leader, excluding caller) lie in caller's visible team subtree (root_depth is not
--      null) and allow recruiting_access = 'edit',
--   4. for registration moves (to_column = 'registered'): refuses upline/deputy undo when target
--      is already 'ibo' (self-owned open 'ibo' still obeys can_delete_team_member), blocks when
--      sales are attributed to the target or target has child Contacts / non-editable Tier-1
--      children, AND protects against fallback-to-sponsor_id ownership theft (requiring full
--      can_delete_team_member + destination check whenever mv.owner_id is null, self, or no longer
--      active Tier-1, and blocking cross-owner restricted provenance outside mv.owner_id's chain).
-- Always returns strict non-null boolean; fails closed to false on NULL / service_role / others.
create function public.can_undo_pipeline_move(p_move_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  with recursive me as (
    select m.person_id, m.workspace_id, public.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  me_up (id, sponsor_id, workspace_id, path) as (
    select p.id, p.sponsor_id, p.workspace_id, array[p.id]
      from public.people p
      join me on me.has_team and p.id = me.person_id and p.workspace_id = me.workspace_id
    union all
    select p.id, p.sponsor_id, u.workspace_id, u.path || p.id
      from me_up u
      join public.people p on p.id = u.sponsor_id and p.workspace_id = u.workspace_id
     where u.sponsor_id is not null
       and not (p.id = any(u.path))
  ),
  mv as (
    select pm.id, pm.workspace_id, pm.person_id, pm.owner_id, pm.to_column, pm.milestone,
           pm.moved_at, pm.moved_by,
           p.biz_class as person_biz_class, p.sponsor_id as person_sponsor_id,
           p.ditto_since as person_ditto_since, p.monthly_volume as person_monthly_volume,
           (pm.to_column = 'registered' or p.biz_class in ('apprentice', 'ibo')) as check_tier1_guards,
           (pm.to_column = 'registered') as is_reg_move
      from public.pipeline_moves pm
      join me
        on me.has_team
       and pm.workspace_id = me.workspace_id
       and pm.moved_by = me.person_id
      join public.people p
        on p.id = pm.person_id
       and p.workspace_id = pm.workspace_id
     where pm.id = p_move_id
       and pm.moved_at > now() - interval '1 hour'
       and pm.person_id <> me.person_id
       and public.pipeline_move_is_latest(pm.id)
       and public.board_card_access('recruiting', pm.person_id, true)
  ),
  undo_seeds (seed_id, workspace_id) as (
    select mv.owner_id, mv.workspace_id
      from mv
      cross join me
     where mv.check_tier1_guards
       and mv.owner_id is not null
       and mv.owner_id <> me.person_id
    union
    select mv.person_sponsor_id, mv.workspace_id
      from mv
      cross join me
     where mv.check_tier1_guards
       and mv.person_sponsor_id is not null
       and mv.person_sponsor_id <> me.person_id
  ),
  undo_walk (seed_id, id, biz_class, parent_id, workspace_id, path, depth) as (
    select s.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           p.workspace_id,
           array[p.id],
           0
      from undo_seeds s
      join public.people p
        on p.id = s.seed_id
       and p.workspace_id = s.workspace_id
    union all
    select w.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           w.workspace_id,
           w.path || p.id,
           w.depth + 1
      from undo_walk w
      join public.people p
        on p.id = w.parent_id
       and p.workspace_id = w.workspace_id
     where w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  undo_roots as (
    select w.seed_id,
           min(w.depth) filter (
             where w.id = me.person_id
                or exists (
                  select 1 from public.deputies d
                  join public.members l
                    on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                   where d.deputy_id = me.person_id
                     and d.workspace_id = me.workspace_id
                     and d.leader_id = w.id
                )
           ) as root_depth
      from undo_walk w
      cross join me
     group by w.seed_id
  ),
  other_seeds (seed_id, workspace_id, is_strict) as (
    select s.owner_id, mv.workspace_id, bool_or(s.is_strict) as is_strict
      from mv
      cross join me
      join lateral (
        select pm.owner_id, pm.workspace_id, true as is_strict
          from public.pipeline_moves pm
         where pm.person_id = mv.person_id
           and pm.owner_id is not null
        union all
        select cm.owner_id, cm.workspace_id, true as is_strict
          from public.customer_moves cm
         where cm.entry_id = mv.person_id
           and cm.owner_id is not null
        union all
        select sc.owner_id, sc.workspace_id, true as is_strict
          from public.pipeline_step_cancellations sc
         where sc.card_id = mv.person_id
           and sc.owner_id is not null
        union all
        select s.person_id, s.workspace_id, true as is_strict
          from public.sales s
         where s.customer_id = mv.person_id
           and s.person_id is not null
        union all
        select mv.person_sponsor_id, mv.workspace_id, true as is_strict
         where mv.person_sponsor_id is not null
        union all
        select cn.author_id, cn.workspace_id, false as is_strict
          from public.card_notes cn
         where (cn.person_id = mv.person_id or cn.entry_id = mv.person_id)
           and cn.author_id is not null
        union all
        select ct.created_by, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = mv.person_id or ct.entry_id = mv.person_id)
           and ct.created_by is not null
        union all
        select ct.assignee_id, ct.workspace_id, false as is_strict
          from public.card_tasks ct
         where (ct.person_id = mv.person_id or ct.entry_id = mv.person_id)
           and ct.assignee_id is not null
        union all
        select p2.added_by, p2.workspace_id, false as is_strict
          from public.people p2
         where p2.id = mv.person_id
           and p2.added_by is not null
           and exists (
             select 1 from public.people ap
              where ap.id = p2.added_by
                and ap.workspace_id = p2.workspace_id
           )
      ) s on s.workspace_id = mv.workspace_id
     where mv.is_reg_move
       and s.owner_id <> me.person_id
       and s.owner_id is distinct from mv.owner_id
       and (s.is_strict or s.owner_id not in (select mu.id from me_up mu))
     group by s.owner_id, mv.workspace_id
  ),
  other_walk (seed_id, id, biz_class, parent_id, workspace_id, path, depth) as (
    select s.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           p.workspace_id,
           array[p.id],
           0
      from other_seeds s
      join public.people p
        on p.id = s.seed_id
       and p.workspace_id = s.workspace_id
    union all
    select w.seed_id, p.id, p.biz_class,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(p.owner_id, p.sponsor_id)
                else p.sponsor_id end,
           w.workspace_id,
           w.path || p.id,
           w.depth + 1
      from other_walk w
      join public.people p
        on p.id = w.parent_id
       and p.workspace_id = w.workspace_id
     where w.parent_id is not null
       and not (p.id = any(w.path))
  ),
  other_roots as (
    select w.seed_id,
           min(w.depth) filter (
             where w.id = me.person_id
                or exists (
                  select 1 from public.deputies d
                  join public.members l
                    on l.person_id = d.leader_id and l.workspace_id = d.workspace_id and l.role = 'leader'
                   where d.deputy_id = me.person_id
                     and d.workspace_id = me.workspace_id
                     and d.leader_id = w.id
                )
           ) as root_depth
      from other_walk w
      cross join me
     group by w.seed_id
  )
  select exists (
    select 1
      from mv
      cross join me
     where not mv.check_tier1_guards
        or (
          not (mv.person_biz_class in ('apprentice', 'ibo') and mv.milestone <> 'registered')
          and not exists (
            select 1 from public.upline_privacy u
             where u.person_id = mv.person_id
               and u.workspace_id = mv.workspace_id
               and (
                 coalesce(u.contacts_access, 'edit') <> 'edit'
                 or coalesce(u.recruiting_access, 'edit') <> 'edit'
                 or coalesce(u.sales_access, 'detailed') <> 'detailed'
               )
          )
          and not exists (
            select 1
              from undo_seeds s
              left join undo_roots r on r.seed_id = s.seed_id
             where r.root_depth is null
                or (
                  (
                    mv.is_reg_move
                    or mv.owner_id is distinct from mv.person_sponsor_id
                  )
                  and exists (
                    select 1
                      from undo_walk w
                      join public.upline_privacy u
                        on u.person_id = w.id and u.workspace_id = w.workspace_id
                     where w.seed_id = s.seed_id
                       and w.depth <= r.root_depth
                       and w.id <> me.person_id
                       and (
                         coalesce(u.recruiting_access, 'edit') <> 'edit'
                         or (
                           not mv.is_reg_move
                           and (
                             coalesce(u.contacts_access, 'edit') <> 'edit'
                             or coalesce(u.sales_access, 'detailed') <> 'detailed'
                           )
                         )
                       )
                  )
                )
          )
          and (
            not mv.is_reg_move
            or (
              (
                mv.person_biz_class <> 'ibo'
                or (
                  mv.owner_id = me.person_id
                  and mv.person_sponsor_id = me.person_id
                  and public.can_delete_team_member(mv.person_id)
                )
              )
              and not exists (
                select 1 from public.sales s
                 where s.workspace_id = mv.workspace_id
                   and s.person_id = mv.person_id
              )
              and not exists (
                select 1 from public.people ch
                 where ch.workspace_id = mv.workspace_id
                   and (ch.owner_id = mv.person_id or ch.sponsor_id = mv.person_id)
                   and (
                     ch.biz_class not in ('apprentice', 'ibo')
                     or mv.person_biz_class = 'ibo'
                     or not public.can_delete_team_member(ch.id)
                   )
              )
              and (
                (
                  mv.owner_id is not null
                  and mv.owner_id <> me.person_id
                  and (
                    mv.owner_id is not distinct from mv.person_sponsor_id
                    or (
                      mv.person_sponsor_id = me.person_id
                      and mv.person_ditto_since is null
                      and coalesce(mv.person_monthly_volume, 0) = 0
                      and not exists (
                        select 1 from public.sales s
                         where s.workspace_id = mv.workspace_id
                           and s.customer_id = mv.person_id
                           and s.person_id is distinct from mv.owner_id
                      )
                      and not exists (
                        select 1 from public.customer_moves cm
                         where cm.workspace_id = mv.workspace_id
                           and cm.entry_id = mv.person_id
                           and cm.owner_id is distinct from mv.owner_id
                      )
                      and not exists (
                        select 1 from public.pipeline_step_cancellations sc
                         where sc.workspace_id = mv.workspace_id
                           and sc.card_id = mv.person_id
                           and sc.owner_id is distinct from mv.owner_id
                      )
                      and not exists (
                        select 1 from public.card_notes cn
                         where cn.workspace_id = mv.workspace_id
                           and cn.entry_id = mv.person_id
                           and cn.author_id is distinct from mv.owner_id
                      )
                      and not exists (
                        select 1 from public.card_tasks ct
                         where ct.workspace_id = mv.workspace_id
                           and ct.entry_id = mv.person_id
                           and (
                             ct.created_by is distinct from mv.owner_id
                             or (ct.assignee_id is not null and ct.assignee_id is distinct from mv.owner_id)
                           )
                      )
                    )
                  )
                  and exists (
                    select 1 from public.people mo
                     where mo.id = mv.owner_id
                       and mo.workspace_id = mv.workspace_id
                       and mo.biz_class in ('apprentice', 'ibo')
                  )
                  and not exists (
                    select 1
                      from other_seeds os
                      left join other_roots r on r.seed_id = os.seed_id
                     where (os.is_strict and r.root_depth is null)
                        or (
                          r.root_depth is not null
                          and exists (
                            select 1
                              from other_walk w
                              join public.upline_privacy u
                                on u.person_id = w.id and u.workspace_id = w.workspace_id
                             where w.seed_id = os.seed_id
                               and w.depth <= r.root_depth
                               and w.id <> me.person_id
                               and (
                                 coalesce(u.contacts_access, 'edit') <> 'edit'
                                 or coalesce(u.recruiting_access, 'edit') <> 'edit'
                                 or coalesce(u.sales_access, 'detailed') <> 'detailed'
                               )
                          )
                        )
                  )
                )
                or (
                  public.can_delete_team_member(mv.person_id)
                  and (
                    mv.person_sponsor_id is null
                    or mv.person_sponsor_id = me.person_id
                    or exists (
                      select 1 from public.people mo
                       where mo.id = mv.owner_id
                         and mo.workspace_id = mv.workspace_id
                         and mo.biz_class in ('apprentice', 'ibo')
                    )
                    or public.can_assign_contact_owner(mv.person_id, 'prospect', mv.person_sponsor_id)
                  )
                )
              )
            )
          )
        )
  )
$$;

drop policy if exists "undo your latest move within the hour" on public.pipeline_moves;
create policy "undo your latest move within the hour" on public.pipeline_moves
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.can_undo_pipeline_move(id)
  );

-- Update pipeline_step_cancellations RLS for board-specific upline_privacy.
drop policy if exists "read cancellations of your team" on public.pipeline_step_cancellations;
create policy "read cancellations of your team" on public.pipeline_step_cancellations
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and public.board_move_visible('cancellation', id)
  );

drop policy if exists "cancel a booked step on a card you edit" on public.pipeline_step_cancellations;
create policy "cancel a booked step on a card you edit" on public.pipeline_step_cancellations
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and cancelled_by = (select public.current_person_id())
    and owner_id = public.step_card_owner(board, card_id)
    and public.board_card_access(board, card_id, true)
  );

drop policy if exists "undo your cancellation within the hour" on public.pipeline_step_cancellations;
create policy "undo your cancellation within the hour" on public.pipeline_step_cancellations
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and cancelled_by = (select public.current_person_id())
    and cancelled_at > now() - interval '1 hour'
    and public.board_card_access(board, card_id, true)
  );

-- Update card_tasks & card_notes RLS to respect upline_recruiting_access / upline_contacts_access.
drop policy if exists "read tasks of your cards" on public.card_tasks;
create policy "read tasks of your cards" on public.card_tasks
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      (person_id is not null
       and person_id in (select public.visible_person_ids())
       and public.board_card_access('recruiting', person_id, false))
      or (entry_id is not null and entry_id in (select public.card_entry_ids()))
    )
  );

drop policy if exists "add tasks to your cards" on public.card_tasks;
create policy "add tasks to your cards" on public.card_tasks
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and (
      (person_id is not null
       and person_id in (select public.visible_person_ids())
       and public.board_card_access('recruiting', person_id, true))
      or (entry_id is not null
          and entry_id in (select public.card_entry_ids())
          and public.board_card_access('customer', entry_id, true))
    )
  );

drop policy if exists "change tasks of your cards" on public.card_tasks;
create policy "change tasks of your cards" on public.card_tasks
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      (person_id is not null
       and person_id in (select public.visible_person_ids())
       and public.board_card_access('recruiting', person_id, true))
      or (entry_id is not null
          and entry_id in (select public.card_entry_ids())
          and public.board_card_access('customer', entry_id, true))
    )
  );

drop policy if exists "remove tasks of your cards" on public.card_tasks;
create policy "remove tasks of your cards" on public.card_tasks
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      (person_id is not null
       and person_id in (select public.visible_person_ids())
       and public.board_card_access('recruiting', person_id, true))
      or (entry_id is not null
          and entry_id in (select public.card_entry_ids())
          and public.board_card_access('customer', entry_id, true))
    )
  );

drop policy if exists "read notes of your cards" on public.card_notes;
create policy "read notes of your cards" on public.card_notes
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      (person_id is not null
       and person_id in (select public.visible_person_ids())
       and public.board_card_access('recruiting', person_id, false))
      or (entry_id is not null and entry_id in (select public.card_entry_ids()))
    )
  );

drop policy if exists "add notes to your cards" on public.card_notes;
create policy "add notes to your cards" on public.card_notes
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and author_id = (select public.current_person_id())
    and (
      (person_id is not null
       and person_id in (select public.visible_person_ids())
       and public.board_card_access('recruiting', person_id, true))
      or (entry_id is not null
          and entry_id in (select public.card_entry_ids())
          and public.board_card_access('customer', entry_id, true))
    )
  );

drop policy if exists "authors remove their notes" on public.card_notes;
create policy "authors remove their notes" on public.card_notes
  for delete to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and author_id = (select public.current_person_id())
    and (
      (person_id is not null
       and person_id in (select public.visible_person_ids())
       and public.board_card_access('recruiting', person_id, true))
      or (entry_id is not null
          and entry_id in (select public.card_entry_ids())
          and public.board_card_access('customer', entry_id, true))
    )
  );

-- Add 'not_now' to board_columns() outcomes.
create or replace function public.board_columns(p_board text, p_owner text)
returns table (id text, band text, kind text, label text, ord integer)
language sql stable security definer set search_path = ''
as $$
  with chain as (
    select c.person_id, c.depth from public.sponsor_chain(p_owner) c
  ),
  bands (band, bord) as (
    select * from (values ('start', 0), ('contact', 1), ('first_meeting', 2),
                          ('first_plan', 3), ('first_sale', 3), ('registered', 4),
                          ('on_ditto', 4), ('out', 5)) b (band, bord)
  ),
  fixed (id, band, kind, label, sub) as (
    select * from (values
      ('not_contacted',   'start', 'fixed', 'Not contacted yet', 0),
      ('not_now',         'out',   'fixed', 'Not now',           0),
      ('referral_source', 'out',   'fixed', 'Referral source',   1),
      ('not_interested',  'out',   'fixed', 'Not interested',    2),
      ('do_not_contact',  'out',   'fixed', 'Do not contact',    3)) f (id, band, kind, label, sub)
  ),
  milestones (id, band, kind, label, sub) as (
    select m.id, m.id, 'milestone', m.label, 0 from (values
      ('recruiting', 'contact', 'Contact made'),
      ('recruiting', 'first_meeting', 'First meeting (MG1)'),
      ('recruiting', 'first_plan', 'First plan (Info 1)'),
      ('recruiting', 'registered', 'Registered'),
      ('customer', 'contact', 'Contact'),
      ('customer', 'first_meeting', 'First meeting'),
      ('customer', 'first_sale', 'First sale'),
      ('customer', 'on_ditto', 'On Ditto')) m (board, id, label)
    where m.board = p_board
  ),
  steps (id, band, label, depth, pos, created) as (
    select s.id, s.band, s.label, ch.depth, s.position, s.created_at
      from public.pipeline_steps s join chain ch on ch.person_id = s.owner_id
     where p_board = 'recruiting'
       and not exists (select 1 from public.pipeline_step_hides h
                        join chain c2 on c2.person_id = h.person_id where h.step_id = s.id)
    union all
    select s.id, s.band, s.label, ch.depth, s.position, s.created_at
      from public.customer_steps s join chain ch on ch.person_id = s.owner_id
     where p_board = 'customer'
       and not exists (select 1 from public.customer_step_hides h
                        join chain c2 on c2.person_id = h.person_id where h.step_id = s.id)
  ),
  cols (id, band, kind, label, sub, depth, pos, created) as (
    select f.id, f.band, f.kind, f.label, f.sub, 0, 0, null::timestamptz from fixed f
    union all
    select m.id, m.band, m.kind, m.label, 0, 0, 0, null from milestones m
    union all
    select s.id, s.band, 'step', s.label, 1, s.depth, s.pos, s.created from steps s
  )
  select c.id, c.band, c.kind, c.label,
         (row_number() over (order by b.bord, c.sub, c.depth, c.pos, c.created, c.id))::integer
    from cols c join bands b on b.band = c.band
$$;

-- ---------------------------------------------------------------------------
-- 7. Updated move_pipeline_card & move_customer_card (not_now + revisit + privacy)
-- ---------------------------------------------------------------------------

drop function if exists public.move_pipeline_card(text, text, text, text, date, time, text, boolean, text);
create function public.move_pipeline_card(
  p_person_id text,
  p_to text,
  p_move_id text default null,
  p_next_column text default null,
  p_next_step_date date default null,
  p_next_step_time time default null,
  p_source text default null,
  p_hot boolean default null,
  p_rating text default null,
  p_revisit_at date default null,
  p_revisit_note text default null
) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_me text := public.current_person_id();
  v_ws text := public.current_workspace_id();
  v_p public.people;
  v_card public.pipeline_cards;
  v_had_card boolean;
  v_registered boolean := false;
  v_band text;
  v_owner text;
  v_team_owner text;
  v_next text;
  v_date date;
  v_time time;
  v_revisit date;
  v_revisit_note text;
  v_move public.pipeline_moves;
begin
  if v_me is null or public.is_candidate() then
    raise exception 'Candidates don''t have a pipeline yet' using errcode = '42501';
  end if;
  select * into v_p from public.people p where p.id = p_person_id for update;
  if not found or v_p.workspace_id is distinct from v_ws or not public.can_see_person(p_person_id) then
    raise exception 'Person not found' using errcode = 'P0002';
  end if;
  if v_p.biz_class in ('apprentice', 'ibo') then
    v_registered := true;
  elsif v_p.biz_class not in ('contact', 'prospect', 'customer') then
    raise exception 'Only contacts move on the board' using errcode = '22023';
  end if;
  v_owner := coalesce(v_p.sponsor_id, v_p.owner_id, v_me);
  if v_registered then
    v_team_owner := v_owner;
  else
    v_team_owner := coalesce(
      public.contact_team_owner(p_person_id),
      case when exists (
        select 1 from public.people o
         where o.id = v_owner
           and o.workspace_id = v_ws
           and o.biz_class in ('apprentice', 'ibo')
      ) then v_owner end,
      v_me
    );
  end if;

  if not v_registered then
    if exists (
      with recursive walk (id, biz_class, parent_id, workspace_id, path, depth) as (
        select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
          from public.people p
         where p.id = p_person_id and p.workspace_id = v_ws
        union all
        select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
          from walk w
          join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
         where w.biz_class in ('contact', 'prospect', 'customer')
           and w.parent_id is not null
           and not (p.id = any(w.path))
      )
      select 1
        from walk anc
        left join public.upline_privacy u
          on u.person_id = anc.id and u.workspace_id = anc.workspace_id
       where anc.depth >= 1
         and anc.id <> v_me
         and coalesce(u.recruiting_access, 'edit') <> 'edit'
    ) then
      raise exception 'Recruiting pipeline for this person is view-only' using errcode = '42501';
    end if;
  end if;

  v_band := case
    when p_to in ('contact', 'first_meeting', 'first_plan', 'registered') then p_to
    when p_to = 'not_contacted' then 'start'
    when p_to in ('not_now', 'referral_source', 'not_interested', 'do_not_contact') then 'out'
  end;
  if v_band is null then
    select s.band into v_band from public.pipeline_steps s
     where s.id = p_to and s.workspace_id = v_ws
       and (s.owner_id in (select c.person_id from public.sponsor_chain(v_team_owner) c)
            or s.owner_id in (select public.my_chain_ids()));
  end if;
  if v_band is null then
    raise exception 'That column isn''t on this board' using errcode = '22023';
  end if;
  if v_registered and v_band <> 'registered' then
    raise exception 'A registered person moves only between Registered and the steps after it' using errcode = '22023';
  end if;
  if not v_registered and v_band = 'registered' and p_to <> 'registered' then
    raise exception 'A prospect registers first, then moves through the steps after Registered' using errcode = '22023';
  end if;
  if v_registered and p_person_id = v_me then
    raise exception 'You can''t change your own card' using errcode = '42501';
  end if;

  select * into v_card from public.pipeline_cards c where c.person_id = p_person_id for update;
  v_had_card := found;
  if not v_registered and not v_had_card and v_p.biz_class in ('contact', 'customer')
     and not public.board_card_access('customer', p_person_id, true) then
    raise exception 'Contacts for this person are view-only' using errcode = '42501';
  end if;
  if p_to = 'registered' and not v_registered and v_p.archived_at is not null
     and not public.board_card_access('customer', p_person_id, true) then
    raise exception 'Contacts for this person are view-only or private' using errcode = '42501';
  end if;
  -- Block promoting a multi-hop Contact out from a privacy-restricted intermediate Contact
  -- ancestor onto an open Tier-1 team owner (closes W12-1C / It12-C2-1 Vector B detachment
  -- while preserving bare leaf 3-hop registration under contacts=private, recruiting=edit,
  -- sales=detailed and 2-hop registration under open intermediates).
  if p_to = 'registered' and not v_registered
     and v_owner is distinct from v_team_owner
     and exists (
       with recursive walk (id, biz_class, parent_id, workspace_id, path, depth) as (
         select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, array[p.id], 0
           from public.people p
          where p.id = p_person_id and p.workspace_id = v_ws
         union all
         select p.id, p.biz_class, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, w.path || p.id, w.depth + 1
           from walk w
           join public.people p on p.id = w.parent_id and p.workspace_id = w.workspace_id
          where w.biz_class in ('contact', 'prospect', 'customer')
            and w.parent_id is not null
            and not (p.id = any(w.path))
       )
       select 1
         from walk anc
         join public.upline_privacy u
           on u.person_id = anc.id and u.workspace_id = anc.workspace_id
        where anc.depth >= 1
          and anc.biz_class in ('contact', 'prospect', 'customer')
          and anc.id <> v_me
          and (
            coalesce(u.sales_access, 'detailed') <> 'detailed'
            or coalesce(u.contacts_access, 'edit') = 'view'
            or (
              coalesce(u.contacts_access, 'edit') = 'private'
              and (
                v_p.biz_class in ('contact', 'customer')
                or v_p.ditto_since is not null
                or coalesce(v_p.monthly_volume, 0) <> 0
                or exists (
                  select 1 from public.customer_cards cc
                   where cc.workspace_id = v_ws and cc.entry_id = p_person_id
                )
                or exists (
                  select 1 from public.customer_moves cm
                   where cm.workspace_id = v_ws and cm.entry_id = p_person_id
                )
                or exists (
                  select 1 from public.card_notes cn
                   where cn.workspace_id = v_ws and cn.entry_id = p_person_id
                )
                or exists (
                  select 1 from public.card_tasks ct
                   where ct.workspace_id = v_ws and ct.entry_id = p_person_id
                )
                or exists (
                  select 1 from public.pipeline_step_cancellations sc
                   where sc.workspace_id = v_ws and sc.board = 'customer' and sc.card_id = p_person_id
                )
                or exists (
                  select 1 from public.sales s
                   where s.workspace_id = v_ws
                     and (s.customer_id = p_person_id or s.person_id = p_person_id)
                )
                or exists (
                  select 1 from public.pipeline_moves pm
                   where pm.workspace_id = v_ws
                     and pm.owner_id = p_person_id
                     and pm.person_id is distinct from p_person_id
                )
                or exists (
                  select 1 from public.customer_moves cm
                   where cm.workspace_id = v_ws
                     and cm.owner_id = p_person_id
                     and cm.entry_id is distinct from p_person_id
                )
                or exists (
                  select 1 from public.pipeline_step_cancellations sc
                   where sc.workspace_id = v_ws
                     and sc.owner_id = p_person_id
                     and sc.card_id is distinct from p_person_id
                )
              )
            )
          )
     ) then
    raise exception 'Cannot promote a contact out from a privacy-restricted owner'
      using errcode = '42501';
  end if;
  -- Block promoting a Contact who owns child Contacts while upline customer/sales privacy
  -- restrictions are active (prevents severing the subtree's privacy shield; It12-C2-1 Vector A).
  if p_to = 'registered' and not v_registered
     and not (
       public.board_card_access('customer', p_person_id, true)
       and public.sales_customer_access(p_person_id, true)
     )
     and exists (
       select 1 from public.people ch
        where ch.workspace_id = v_ws
          and ch.biz_class in ('contact', 'prospect', 'customer')
          and (coalesce(ch.owner_id, ch.sponsor_id) = p_person_id
               or ch.sponsor_id = p_person_id)
     ) then
    raise exception 'Cannot promote a contact who owns contacts while upline privacy restrictions are active'
      using errcode = '42501';
  end if;
  -- Block upline promotion of a Contact carrying active upline_privacy restrictions
  -- (sales_access <> 'detailed' or contacts_access <> 'edit') when it (or any Contact
  -- descendant) holds historical owner_id provenance on another person's moves or
  -- cancellations (closes W15-1C: prevents flipping a detached private Contact to Tier-1
  -- to shatter sales_pre_reg_access() shields).
  if p_to = 'registered' and not v_registered and p_person_id <> v_me
     and exists (
       select 1
         from public.upline_privacy u
        where u.person_id = p_person_id
          and u.workspace_id = v_ws
          and (
            coalesce(u.sales_access, 'detailed') <> 'detailed'
            or coalesce(u.contacts_access, 'edit') <> 'edit'
          )
     )
     and exists (
       with recursive st (id, path, depth) as (
         select p_person_id, array[p_person_id], 0
         union all
         select ch.id, st.path || ch.id, st.depth + 1
           from st
           join public.people ch
             on ch.workspace_id = v_ws
            and ch.biz_class in ('contact', 'prospect', 'customer')
            and coalesce(ch.owner_id, ch.sponsor_id) = st.id
          where not (ch.id = any(st.path))
            and st.depth < 64
       )
       select 1
         from st
        where exists (
          select 1 from public.pipeline_moves pm
           where pm.workspace_id = v_ws
             and pm.owner_id = st.id
             and pm.person_id is distinct from st.id
        )
           or exists (
          select 1 from public.customer_moves cm
           where cm.workspace_id = v_ws
             and cm.owner_id = st.id
             and cm.entry_id is distinct from st.id
        )
           or exists (
          select 1 from public.pipeline_step_cancellations sc
           where sc.workspace_id = v_ws
             and sc.owner_id = st.id
             and sc.card_id is distinct from st.id
        )
     ) then
    raise exception 'Cannot promote a privacy-restricted contact with historical move provenance'
      using errcode = '42501';
  end if;
  if v_had_card and v_card.dropped_at is not null then
    raise exception 'That card is off the board' using errcode = '22023';
  end if;

  if p_to in ('not_now', 'referral_source', 'not_interested') then
    v_revisit := p_revisit_at;
    v_revisit_note := nullif(regexp_replace(coalesce(p_revisit_note, ''), '^[[:space:]]+|[[:space:]]+$', '', 'g'), '');
  else
    v_revisit := null;
    v_revisit_note := null;
  end if;

  if (v_had_card and v_card.column_id = p_to
      and (p_to not in ('not_now', 'referral_source', 'not_interested')
           or (v_card.revisit_at is not distinct from v_revisit
               and v_card.revisit_note is not distinct from v_revisit_note)))
     or (v_registered and not v_had_card and p_to = 'registered') then
    raise exception 'Already there' using errcode = '22023';
  end if;

  if nullif(trim(p_next_column), '') is not null and p_next_column <> p_to then
    v_next := p_next_column;
    v_date := p_next_step_date;
    v_time := case when p_next_step_date is not null then p_next_step_time end;
  elsif v_had_card and public.booking_kept('recruiting', v_team_owner, v_card.next_column, p_to) then
    v_next := v_card.next_column;
    v_date := v_card.next_step_date;
    v_time := v_card.next_step_time;
  end if;

  insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, from_column, to_column,
                                     milestone, moved_at, moved_by, booking_before)
  values (coalesce(nullif(trim(p_move_id), ''), gen_random_uuid()::text), v_ws, p_person_id,
          case when p_to = 'registered' and not v_registered then v_team_owner else v_owner end,
          case when v_had_card then v_card.column_id end, p_to,
          v_band, now(), v_me,
          jsonb_build_object('next_column', v_card.next_column,
                             'next_step_date', v_card.next_step_date,
                             'next_step_time', v_card.next_step_time,
                             'revisit_at', v_card.revisit_at,
                             'revisit_note', v_card.revisit_note)
            || case when p_to = 'registered' and not v_registered
                    then jsonb_build_object('from_biz_class', v_p.biz_class,
                                            'from_pipeline_stage', v_p.pipeline_stage)
                    else '{}'::jsonb end)
  returning * into v_move;

  insert into public.pipeline_cards (person_id, workspace_id, column_id, entered_at, next_column,
                                     next_step_date, next_step_time, hot, rating, source,
                                     dropped_at, revisit_at, revisit_note, updated_at)
  values (p_person_id, v_ws, p_to, v_move.moved_at, v_next, v_date, v_time,
          coalesce(p_hot, false), coalesce(p_rating, v_p.rating), nullif(trim(p_source), ''),
          null, v_revisit, v_revisit_note, now())
  on conflict (person_id) do update
     set column_id = excluded.column_id,
         entered_at = excluded.entered_at,
         next_column = excluded.next_column,
         next_step_date = excluded.next_step_date,
         next_step_time = excluded.next_step_time,
         hot = coalesce(p_hot, public.pipeline_cards.hot),
         rating = coalesce(p_rating, public.pipeline_cards.rating),
         source = coalesce(nullif(trim(p_source), ''), public.pipeline_cards.source),
         revisit_at = excluded.revisit_at,
         revisit_note = excluded.revisit_note,
         updated_at = now()
  returning * into v_card;

  if p_rating is not null and p_rating is distinct from v_p.rating then
    update public.people set rating = p_rating where id = p_person_id;
  end if;

  if p_to = 'registered' and not v_registered then
    update public.people
       set biz_class = 'apprentice',
           owner_id = null,
           sponsor_id = v_team_owner,
           archived_at = null,
           archived_by = null,
           pipeline_stage = 'apprentice',
           business_start_date = public.workspace_today(v_ws),
           stage_history = coalesce(stage_history, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
             'stage', 'apprentice',
             'at', to_char(now() at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')))
     where id = p_person_id;
    insert into public.activity (workspace_id, actor_name, actor_id, entity_type, entity_id,
                                 related_person_id, kind, summary, meta)
    values (v_ws, coalesce((select p.name from public.people p where p.id = v_me), 'Someone'), v_me,
            'person', p_person_id, p_person_id, 'stage_changed', 'Pipeline → apprentice',
            jsonb_build_object('from', v_p.biz_class, 'to', 'apprentice'));
  end if;

  return jsonb_build_object('move', to_jsonb(v_move), 'card', to_jsonb(v_card));
end $$;

drop function if exists public.move_customer_card(text, text, text, text, text, date, time);
create function public.move_customer_card(
  p_entry_id text,
  p_to text,
  p_move_id text default null,
  p_customer_id text default null,
  p_next_column text default null,
  p_next_step_date date default null,
  p_next_step_time time default null,
  p_revisit_at date default null,
  p_revisit_note text default null
) returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_me text := public.current_person_id();
  v_ws text := public.current_workspace_id();
  v_p public.people;
  v_owner text;
  v_card public.customer_cards;
  v_had_card boolean;
  v_band text;
  v_ditto boolean := false;
  v_next text;
  v_date date;
  v_time time;
  v_revisit date;
  v_revisit_note text;
  v_move public.customer_moves;
begin
  if v_me is null or public.is_candidate() then
    raise exception 'Candidates don''t have a customer pipeline yet' using errcode = '42501';
  end if;
  select * into v_p from public.people p where p.id = p_entry_id for update;
  if not found or v_p.workspace_id is distinct from v_ws or not public.can_see_person(p_entry_id) then
    raise exception 'Contact not found' using errcode = 'P0002';
  end if;
  if v_p.biz_class not in ('contact', 'prospect', 'customer') then
    raise exception 'Only contacts move on the customer pipeline' using errcode = '22023';
  end if;
  v_owner := coalesce(v_p.owner_id, v_p.sponsor_id, v_me);

  if not public.board_card_access('customer', p_entry_id, true) then
    raise exception 'Customer pipeline for this person is view-only' using errcode = '42501';
  end if;

  v_band := case
    when p_to in ('contact', 'first_meeting', 'first_sale', 'on_ditto') then p_to
    when p_to = 'not_contacted' then 'start'
    when p_to in ('not_now', 'referral_source', 'not_interested', 'do_not_contact') then 'out'
  end;
  if v_band is null then
    select s.band into v_band from public.customer_steps s
     where s.id = p_to and s.workspace_id = v_ws
       and (s.owner_id in (select c.person_id from public.sponsor_chain(v_owner) c)
            or s.owner_id in (select public.my_chain_ids()));
  end if;
  if v_band is null then
    raise exception 'That column isn''t on this board' using errcode = '22023';
  end if;

  select * into v_card from public.customer_cards c where c.entry_id = p_entry_id for update;
  v_had_card := found;

  if p_to in ('not_now', 'referral_source', 'not_interested') then
    v_revisit := p_revisit_at;
    v_revisit_note := nullif(regexp_replace(coalesce(p_revisit_note, ''), '^[[:space:]]+|[[:space:]]+$', '', 'g'), '');
  else
    v_revisit := null;
    v_revisit_note := null;
  end if;

  if coalesce(v_card.column_id, 'not_contacted') = p_to
     and (p_to not in ('not_now', 'referral_source', 'not_interested')
          or (v_card.revisit_at is not distinct from v_revisit
              and v_card.revisit_note is not distinct from v_revisit_note)) then
    raise exception 'Already there' using errcode = '22023';
  end if;

  -- On Ditto: mark ditto_since on the unified Contact row (never duplicates the person).
  if v_band = 'on_ditto' then
    update public.people p set ditto_since = public.workspace_today(v_ws)
     where p.id = p_entry_id and p.ditto_since is null;
    v_ditto := found;
  end if;

  if nullif(trim(p_next_column), '') is not null and p_next_column <> p_to then
    v_next := p_next_column;
    v_date := p_next_step_date;
    v_time := case when p_next_step_date is not null then p_next_step_time end;
  elsif v_had_card and public.booking_kept('customer', v_owner, v_card.next_column, p_to) then
    v_next := v_card.next_column;
    v_date := v_card.next_step_date;
    v_time := v_card.next_step_time;
  end if;

  insert into public.customer_moves (id, workspace_id, entry_id, owner_id, from_column, to_column,
                                     band, moved_at, moved_by, created_customer_id, set_ditto,
                                     booking_before)
  values (coalesce(nullif(trim(p_move_id), ''), gen_random_uuid()::text), v_ws, p_entry_id,
          v_owner, case when v_had_card then v_card.column_id end, p_to, v_band, now(), v_me,
          null, v_ditto,
          jsonb_build_object('next_column', v_card.next_column,
                             'next_step_date', v_card.next_step_date,
                             'next_step_time', v_card.next_step_time,
                             'revisit_at', v_card.revisit_at,
                             'revisit_note', v_card.revisit_note))
  returning * into v_move;

  insert into public.customer_cards (entry_id, workspace_id, column_id, entered_at, next_column,
                                     next_step_date, next_step_time, revisit_at, revisit_note, updated_at)
  values (p_entry_id, v_ws, p_to, v_move.moved_at, v_next, v_date, v_time, v_revisit, v_revisit_note, now())
  on conflict (entry_id) do update
     set column_id = excluded.column_id,
         entered_at = excluded.entered_at,
         next_column = excluded.next_column,
         next_step_date = excluded.next_step_date,
         next_step_time = excluded.next_step_time,
         revisit_at = excluded.revisit_at,
         revisit_note = excluded.revisit_note,
         updated_at = now()
  returning * into v_card;

  return jsonb_build_object('move', to_jsonb(v_move), 'card', to_jsonb(v_card));
end $$;

-- ---------------------------------------------------------------------------
-- 8. Customer pipeline Conversions RPC (mirror of pipeline_person_counts)
-- ---------------------------------------------------------------------------

create function public.customer_band_index(p_band text) returns integer
language sql immutable set search_path = ''
as $$
  select case p_band
    when 'contact'       then 0
    when 'first_meeting' then 1
    when 'first_sale'    then 2
    when 'on_ditto'      then 3
    else null
  end
$$;

create function public.customer_person_counts(p_owner_ids text[], p_from date, p_to date)
returns table (owner_id text, contact integer, first_meeting integer, first_sale integer,
               on_ditto integer)
language sql stable security definer set search_path = ''
as $$
  with allowed as (
    select distinct o
      from unnest(p_owner_ids) o
     where public.pipeline_stats_visible(o)
       and (
         o = public.current_person_id()
         or exists (
           select 1 from public.stat_shares s
            where s.owner_id = o
              and s.viewer_id = public.current_person_id()
         )
         or (
           exists (
             select 1 from public.people p
              where p.id = o
                and p.workspace_id = public.current_workspace_id()
                and p.biz_class in ('apprentice', 'ibo')
           )
           and public.upline_contacts_access(o) <> 'private'
         )
         or (
           public.board_card_access('customer', o, false)
           and public.upline_contacts_access(o) <> 'private'
         )
       )
  ),
  tz as (
    select coalesce((select w.timezone from public.workspaces w
                     where w.id = public.current_workspace_id()), 'UTC') as zone
  ),
  moves as (
    select m.id, m.entry_id, m.owner_id, m.moved_at,
           public.customer_band_index(m.band) as idx
    from public.customer_moves m
    where m.workspace_id = public.current_workspace_id()
  ),
  firsts as (
    select distinct on (mv.entry_id, k.k) mv.entry_id, k.k, mv.owner_id, mv.moved_at
    from moves mv join generate_series(0, 3) as k(k) on mv.idx >= k.k
    order by mv.entry_id, k.k, mv.moved_at, mv.id
  )
  select a.o,
         count(*) filter (where f.k = 0)::integer,
         count(*) filter (where f.k = 1)::integer,
         count(*) filter (where f.k = 2)::integer,
         count(*) filter (where f.k = 3)::integer
  from allowed a
  left join firsts f on f.owner_id = a.o
    and (f.moved_at at time zone (select zone from tz))::date between p_from and p_to
  group by a.o
$$;

-- Recruiting pipeline Conversions RPC updated for upline_recruiting_access = 'private' & dedup parity.
create or replace function public.pipeline_person_counts(p_owner_ids text[], p_from date, p_to date)
returns table (owner_id text, contact integer, first_meeting integer, first_plan integer,
               registered integer)
language sql stable security definer set search_path = ''
as $$
  with allowed as (
    select distinct o
      from unnest(p_owner_ids) o
     where public.pipeline_stats_visible(o)
       and (
         o = public.current_person_id()
         or exists (
           select 1 from public.stat_shares s
            where s.owner_id = o
              and s.viewer_id = public.current_person_id()
         )
         or (
           exists (
             select 1 from public.people p
              where p.id = o
                and p.workspace_id = public.current_workspace_id()
                and p.biz_class in ('apprentice', 'ibo')
           )
           and public.upline_recruiting_access(o) <> 'private'
         )
         or (
           not exists (
             select 1 from public.people p
              where p.id = o
                and p.workspace_id = public.current_workspace_id()
                and p.biz_class in ('apprentice', 'ibo')
           )
           and public.board_card_access('recruiting', o, false)
           and public.upline_recruiting_access(o) <> 'private'
         )
       )
  ),
  tz as (
    select coalesce((select w.timezone from public.workspaces w
                     where w.id = public.current_workspace_id()), 'UTC') as zone
  ),
  moves as (
    select m.id, m.person_id, m.owner_id, m.moved_at,
           public.pipeline_milestone_index(m.milestone) as idx
    from public.pipeline_moves m
    where m.workspace_id = public.current_workspace_id()
  ),
  firsts as (
    select distinct on (mv.person_id, k.k) mv.person_id, k.k, mv.owner_id, mv.moved_at
    from moves mv join generate_series(0, 3) as k(k) on mv.idx >= k.k
    order by mv.person_id, k.k, mv.moved_at, mv.id
  )
  select a.o,
         count(*) filter (where f.k = 0)::integer,
         count(*) filter (where f.k = 1)::integer,
         count(*) filter (where f.k = 2)::integer,
         count(*) filter (where f.k = 3)::integer
  from allowed a
  left join firsts f on f.owner_id = a.o
    and (f.moved_at at time zone (select zone from tz))::date between p_from and p_to
  group by a.o
$$;

-- ---------------------------------------------------------------------------
-- 9. Update Agent Connector SQL functions to use unified public.people
-- ---------------------------------------------------------------------------

create or replace function agent_private.card_lookup(p_board text, p_id text)
returns table (board text, card_id text, person_id text, entry_id text, name text, owner_id text, workspace_id text, off_board boolean)
language sql stable set search_path = ''
as $$
  select 'recruiting'::text, p.id, p.id, null::text, p.name, coalesce(p.sponsor_id, p.owner_id), p.workspace_id,
         coalesce(c.dropped_at is not null, false)
    from public.people p
    left join public.pipeline_cards c on c.person_id = p.id
   where p_board = 'recruiting' and p.id = p_id
     and (p.biz_class = 'prospect'
          or (p.biz_class in ('contact', 'customer') and c.person_id is not null and c.dropped_at is null)
          or (p.biz_class in ('apprentice', 'ibo') and public.pipeline_registered_in_progress(p.id)))
     and public.board_card_access('recruiting', p.id, false)
  union all
  select 'customer'::text, p.id, null::text, p.id, p.name, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, false
    from public.people p
    left join public.customer_cards cc on cc.entry_id = p.id
   where p_board = 'customer' and p.id = p_id
     and (p.biz_class in ('contact', 'customer') or cc.entry_id is not null)
     and public.board_card_access('customer', p.id, false)
$$;

create or replace function agent_private.card_docs(p_boards text[], p_ids text[], p_caller text, p_workspace text, p_detail int)
returns setof jsonb
language plpgsql stable security invoker set search_path = ''
as $$
declare
  v_tz text;
begin
  select w.timezone into v_tz from public.workspaces w where w.id = p_workspace;
  return query
  with k as (
    select u.b as board, u.id, u.n from unnest(p_boards, p_ids) with ordinality u (b, id, n)
  ), cards as (
    select k.n, k.board, p.id as card_id, p.id as person_id, null::text as entry_id, p.name,
           coalesce(p.sponsor_id, p.owner_id) as owner_id,
           coalesce(
             case when p.biz_class in ('contact', 'prospect', 'customer') then public.contact_team_owner(p.id) end,
             coalesce(p.sponsor_id, p.owner_id),
             p_caller
           ) as board_owner,
           null::text as customer_id,
           case when p.biz_class in ('contact', 'prospect', 'customer')
                then coalesce(c.column_id, case when p.biz_class = 'prospect' then 'contact' else 'not_contacted' end)
                else public.pipeline_registered_card_column(p.id) end as column_id,
           (c.dropped_at is not null) as off_board
      from k
      join public.people p on k.board = 'recruiting' and p.id = k.id
           and (p.biz_class = 'prospect'
                or (p.biz_class in ('contact', 'customer') and exists (select 1 from public.pipeline_cards pc where pc.person_id = p.id and pc.dropped_at is null))
                or (p.biz_class in ('apprentice', 'ibo') and public.pipeline_registered_in_progress(p.id)))
           and public.board_card_access('recruiting', p.id, false)
      left join public.pipeline_cards c on c.person_id = p.id
    union all
    select k.n, k.board, p.id, null::text, p.id, p.name,
           coalesce(p.owner_id, p.sponsor_id),
           coalesce(public.contact_team_owner(p.id), coalesce(p.owner_id, p.sponsor_id), p_caller),
           case when p.biz_class = 'customer' then p.id else null end,
           coalesce(c.column_id, 'not_contacted'), false
      from k
      join public.people p on k.board = 'customer' and p.id = k.id
      left join public.customer_cards c on c.entry_id = p.id
     where (p.biz_class in ('contact', 'customer') or c.entry_id is not null)
       and public.board_card_access('customer', p.id, false)
  ), tk as (
    select cd.n,
           count(t.id)::int as total,
           (count(t.id) filter (where t.done))::int as done_n,
           (array_agg(t.due_date order by t.due_date + coalesce(t.due_time, time '23:59:59.999999'))
              filter (where not t.done and t.due_date is not null))[1] as nd,
           (array_agg(t.due_time order by t.due_date + coalesce(t.due_time, time '23:59:59.999999'))
              filter (where not t.done and t.due_date is not null))[1] as nt,
           array_remove(array_agg(distinct t.assignee_id) filter (where not t.done), null) as assignees
      from cards cd
      left join public.card_tasks t on (t.person_id = cd.person_id or t.entry_id = cd.entry_id)
     group by cd.n
  ), nm as (
    select * from agent_private.card_names(array(
      select x.owner_id from cards x where x.owner_id is not null
      union select x.board_owner from cards x where x.board_owner is not null
      union select a from tk, unnest(tk.assignees) a
      union select n.author_id from public.card_notes n
             where p_detail >= 2 and (n.person_id in (select x.person_id from cards x) or n.entry_id in (select x.entry_id from cards x))))
  ), own as (
    select distinct x.board, coalesce(x.board_owner, p_caller) as owner from cards x
  ), cols as (
    select o.board, o.owner, bc.id, bc.label
      from own o cross join lateral public.board_columns(o.board, o.owner) bc
  ), sn as (
    select s.pipeline, s.stage_key, s.name from public.effective_stage_names(true) s
  )
  select jsonb_strip_nulls(jsonb_build_object(
           'board', cd.board,
           'customer_id', cd.customer_id,
           'off_board', case when cd.off_board then true end,
           'next_due', case when tk.nd is null then null
                            when tk.nt is null then to_jsonb(tk.nd)
                            else to_jsonb(agent_private.fmt_local(tk.nd + tk.nt)) end,
           'timezone', case when tk.nt is not null then v_tz end))
         || jsonb_build_object(
              'person', jsonb_build_object('id', cd.card_id, 'full_name', cd.name),
              'owner', case
                         when cd.owner_id is null then null
                         when exists (select 1 from nm s where s.id = cd.owner_id)
                           then jsonb_build_object('id', cd.owner_id, 'full_name', (select s.name from nm s where s.id = cd.owner_id))
                         when cd.board_owner is not null and exists (select 1 from nm s where s.id = cd.board_owner)
                           then jsonb_build_object('id', cd.board_owner, 'full_name', (select s.name from nm s where s.id = cd.board_owner))
                         else null
                       end,
              'column', jsonb_build_object('id', cd.column_id, 'name', coalesce(
                          (select s.name from sn s where s.pipeline = cd.board and s.stage_key = cd.column_id),
                          (select l.label from cols l where l.board = cd.board and l.owner = coalesce(cd.board_owner, p_caller) and l.id = cd.column_id),
                          (select st.label from public.pipeline_steps st
                            where cd.board = 'recruiting' and st.id = cd.column_id and st.band = 'registered'
                              and st.workspace_id = p_workspace),
                          'Removed column')),
              'tasks_done', tk.done_n,
              'tasks_total', tk.total,
              'assignees', coalesce((select jsonb_agg(jsonb_build_object('id', a, 'full_name', (select s.name from nm s where s.id = a))
                                                      order by (select s.name from nm s where s.id = a), a)
                                       from unnest(tk.assignees) a), '[]'::jsonb),
              'notes_count', (select count(*)::int from public.card_notes n
                               where n.person_id = cd.person_id or n.entry_id = cd.entry_id))
         || case when p_detail >= 1 then jsonb_build_object('tasks', coalesce((
                   select jsonb_agg(x.d order by x.n)
                     from agent_private.card_task_docs(array(select t.id from public.card_tasks t
                                                              where t.person_id = cd.person_id or t.entry_id = cd.entry_id
                                                              order by t.position, t.created_at, t.id), p_workspace) with ordinality x (d, n)),
                   '[]'::jsonb)) else '{}'::jsonb end
         || case when p_detail >= 2 then jsonb_build_object(
                   'notes', coalesce((select jsonb_agg(jsonb_build_object(
                                'id', q.id,
                                'author', case when q.author_id is null then null
                                               else jsonb_build_object('id', q.author_id, 'full_name', (select s.name from nm s where s.id = q.author_id)) end,
                                'body', q.body, 'created_at', agent_private.fmt_utc(q.created_at)) order by q.created_at desc, q.id desc)
                                from (select n.* from public.card_notes n
                                       where n.person_id = cd.person_id or n.entry_id = cd.entry_id
                                       order by n.created_at desc, n.id desc limit 100) q), '[]'::jsonb),
                   'notes_truncated', (select count(*) from public.card_notes n
                                        where n.person_id = cd.person_id or n.entry_id = cd.entry_id) > 100)
                 else '{}'::jsonb end
    from cards cd
    join tk on tk.n = cd.n
   order by cd.n;
end
$$;

create or replace function agent_private.card_task_docs(p_ids text[], p_workspace text)
returns setof jsonb
language plpgsql stable set search_path = ''
as $$
declare
  v_tz text;
begin
  select w.timezone into v_tz from public.workspaces w where w.id = p_workspace;
  return query
  with ts as (
    select u.n, t.id, t.person_id, t.entry_id, t.title, t.done, t.done_at, t.done_by, t.due_date, t.due_time,
           t.assignee_id, t.position, t.created_at, t.updated_at
      from unnest(p_ids) with ordinality u (id, n)
      join public.card_tasks t on t.id = u.id
  ), nm as (
    select * from agent_private.card_names(array(select x.assignee_id from ts x where x.assignee_id is not null
                                                 union select x.done_by from ts x where x.done_by is not null))
  )
  select jsonb_strip_nulls(jsonb_build_object(
           'id', ts.id,
           'uid', ts.id || '@card-tasks.invalid',
           'summary', ts.title,
           'status', case when ts.done then 'COMPLETED' else 'NEEDS-ACTION' end,
           'done', ts.done,
           'due', case when ts.due_date is null then null
                       when ts.due_time is null then to_jsonb(ts.due_date)
                       else to_jsonb(agent_private.fmt_local(ts.due_date + ts.due_time)) end,
           'due_date', ts.due_date,
           'due_time', to_char(ts.due_time, 'HH24:MI'),
           'timezone', case when ts.due_time is not null then v_tz end,
           'due_utc', case when ts.due_time is not null
                           then agent_private.fmt_utc(agent_private.zoned_instant(ts.due_date + ts.due_time, v_tz)) end,
           'completed', agent_private.fmt_utc(ts.done_at),
           'created', agent_private.fmt_utc(ts.created_at),
           'last_modified', agent_private.fmt_utc(ts.updated_at),
           'completed_by', case when ts.done_by is not null
                                then jsonb_build_object('id', ts.done_by, 'full_name', (select s.name from nm s where s.id = ts.done_by)) end))
         || jsonb_build_object(
              'card', jsonb_build_object(
                'board', case when ts.person_id is not null then 'recruiting' else 'customer' end,
                'person', jsonb_build_object('id', coalesce(ts.person_id, ts.entry_id),
                                             'full_name', p.name)),
              'assignee', case when ts.assignee_id is null then null
                               else jsonb_build_object('id', ts.assignee_id, 'full_name', (select s.name from nm s where s.id = ts.assignee_id)) end,
              'position', ts.position)
    from ts
    left join public.people p on p.id = coalesce(ts.person_id, ts.entry_id)
   order by ts.n;
end
$$;

create or replace function public.agent_list_card_tasks(
  p_status text default 'open',
  p_due_from date default null,
  p_due_until date default null,
  p_overdue boolean default false,
  p_assigned text default 'me',
  p_person_id text default null,
  p_changed_since timestamptz default null,
  p_limit int default 50,
  p_offset int default 0
) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_status text := coalesce(nullif(btrim(coalesce(p_status, '')), ''), 'open');
  v_assigned text := coalesce(nullif(btrim(coalesce(p_assigned, '')), ''), 'me');
  v_overdue boolean := coalesce(p_overdue, false);
  v_limit int := least(greatest(coalesce(p_limit, 50), 1), 200);
  v_offset int := greatest(coalesce(p_offset, 0), 0);
  v_args jsonb;
  v_problem text;
  v_tz text;
  v_now timestamp;
  v_total int;
  v_ids text[];
  v_docs jsonb;
  v_filtered boolean;
  v_note text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  v_args := jsonb_build_object('status', v_status, 'due_from', p_due_from, 'due_until', p_due_until,
                               'overdue', v_overdue, 'assigned', v_assigned, 'person_id', p_person_id,
                               'changed_since', p_changed_since, 'limit', v_limit, 'offset', v_offset);
  if v_status not in ('open', 'done', 'all') then
    v_problem := 'status must be open, done or all.';
  elsif v_assigned not in ('me', 'team', 'all') then
    v_problem := 'assigned must be me, team or all.';
  elsif v_overdue and v_status = 'done' then
    v_problem := 'overdue means open and past due: use status open (the default) or all, or leave overdue out.';
  elsif p_due_from is not null and p_due_until is not null and p_due_until < p_due_from then
    v_problem := 'due_until must not be before due_from.';
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'list_card_tasks', v_args, 'refused: ' || v_problem);
    return jsonb_build_object('error', v_problem);
  end if;
  select w.timezone into v_tz from public.workspaces w where w.id = c.workspace_id;
  v_now := now() at time zone v_tz;

  with tx as (
    select t.id, t.done, t.due_date, t.due_time, t.assignee_id, t.position, t.created_at, t.updated_at,
           coalesce(t.person_id, t.entry_id) as card_id, t.person_id, t.entry_id,
           coalesce(cp.owner_id, cp.sponsor_id) as owner_id,
           t.due_date + coalesce(t.due_time, time '23:59:59.999999') as due_at
      from public.card_tasks t
      left join public.people cp on cp.id = coalesce(t.person_id, t.entry_id)
     where t.workspace_id = c.workspace_id
       and cp.archived_at is null
  ), hits as (
    select x.*
      from tx x
     where (v_status = 'all' or (v_status = 'open' and not x.done) or (v_status = 'done' and x.done))
       and (p_due_from is null or x.due_date >= p_due_from)
       and (p_due_until is null or x.due_date <= p_due_until)
       and (not v_overdue or (not x.done and x.due_at < v_now))
       and (v_assigned = 'all'
            or (v_assigned = 'me' and (x.assignee_id = c.person_id or (x.assignee_id is null and x.owner_id = c.person_id)))
            or (v_assigned = 'team'
                and ((x.assignee_id is not null and x.assignee_id <> c.person_id
                      and x.assignee_id in (select public.card_upline_ids()))
                     or (x.assignee_id is null and x.owner_id in (select public.card_upline_ids())))))
       and (p_person_id is null or x.card_id = p_person_id)
       and (p_changed_since is null or x.updated_at > p_changed_since)
  ), page as (
    select h.id,
           row_number() over (order by (h.due_date is null), h.due_at, h.position, h.created_at, h.id) as rn
      from hits h
     order by rn
     limit v_limit offset v_offset
  )
  select (select count(*)::int from hits), coalesce((select array_agg(g.id order by g.rn) from page g), '{}'::text[])
    into v_total, v_ids;

  select coalesce(jsonb_agg(d.doc order by d.n), '[]'::jsonb) into v_docs
    from agent_private.card_task_docs(v_ids, c.workspace_id) with ordinality d (doc, n);

  v_filtered := p_due_from is not null or p_due_until is not null or v_overdue or p_person_id is not null
                or p_changed_since is not null;
  v_note := case
    when v_total = 0 then
      'No ' || case v_status when 'open' then 'open ' when 'done' then 'done ' else '' end || 'tasks'
      || case v_assigned when 'team' then ' for your team' when 'all' then '' else ' for you' end
      || case when v_filtered then ' match those filters' else '' end || '. '
      || case when v_filtered or v_status <> 'open' or v_assigned <> 'me'
              then 'Try status all, assigned all or fewer filters. ' else '' end
      || 'Use add_card_task to add one to a card (list_cards shows the cards).'
    when jsonb_array_length(v_docs) = 0 then 'offset is past the last task (total ' || v_total || ').'
  end;
  v_out := jsonb_build_object('total', v_total, 'limit', v_limit, 'offset', v_offset, 'timezone', v_tz, 'tasks', v_docs)
           || case when v_note is null then '{}'::jsonb else jsonb_build_object('note', v_note) end;
  perform agent_private.audit(c.connection_id, 'list_card_tasks', v_args,
                              jsonb_array_length(v_docs) || ' of ' || v_total || ' rows');
  return v_out;
end
$$;

create or replace function public.agent_update_card_task(p_task_id text, p_patch jsonb) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('task_id', p_task_id, 'patch', p_patch);
  v_allowed constant text[] := array['title', 'due_date', 'due_time', 'assignee_id'];
  v_bad text;
  v_problem text;
  t record;
  v_title text;
  v_date date;
  v_time time;
  v_assignee text;
  v_owner text;
  v_old jsonb;
  v_rows int;
  v_board text;
  v_card text;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of title, due_date, due_time, assignee_id.');
  end if;
  select string_agg('"' || left(k, 40) || '"', ', ' order by k) into v_bad
    from jsonb_object_keys(p_patch) k where not (k = any (v_allowed));
  if v_bad is not null then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args,
                                left('refused: field ' || v_bad || ' is not allowed', 500));
    return jsonb_build_object('error',
      'Only title, due_date, due_time and assignee_id can be changed here; ' || v_bad || ' cannot (complete_card_task ticks a task). Nothing was changed.');
  end if;

  if p_patch ? 'title' and (jsonb_typeof(p_patch -> 'title') <> 'string'
                            or char_length(btrim(p_patch ->> 'title')) not between 1 and 200) then
    v_problem := 'title must be text of 1 to 200 characters.';
  elsif p_patch ? 'assignee_id' and jsonb_typeof(p_patch -> 'assignee_id') not in ('string', 'null') then
    v_problem := 'assignee_id must be the id of a person, or null.';
  elsif p_patch ? 'due_date' and jsonb_typeof(p_patch -> 'due_date') not in ('string', 'null') then
    v_problem := 'due_date must be a date, YYYY-MM-DD, or null.';
  elsif p_patch ? 'due_time' and jsonb_typeof(p_patch -> 'due_time') not in ('string', 'null') then
    v_problem := 'due_time must be a time, HH:MM, or null.';
  end if;
  if v_problem is null and jsonb_typeof(p_patch -> 'due_date') = 'string' then
    if (p_patch ->> 'due_date') !~ '^\d{4}-\d{2}-\d{2}$' then
      v_problem := 'due_date must be a date, YYYY-MM-DD, or null.';
    else
      begin
        v_date := (p_patch ->> 'due_date')::date;
        if v_date not between date '2000-01-01' and date '2100-01-01' then
          v_problem := 'due_date must be between 2000-01-01 and 2100-01-01.';
        end if;
      exception when others then
        v_problem := 'due_date must be a real date, YYYY-MM-DD, or null.';
      end;
    end if;
  end if;
  if v_problem is null and jsonb_typeof(p_patch -> 'due_time') = 'string' then
    if (p_patch ->> 'due_time') !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' then
      v_problem := 'due_time must be a time of day, HH:MM (24 hours), or null.';
    else
      v_time := (p_patch ->> 'due_time')::time;
    end if;
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was changed.');
  end if;

  select x.id, x.person_id, x.entry_id, x.title, x.due_date, x.due_time, x.assignee_id
    into t from public.card_tasks x where x.id = p_task_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: no such task among the visible ones');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was changed.');
  end if;
  v_board := case when t.person_id is not null then 'recruiting' else 'customer' end;
  v_card := coalesce(t.person_id, t.entry_id);
  v_owner := public.card_owner(t.person_id, t.entry_id);
  if not public.board_card_access(v_board, v_card, true) then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: not allowed to change that task');
    return jsonb_build_object('error', 'You are not allowed to change that task. Nothing was changed.');
  end if;
  v_old := agent_private.task_stamp(p_task_id);

  v_title := case when p_patch ? 'title' then btrim(p_patch ->> 'title') else t.title end;
  v_date := case when not (p_patch ? 'due_date') then t.due_date
                 when jsonb_typeof(p_patch -> 'due_date') = 'null' then null else v_date end;
  v_time := case when not (p_patch ? 'due_time') then t.due_time
                 when jsonb_typeof(p_patch -> 'due_time') = 'null' then null else v_time end;
  v_assignee := case when not (p_patch ? 'assignee_id') then t.assignee_id
                     when jsonb_typeof(p_patch -> 'assignee_id') = 'null' then null
                     else nullif(btrim(p_patch ->> 'assignee_id'), '') end;

  if v_time is not null and v_date is null then
    v_problem := 'due_time needs a due_date. To remove the due date, send due_date and due_time both as null.';
  elsif v_assignee is not null and v_assignee is distinct from t.assignee_id
        and (not (v_assignee = c.person_id or v_assignee is not distinct from v_owner)
             or not public.card_task_registered(v_assignee)) then
    v_problem := 'assignee_id must be the card''s owner' || coalesce(' (' || (select o.name from agent_private.card_names(array[v_owner]) o limit 1) || ')', '')
                 || ' or you.';
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was changed.');
  end if;

  if (v_title, v_date, v_time, v_assignee) is not distinct from (t.title, t.due_date, t.due_time, t.assignee_id) then
    select d into v_doc from agent_private.card_docs(array[v_board], array[v_card], c.person_id, c.workspace_id, 1) d;
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'nothing to change',
                                agent_private.card_stamp(v_board, v_card) || v_old, agent_private.card_stamp(v_board, v_card) || v_old);
    return v_doc || jsonb_build_object('note', 'Nothing changed: the task already has those values.');
  end if;

  update public.card_tasks x
     set title = v_title, due_date = v_date, due_time = v_time, assignee_id = v_assignee
   where x.id = p_task_id;
  get diagnostics v_rows = row_count;
  if v_rows = 0 then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: not allowed to change that task');
    return jsonb_build_object('error', 'You are not allowed to change that task. Nothing was changed.');
  end if;
  select d into v_doc from agent_private.card_docs(array[v_board], array[v_card], c.person_id, c.workspace_id, 1) d;
  perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'updated task ' || p_task_id,
                              agent_private.card_stamp(v_board, v_card) || v_old,
                              agent_private.card_stamp(v_board, v_card) || agent_private.task_stamp(p_task_id));
  return v_doc;
end
$$;

create or replace function public.agent_complete_card_task(p_task_id text, p_done boolean default true) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_done boolean := coalesce(p_done, true);
  v_args jsonb := jsonb_build_object('task_id', p_task_id, 'done', v_done);
  t record;
  v_board text;
  v_card text;
  v_rows int;
  v_note text;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  select x.id, x.person_id, x.entry_id, x.done into t from public.card_tasks x where x.id = p_task_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'complete_card_task', v_args, 'refused: no such task among the visible ones');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was changed.');
  end if;
  v_board := case when t.person_id is not null then 'recruiting' else 'customer' end;
  v_card := coalesce(t.person_id, t.entry_id);
  if not public.board_card_access(v_board, v_card, true) then
    perform agent_private.audit(c.connection_id, 'complete_card_task', v_args, 'refused: not allowed to change that task');
    return jsonb_build_object('error', 'You are not allowed to change that task. Nothing was changed.');
  end if;
  if t.done is distinct from v_done then
    update public.card_tasks x set done = v_done where x.id = p_task_id;
    get diagnostics v_rows = row_count;
    if v_rows = 0 then
      perform agent_private.audit(c.connection_id, 'complete_card_task', v_args, 'refused: not allowed to change that task');
      return jsonb_build_object('error', 'You are not allowed to change that task. Nothing was changed.');
    end if;
  else
    v_note := 'That task was already ' || case when v_done then 'done' else 'open' end || '.';
  end if;
  select d into v_doc from agent_private.card_docs(array[v_board], array[v_card], c.person_id, c.workspace_id, 1) d;
  perform agent_private.audit(c.connection_id, 'complete_card_task', v_args,
                              case when t.done is not distinct from v_done
                                   then 'task already ' || case when v_done then 'done' else 'open' end
                                   else case when v_done then 'ticked' else 'unticked' end || ' task ' || p_task_id end,
                              null,
                              agent_private.card_stamp(v_board, v_card) || agent_private.task_stamp(p_task_id));
  return v_doc
         || jsonb_build_object('task', (select e from jsonb_array_elements(v_doc -> 'tasks') e where e ->> 'id' = p_task_id))
         || case when v_note is null then '{}'::jsonb else jsonb_build_object('note', v_note) end;
end
$$;

create or replace function public.agent_list_cards(
  p_board text default 'all',
  p_person_id text default null,
  p_mine_only boolean default true,
  p_has_open_tasks boolean default null,
  p_due_from date default null,
  p_due_until date default null,
  p_overdue boolean default false,
  p_search text default null,
  p_limit int default 50,
  p_offset int default 0
) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_board text := coalesce(nullif(btrim(coalesce(p_board, '')), ''), 'all');
  v_mine boolean := coalesce(p_mine_only, true);
  v_overdue boolean := coalesce(p_overdue, false);
  v_limit int := least(greatest(coalesce(p_limit, 50), 1), 200);
  v_offset int := greatest(coalesce(p_offset, 0), 0);
  v_search text := nullif(btrim(coalesce(p_search, '')), '');
  v_args jsonb;
  v_problem text;
  v_tz text;
  v_now timestamp;
  v_post boolean;
  v_total int;
  v_all int;
  v_boards text[];
  v_ids text[];
  v_docs jsonb;
  v_filtered boolean;
  v_note text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  v_args := jsonb_build_object('board', v_board, 'person_id', p_person_id, 'mine_only', v_mine,
                               'has_open_tasks', p_has_open_tasks, 'due_from', p_due_from, 'due_until', p_due_until,
                               'overdue', v_overdue, 'search', p_search, 'limit', v_limit, 'offset', v_offset);
  if v_board not in ('recruiting', 'customer', 'all') then
    v_problem := 'board must be recruiting, customer or all.';
  elsif p_due_from is not null and p_due_until is not null and p_due_until < p_due_from then
    v_problem := 'due_until must not be before due_from.';
  elsif char_length(coalesce(p_search, '')) > 100 then
    v_problem := 'search must be at most 100 characters.';
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'list_cards', v_args, 'refused: ' || v_problem);
    return jsonb_build_object('error', v_problem);
  end if;
  select w.timezone into v_tz from public.workspaces w where w.id = c.workspace_id;
  v_now := now() at time zone v_tz;
  v_post := exists (select 1 from public.pipeline_steps s where s.band = 'registered' and s.workspace_id = c.workspace_id);

  with base as (
    select 'recruiting'::text as board, p.id as card_id, p.name, coalesce(p.sponsor_id, p.owner_id) as owner_id,
           coalesce(k.dropped_at is not null, false) as off_board
      from public.people p
      left join public.pipeline_cards k on k.person_id = p.id
     where p.archived_at is null
       and (p.biz_class = 'prospect'
            or (p.biz_class in ('contact', 'customer') and k.person_id is not null and k.dropped_at is null)
            or (v_post and p.biz_class in ('apprentice', 'ibo') and public.pipeline_registered_in_progress(p.id)))
       and p.workspace_id = c.workspace_id
       and public.board_card_access('recruiting', p.id, false)
    union all
    select 'customer', p.id, p.name, coalesce(p.owner_id, p.sponsor_id), false
      from public.people p
      left join public.customer_cards cc on cc.entry_id = p.id
     where p.archived_at is null
       and p.biz_class in ('contact', 'prospect', 'customer')
       and (p.biz_class in ('contact', 'customer') or cc.entry_id is not null)
       and p.workspace_id = c.workspace_id
       and public.board_card_access('customer', p.id, false)
  ), tk as (
    select t.person_id, t.entry_id,
           (count(*) filter (where not t.done))::int as open_n,
           min(t.due_date + coalesce(t.due_time, time '23:59:59.999999'))
             filter (where not t.done and t.due_date is not null) as nd
      from public.card_tasks t
     group by t.person_id, t.entry_id
  ), joined as (
    select b.board, b.card_id, b.name, b.owner_id, coalesce(tk.open_n, 0) as open_n, tk.nd
      from base b
      left join tk on (b.board = 'recruiting' and tk.person_id = b.card_id)
                   or (b.board = 'customer' and tk.entry_id = b.card_id)
     where not b.off_board
  ), mineable as (
    select j.* from joined j where (not v_mine) or j.owner_id = c.person_id
  ), hits as (
    select m.*
      from mineable m
     where (v_board = 'all' or m.board = v_board)
       and (p_person_id is null or m.card_id = p_person_id)
       and (p_has_open_tasks is null or (m.open_n > 0) = p_has_open_tasks)
       and (p_due_from is null or m.nd::date >= p_due_from)
       and (p_due_until is null or m.nd::date <= p_due_until)
       and (not v_overdue or m.nd < v_now)
       and (v_search is null or m.name ilike agent_private.like_pattern(v_search))
  ), page as (
    select h.board, h.card_id,
           row_number() over (order by (h.nd is null), h.nd, lower(h.name), h.name, h.board, h.card_id) as rn
      from hits h
     order by rn
     limit v_limit offset v_offset
  )
  select (select count(*)::int from hits), (select count(*)::int from mineable),
         coalesce((select array_agg(g.board order by g.rn) from page g), '{}'::text[]),
         coalesce((select array_agg(g.card_id order by g.rn) from page g), '{}'::text[])
    into v_total, v_all, v_boards, v_ids;

  select coalesce(jsonb_agg(d.doc order by d.n), '[]'::jsonb) into v_docs
    from agent_private.card_docs(v_boards, v_ids, c.person_id, c.workspace_id, 0) with ordinality d (doc, n);

  v_filtered := v_board <> 'all' or p_person_id is not null or p_has_open_tasks is not null or p_due_from is not null
                or p_due_until is not null or v_overdue or v_search is not null;
  v_note := case
    when v_total = 0 and v_all = 0 and v_mine then
      'You own no cards yet. Use mine_only false to see your team''s cards.'
    when v_total = 0 and v_all = 0 then
      'There are no cards you can see yet.'
    when v_total = 0 then
      'No card matches' || case when v_filtered then ' those filters' else '' end
      || case when v_mine then ' among the cards you own; mine_only false looks at your team''s too' else '' end || '.'
    when jsonb_array_length(v_docs) = 0 then 'offset is past the last card (total ' || v_total || ').'
  end;
  v_out := jsonb_build_object('total', v_total, 'limit', v_limit, 'offset', v_offset, 'timezone', v_tz, 'cards', v_docs)
           || case when v_note is null then '{}'::jsonb else jsonb_build_object('note', v_note) end;
  perform agent_private.audit(c.connection_id, 'list_cards', v_args,
                              jsonb_array_length(v_docs) || ' of ' || v_total || ' rows');
  return v_out;
end
$$;

create or replace function public.agent_list_pipeline_columns(p_person_id text default null) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('person_id', p_person_id);
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_p record;
  v_owner text;
  v_board_owner text;
  v_owner_name text;
  v_cols jsonb;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  if v_pid is not null then
    select p.id, p.biz_class, p.sponsor_id, p.owner_id into v_p
      from public.people p
     where p.id = v_pid
       and (
         p.biz_class in ('apprentice', 'ibo')
         or public.board_card_access('recruiting', p.id, false)
       );
    if not found then
      perform agent_private.audit(c.connection_id, 'list_pipeline_columns', v_args,
                                  'refused: no such person among the visible ones');
      return jsonb_build_object('error', 'No such person among the people you can see.');
    end if;
    v_owner := case
      when v_p.biz_class in ('contact', 'prospect', 'customer')
      then coalesce(v_p.sponsor_id, v_p.owner_id, c.person_id)
      else v_p.id
    end;
    v_board_owner := case
      when v_p.biz_class in ('contact', 'prospect', 'customer')
      then coalesce(public.contact_team_owner(v_p.id), v_owner)
      else v_owner
    end;
  else
    v_owner := c.person_id;
    v_board_owner := c.person_id;
  end if;

  select n.name into v_owner_name from agent_private.card_names(array[v_owner]) n limit 1;
  if v_owner_name is null and v_board_owner is distinct from v_owner then
    v_owner := v_board_owner;
    select n.name into v_owner_name from agent_private.card_names(array[v_owner]) n limit 1;
  end if;
  with sn as (
    select s.stage_key, s.name from public.effective_stage_names(true) s where s.pipeline = 'recruiting'
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', bc.id,
           'name', coalesce(sn.name, bc.label),
           'band', bc.band,
           'kind', bc.kind) order by bc.ord), '[]'::jsonb)
    into v_cols
    from public.board_columns('recruiting', v_board_owner) bc
    left join sn on sn.stage_key = bc.id
   where bc.band <> 'registered';

  v_out := jsonb_build_object(
    'board', 'recruiting',
    'owner', jsonb_build_object('id', v_owner, 'full_name', v_owner_name),
    'columns', v_cols);
  perform agent_private.audit(c.connection_id, 'list_pipeline_columns', v_args,
                              jsonb_array_length(v_cols) || ' columns');
  return v_out;
end
$$;

create or replace function public.agent_move_pipeline_card(p_person_id text, p_to_column text) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'to_column', p_to_column);
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_to text := nullif(btrim(coalesce(p_to_column, '')), '');
  v_p record;
  v_owner text;
  v_team_owner text;
  v_band text;
  v_card_col text;
  v_card_dropped timestamptz;
  v_had_card boolean := false;
  v_old_col text;
  v_problem text;
  v_stamp jsonb;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_pid is null or char_length(v_pid) > 100 then
    v_problem := 'person_id is required (at most 100 characters).';
  elsif v_to is null or char_length(v_to) > 100 then
    v_problem := 'to_column is required (at most 100 characters).';
  else
    select p.id, p.name, p.biz_class, p.sponsor_id, p.owner_id into v_p
      from public.people p
     where p.id = v_pid
       and (
         p.biz_class in ('apprentice', 'ibo')
         or public.board_card_access('recruiting', p.id, false)
       );
    if not found then
      v_problem := 'No such contact among the people you can see.';
    elsif v_p.biz_class not in ('contact', 'prospect', 'customer') then
      v_problem := 'Only contacts can be moved through this connector (never registered people).';
    end if;
  end if;

  if v_problem is null then
    v_owner := coalesce(v_p.sponsor_id, v_p.owner_id, c.person_id);
    v_team_owner := coalesce(public.contact_team_owner(v_pid), v_owner);
    select k.column_id, k.dropped_at into v_card_col, v_card_dropped from public.pipeline_cards k where k.person_id = v_pid;
    v_had_card := found;
    if not public.board_card_access('recruiting', v_pid, true) then
      if not v_had_card and v_p.biz_class in ('contact', 'customer')
         and not public.board_card_access('customer', v_pid, true) then
        perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args,
                                    'refused: contacts for this person are view-only');
        return jsonb_build_object('error', 'Contacts for this person are view-only. Nothing was changed.');
      else
        v_problem := 'Recruiting pipeline for this person is view-only.';
      end if;
    end if;
    if v_problem is null then
      if v_to = 'registered' then
        v_problem := 'Moving a contact to Registered (or a step after it) is not allowed through this connector: register them in the app.';
      else
        v_band := case
          when v_to in ('contact', 'first_meeting', 'first_plan') then v_to
          when v_to = 'not_contacted' then 'start'
          when v_to in ('not_now', 'referral_source', 'not_interested', 'do_not_contact') then 'out'
        end;
        if v_band is null then
          select s.band into v_band from public.pipeline_steps s
           where s.id = v_to and s.workspace_id = c.workspace_id
             and (s.owner_id in (select sc.person_id from public.sponsor_chain(v_team_owner) sc)
                  or s.owner_id in (select public.my_chain_ids()));
        end if;
        if v_band = 'registered' then
          v_problem := 'Moving a contact to Registered (or a step after it) is not allowed through this connector: register them in the app.';
        elsif v_band is null then
          v_problem := 'That column is not on this board. Use list_pipeline_columns to see the columns on the recruiting board.';
        end if;
      end if;
    end if;
  end if;

  if v_problem is null and v_had_card and v_card_dropped is not null then
    v_problem := 'That card is off the board.';
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was moved.');
  end if;

  v_old_col := case when v_had_card then v_card_col end;
  v_stamp := agent_private.card_stamp('recruiting', v_pid);

  if v_had_card and v_card_col = v_to then
    select d into v_doc from agent_private.card_docs(array['recruiting'], array[v_pid], c.person_id, c.workspace_id, 0) d;
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, 'already in ' || v_to,
                                v_stamp || jsonb_build_object('column_id', v_old_col),
                                v_stamp || jsonb_build_object('column_id', v_to));
    return v_doc || jsonb_build_object('from_column', v_old_col, 'note', 'That card is already in that column.');
  end if;

  begin
    perform public.move_pipeline_card(v_pid, v_to);
  exception when insufficient_privilege then
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was moved.');
  end;
  select d into v_doc from agent_private.card_docs(array['recruiting'], array[v_pid], c.person_id, c.workspace_id, 0) d;
  perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, 'moved to ' || v_to,
                              v_stamp || jsonb_build_object('column_id', v_old_col),
                              v_stamp || jsonb_build_object('column_id', v_to));
  return v_doc || jsonb_build_object('from_column', v_old_col);
end
$$;

create or replace function public.agent_add_customer(
  p_full_name text,
  p_phone text default null,
  p_email text default null,
  p_location text default null,
  p_notes text default null
) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_id text := gen_random_uuid()::text;
  v_args jsonb := jsonb_build_object('full_name', p_full_name, 'phone', p_phone, 'email', p_email,
                                     'location', p_location, 'notes', p_notes);
  v_problem text;
  v_out jsonb;
  v_audit jsonb;
begin
  select * into c from agent_private.ctx(true);
  if p_full_name is null or btrim(p_full_name) = '' or char_length(p_full_name) > 120 then
    v_problem := 'full_name of 1 to 120 characters is required.';
  elsif char_length(coalesce(p_phone, '')) > 40 then
    v_problem := 'phone must be at most 40 characters.';
  elsif char_length(coalesce(p_email, '')) > 200 then
    v_problem := 'email must be at most 200 characters.';
  elsif char_length(coalesce(p_location, '')) > 200 then
    v_problem := 'location must be at most 200 characters.';
  elsif char_length(coalesce(p_notes, '')) > 4000 then
    v_problem := 'notes must be at most 4000 characters.';
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'add_customer', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was added.');
  end if;

  insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, phone, email, location, notes)
  values (v_id, c.workspace_id, btrim(p_full_name), 'customer', c.person_id, c.person_id,
          nullif(btrim(coalesce(p_phone, '')), ''),
          nullif(btrim(coalesce(p_email, '')), ''),
          nullif(btrim(coalesce(p_location, '')), ''),
          nullif(btrim(coalesce(p_notes, '')), ''));

  select jsonb_build_object('id', p.id, 'full_name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id, 'owner_name', o.name),
         jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id)
    into v_out, v_audit
    from public.people p left join public.people o on o.id = p.owner_id
   where p.id = v_id;

  perform agent_private.audit(c.connection_id, 'add_customer', v_args, 'created ' || v_id, null, v_audit);
  return v_out;
end
$$;

create or replace function public.agent_update_customer(p_id text, p_patch jsonb) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('id', p_id, 'patch', p_patch);
  v_old jsonb;
  v_new jsonb;
  v_out jsonb;
  v_key text;
  v_max int;
  v_allowed constant text[] := array['full_name', 'phone', 'email', 'location', 'notes'];
begin
  select * into c from agent_private.ctx(true);
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of full_name, phone, email, location, notes.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    if not (v_key = any (v_allowed)) then
      perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: field ' || left(v_key, 40) || ' is not allowed');
      return jsonb_build_object('error',
        'Only full_name, phone, email, location and notes can be changed; "' || left(v_key, 40) || '" cannot. Nothing was changed.');
    end if;
    v_max := case v_key when 'full_name' then 120 when 'phone' then 40 when 'email' then 200
                        when 'location' then 200 else 4000 end;
    if jsonb_typeof(p_patch -> v_key) not in ('string', 'null')
       or (v_key = 'full_name' and (jsonb_typeof(p_patch -> 'full_name') <> 'string' or btrim(p_patch ->> 'full_name') = ''))
       or char_length(coalesce(p_patch ->> v_key, '')) > v_max then
      perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: bad value for ' || v_key);
      return jsonb_build_object('error',
        '"' || v_key || '" must be text of at most ' || v_max || ' characters or null (full_name cannot be empty or null). Nothing was changed.');
    end if;
  end loop;

  select jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes)
    into v_old
    from public.people p
    left join public.customer_cards cc on cc.entry_id = p.id
   where p.id = p_id
     and (p.biz_class in ('contact', 'customer') or cc.entry_id is not null)
     and public.board_card_access('customer', p.id, false);
  if v_old is null then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: no such customer among the visible ones');
    return jsonb_build_object('error', 'No such customer among your customers. Nothing was changed.');
  end if;

  update public.people p set
    name = case when p_patch ? 'full_name' then btrim(p_patch ->> 'full_name') else p.name end,
    phone = case when p_patch ? 'phone' then nullif(btrim(p_patch ->> 'phone'), '') else p.phone end,
    email = case when p_patch ? 'email' then nullif(btrim(p_patch ->> 'email'), '') else p.email end,
    location = case when p_patch ? 'location' then nullif(btrim(p_patch ->> 'location'), '') else p.location end,
    notes = case when p_patch ? 'notes' then nullif(btrim(p_patch ->> 'notes'), '') else p.notes end,
    last_updated_at = now()
   where p.id = p_id
     and public.board_card_access('customer', p.id, true)
  returning jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                               'location', p.location, 'notes', p.notes)
    into v_new;
  if v_new is null then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: not allowed to change that customer');
    return jsonb_build_object('error', 'You are not allowed to change that customer. Nothing was changed.');
  end if;

  select jsonb_build_object('id', p.id, 'full_name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id, 'owner_name', o.name)
    into v_out
    from public.people p left join public.people o on o.id = coalesce(p.owner_id, p.sponsor_id)
   where p.id = p_id;

  perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'updated ' || p_id, v_old, v_new);
  return v_out;
end
$$;

create or replace function public.agent_list_customers(
  p_mine_only boolean default true,
  p_search text default null,
  p_limit int default 50,
  p_offset int default 0
) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_mine boolean := coalesce(p_mine_only, true);
  v_limit int := least(greatest(coalesce(p_limit, 50), 1), 200);
  v_offset int := greatest(coalesce(p_offset, 0), 0);
  v_search text := nullif(btrim(coalesce(p_search, '')), '');
  v_args jsonb := jsonb_build_object('mine_only', v_mine, 'search', p_search, 'limit', v_limit, 'offset', v_offset);
  v_res jsonb;
  v_total int;
  v_all int;
  v_note text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  if char_length(coalesce(p_search, '')) > 100 then
    perform agent_private.audit(c.connection_id, 'list_customers', v_args, 'refused: search is too long');
    return jsonb_build_object('error', 'search must be at most 100 characters.');
  end if;
  with t as (
    select p.id, p.name, p.phone, p.email, p.location, coalesce(p.owner_id, p.sponsor_id) as owner_id
      from public.people p
      left join public.customer_cards cc on cc.entry_id = p.id
      left join public.customer_steps cs on cs.id = cc.column_id
     where p.archived_at is null
       and (p.biz_class = 'customer'
            or cc.column_id in ('first_sale', 'on_ditto')
            or cs.band in ('first_sale', 'on_ditto'))
       and (not v_mine or coalesce(p.owner_id, p.sponsor_id) = c.person_id)
       and public.board_card_access('customer', p.id, false)
  ), hits as (
    select * from t where v_search is null or t.name ilike agent_private.like_pattern(v_search)
  ), page as (
    select * from hits order by lower(name), name, id limit v_limit offset v_offset
  )
  select jsonb_build_object(
           'total', (select count(*) from hits),
           'all', (select count(*) from t),
           'rows', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'id', g.id, 'full_name', g.name, 'phone', g.phone, 'email', g.email,
                      'location', g.location, 'owner_id', o.id, 'owner_name', o.name)
                    order by lower(g.name), g.name, g.id)
               from page g left join public.people o on o.id = g.owner_id), '[]'::jsonb))
    into v_res;
  v_total := (v_res ->> 'total')::int;
  v_all := (v_res ->> 'all')::int;
  v_note := case
    when v_all = 0 then 'No customers yet.'
    when v_total = 0 then 'No customer matches that search.'
    when jsonb_array_length(v_res -> 'rows') = 0 then 'offset is past the last customer (total ' || v_total || ').'
  end;
  v_out := jsonb_build_object('total', v_total, 'limit', v_limit, 'offset', v_offset, 'customers', v_res -> 'rows')
           || case when v_note is null then '{}'::jsonb else jsonb_build_object('note', v_note) end;
  perform agent_private.audit(c.connection_id, 'list_customers', v_args,
                              jsonb_array_length(v_res -> 'rows') || ' of ' || v_total || ' rows');
  return v_out;
end
$$;

create or replace function public.agent_list_prospects(
  p_limit int default 50,
  p_search text default null,
  p_offset int default 0
) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_limit int := least(greatest(coalesce(p_limit, 50), 1), 200);
  v_offset int := greatest(coalesce(p_offset, 0), 0);
  v_search text := nullif(btrim(coalesce(p_search, '')), '');
  v_args jsonb := jsonb_build_object('limit', v_limit, 'search', p_search, 'offset', v_offset);
  v_res jsonb;
  v_total int;
  v_all int;
  v_note text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  if char_length(coalesce(p_search, '')) > 100 then
    perform agent_private.audit(c.connection_id, 'list_prospects', v_args, 'refused: search is too long');
    return jsonb_build_object('error', 'search must be at most 100 characters.');
  end if;
  with t as (
    select p.id, p.name, p.phone, p.email, p.location, p.notes, coalesce(p.sponsor_id, p.owner_id) as sponsor_id
      from public.people p
      left join public.pipeline_cards pc on pc.person_id = p.id
     where p.archived_at is null
       and (p.biz_class = 'prospect'
            or (p.biz_class in ('contact', 'customer') and pc.person_id is not null and pc.dropped_at is null))
       and public.board_card_access('recruiting', p.id, false)
  ), hits as (
    select * from t where v_search is null or t.name ilike agent_private.like_pattern(v_search)
  ), page as (
    select * from hits order by lower(name), name, id limit v_limit offset v_offset
  )
  select jsonb_build_object(
           'total', (select count(*) from hits),
           'all', (select count(*) from t),
           'rows', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'id', g.id, 'full_name', g.name, 'phone', g.phone, 'email', g.email,
                      'location', g.location, 'notes', g.notes,
                      'sponsor_id', s.id, 'sponsor_name', s.name)
                    order by lower(g.name), g.name, g.id)
               from page g left join public.people s on s.id = g.sponsor_id), '[]'::jsonb))
    into v_res;
  v_total := (v_res ->> 'total')::int;
  v_all := (v_res ->> 'all')::int;
  v_note := case
    when v_all = 0 then 'No prospects yet. Use add_prospect to add one; registered team members are in list_team.'
    when v_total = 0 then 'No prospect matches that search.'
    when jsonb_array_length(v_res -> 'rows') = 0 then 'offset is past the last prospect (total ' || v_total || ').'
  end;
  v_out := jsonb_build_object('total', v_total, 'limit', v_limit, 'offset', v_offset, 'prospects', v_res -> 'rows')
           || case when v_note is null then '{}'::jsonb else jsonb_build_object('note', v_note) end;
  perform agent_private.audit(c.connection_id, 'list_prospects', v_args,
                              jsonb_array_length(v_res -> 'rows') || ' of ' || v_total || ' rows');
  return v_out;
end
$$;

create or replace function public.agent_update_prospect(p_id text, p_patch jsonb) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('id', p_id, 'patch', p_patch);
  v_old jsonb;
  v_new jsonb;
  v_key text;
  v_max int;
  v_allowed constant text[] := array['name', 'phone', 'email', 'location', 'notes'];
begin
  select * into c from agent_private.ctx(true);
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of name, phone, email, location, notes.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    if not (v_key = any (v_allowed)) then
      perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: field ' || left(v_key, 40) || ' is not allowed');
      return jsonb_build_object('error',
        'Only name, phone, email, location and notes can be changed; "' || left(v_key, 40) || '" cannot. Nothing was changed.');
    end if;
    v_max := case v_key when 'name' then 120 when 'phone' then 40 when 'email' then 200
                        when 'location' then 200 else 4000 end;
    if jsonb_typeof(p_patch -> v_key) not in ('string', 'null')
       or (v_key = 'name' and (jsonb_typeof(p_patch -> 'name') <> 'string' or btrim(p_patch ->> 'name') = ''))
       or char_length(coalesce(p_patch ->> v_key, '')) > v_max then
      perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: bad value for ' || v_key);
      return jsonb_build_object('error',
        '"' || v_key || '" must be text of at most ' || v_max || ' characters or null (a name cannot be empty or null). Nothing was changed.');
    end if;
  end loop;

  select jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes)
    into v_old from public.people p
   where p.id = p_id and p.biz_class in ('contact', 'prospect', 'customer')
     and public.board_card_access('recruiting', p.id, false);
  if v_old is null then
    perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: no such prospect among the visible ones');
    return jsonb_build_object('error', 'No such prospect among the people you can see. Nothing was changed.');
  end if;

  update public.people p set
    name = case when p_patch ? 'name' then btrim(p_patch ->> 'name') else p.name end,
    phone = case when p_patch ? 'phone' then nullif(btrim(p_patch ->> 'phone'), '') else p.phone end,
    email = case when p_patch ? 'email' then nullif(btrim(p_patch ->> 'email'), '') else p.email end,
    location = case when p_patch ? 'location' then nullif(btrim(p_patch ->> 'location'), '') else p.location end,
    notes = case when p_patch ? 'notes' then p_patch ->> 'notes' else p.notes end,
    last_updated_at = now()
   where p.id = p_id and p.biz_class in ('contact', 'prospect', 'customer')
     and public.board_card_access('recruiting', p.id, true)
  returning jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                               'location', p.location, 'notes', p.notes)
    into v_new;
  if v_new is null then
    perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: not allowed to change that prospect');
    return jsonb_build_object('error', 'You are not allowed to change that prospect. Nothing was changed.');
  end if;
  perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'updated ' || p_id, v_old, v_new);
  return v_new;
end
$$;

create or replace function public.agent_get_person(p_id text) returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('id', p_id);
  r record;
  v_kind text;
  v_level int;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  select p.id, p.name, p.phone, p.email, p.location, p.notes, p.biz_class, p.business_start_date,
         p.list_tier, p.rating, p.how_known,
         public.effective_biz_class(p.biz_class, p.business_start_date) as stage,
         (select jsonb_build_object('id', s.id, 'name', s.name) from public.people s
           where s.id = case when p.biz_class in ('contact', 'prospect', 'customer')
                             then coalesce(p.owner_id, p.sponsor_id) else p.sponsor_id end) as related
    into r
    from public.people p where p.id = p_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'get_person', v_args, 'refused: no such person among the visible ones');
    return jsonb_build_object('error', 'No such person among the people you can see.');
  end if;
  v_kind := case when r.id = c.person_id then 'self'
                 when r.biz_class = 'contact' then 'contact'
                 when r.biz_class = 'prospect' then 'prospect'
                 when r.biz_class = 'customer' then 'customer'
                 else 'team' end;
  v_out := jsonb_strip_nulls(jsonb_build_object(
             'id', r.id, 'kind', v_kind, 'full_name', r.name, 'phone', r.phone,
             'email', r.email, 'location', r.location, 'notes', r.notes,
             'list_tier', r.list_tier, 'rating', r.rating, 'how_known', r.how_known));
  if v_kind in ('self', 'team') then
    v_out := v_out || jsonb_build_object('stage', r.stage, 'business_start_date', r.business_start_date);
  end if;
  if v_kind = 'team' then
    select t.level into v_level from agent_private.team(c.person_id) t where t.id = r.id;
    if v_level is not null then
      v_out := v_out || jsonb_build_object('level', v_level);
    end if;
  end if;
  v_out := v_out || jsonb_build_object(case when v_kind = 'customer' then 'owner' else 'sponsor' end, r.related);
  perform agent_private.audit(c.connection_id, 'get_person', v_args, 'viewed ' || v_kind, null,
                              jsonb_build_object('id', r.id, 'name', r.name));
  return v_out;
end
$$;

create or replace function public.agent_whoami() returns jsonb
language plpgsql set search_path = ''
as $$
declare
  c record;
  v_out jsonb;
  v_read constant text[] := array['whoami', 'list_prospects', 'list_team', 'list_customers', 'get_person',
                                  'list_upcoming_events', 'export_events_ics', 'list_learning',
                                  'list_cards', 'get_card', 'list_card_tasks',
                                  'list_pipeline_columns', 'list_check_ins'];
  v_write constant text[] := array['add_prospect', 'update_prospect', 'update_my_profile', 'log_learning',
                                   'set_event_answer', 'add_card_task', 'update_card_task', 'complete_card_task',
                                   'add_card_note', 'move_pipeline_card', 'add_customer', 'update_customer',
                                   'log_check_in'];
begin
  select * into c from agent_private.ctx(false);
  select jsonb_build_object(
           'person', jsonb_build_object(
             'id', p.id,
             'name', p.name,
             'stage', public.effective_biz_class(p.biz_class, p.business_start_date)),
           'team_role', (select m.role from public.members m
                          where m.user_id = auth.uid() and m.person_id = c.person_id limit 1),
           'team', (select w.name from public.workspaces w where w.id = c.workspace_id),
           'today', public.workspace_today(c.workspace_id),
           'access', c.access,
           'can', to_jsonb(case when c.access = 'write' then v_read || v_write else v_read end),
           'team_size', (select count(*)::int from agent_private.team(c.person_id)),
           'open_tasks', (select count(*)::int
                            from public.card_tasks t
                            left join public.people cp on cp.id = coalesce(t.person_id, t.entry_id)
                           where not t.done
                             and cp.archived_at is null
                             and (t.assignee_id = c.person_id
                                  or (t.assignee_id is null and coalesce(cp.owner_id, cp.sponsor_id) = c.person_id))))
    into v_out
    from public.people p where p.id = c.person_id;
  perform agent_private.audit(c.connection_id, 'whoami', '{}'::jsonb, 'ok');
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- 10. Lockdown EXECUTE grants (keep anon = get_invite only; triggers blocked)
-- ---------------------------------------------------------------------------

revoke all on function public.visible_team_ids() from public, anon;
grant execute on function public.visible_team_ids() to authenticated;

revoke all on function public.contact_team_owner(text) from public, anon;
grant execute on function public.contact_team_owner(text) to authenticated;

revoke all on function public.visible_person_ids() from public, anon;
grant execute on function public.visible_person_ids() to authenticated;

revoke all on function public.upline_contacts_access(text) from public, anon;
grant execute on function public.upline_contacts_access(text) to authenticated;

revoke all on function public.upline_sales_access(text) from public, anon;
grant execute on function public.upline_sales_access(text) to authenticated;

revoke all on function public.upline_recruiting_access(text) from public, anon;
grant execute on function public.upline_recruiting_access(text) to authenticated;

revoke all on function public.person_on_recruiting(text) from public, anon;
grant execute on function public.person_on_recruiting(text) to authenticated;

revoke all on function public.can_edit_contact(text, text, text) from public, anon;
grant execute on function public.can_edit_contact(text, text, text) to authenticated;

revoke all on function public.can_delete_contact(text, text) from public, anon;
grant execute on function public.can_delete_contact(text, text) to authenticated;

revoke all on function public.move_owners_all_editable(text) from public, anon;
grant execute on function public.move_owners_all_editable(text) to authenticated;

revoke all on function public.can_delete_team_member(text) from public, anon;
grant execute on function public.can_delete_team_member(text) to authenticated;

revoke all on function public.can_assign_contact_owner(text, text, text) from public, anon;
grant execute on function public.can_assign_contact_owner(text, text, text) to authenticated;

revoke all on function public.can_undo_pipeline_move(text) from public, anon;
grant execute on function public.can_undo_pipeline_move(text) to authenticated;

revoke all on function public.can_invite_person(text) from public, anon;
grant execute on function public.can_invite_person(text) to authenticated;

revoke all on function public.downline_ids(text) from public, anon;
grant execute on function public.downline_ids(text) to authenticated;

revoke all on function public.sponsor_chain(text) from public, anon;
grant execute on function public.sponsor_chain(text) to authenticated;

revoke all on function public.can_edit_person_contact(text) from public, anon;
grant execute on function public.can_edit_person_contact(text) to authenticated;

revoke all on function public.is_customer_upline(text) from public, anon;
grant execute on function public.is_customer_upline(text) to authenticated;

revoke all on function public.sales_customer_access(text, boolean) from public, anon;
grant execute on function public.sales_customer_access(text, boolean) to authenticated;

revoke all on function public.sales_can_write_customer(text) from public, anon;
grant execute on function public.sales_can_write_customer(text) to authenticated;

revoke all on function public.sales_pre_reg_access(text, boolean) from public, anon, authenticated;
grant execute on function public.sales_pre_reg_access(text, boolean) to authenticated;

revoke all on function public.downline_monthly_sales_totals() from public, anon;
grant execute on function public.downline_monthly_sales_totals() to authenticated;

revoke all on function public.customer_band_index(text) from public, anon;
grant execute on function public.customer_band_index(text) to authenticated;

revoke all on function public.customer_person_counts(text[], date, date) from public, anon;
grant execute on function public.customer_person_counts(text[], date, date) to authenticated;

revoke all on function public.pipeline_person_counts(text[], date, date) from public, anon;
grant execute on function public.pipeline_person_counts(text[], date, date) to authenticated;

revoke all on function public.move_pipeline_card(text, text, text, text, date, time, text, boolean, text, date, text) from public, anon;
grant execute on function public.move_pipeline_card(text, text, text, text, date, time, text, boolean, text, date, text) to authenticated;

revoke all on function public.move_customer_card(text, text, text, text, text, date, time, date, text) from public, anon;
grant execute on function public.move_customer_card(text, text, text, text, text, date, time, date, text) to authenticated;

revoke all on function public.convert_card_followups() from public, anon, authenticated;

revoke all on function public.card_upline_ids() from public, anon;
grant execute on function public.card_upline_ids() to authenticated;

revoke all on function public.list_entry_visible(text) from public, anon;
grant execute on function public.list_entry_visible(text) to authenticated;

revoke all on function public.card_entry_ids() from public, anon;
grant execute on function public.card_entry_ids() to authenticated;

revoke all on function public.card_owner(text, text) from public, anon;
grant execute on function public.card_owner(text, text) to authenticated;

revoke all on function public.step_card_owner(text, text) from public, anon;
grant execute on function public.step_card_owner(text, text) to authenticated;

revoke all on function public.step_card_visible(text, text) from public, anon;
grant execute on function public.step_card_visible(text, text) to authenticated;

revoke all on function public.board_card_access(text, text, boolean) from public, anon;
grant execute on function public.board_card_access(text, text, boolean) to authenticated;

revoke all on function public.board_move_visible(text, text) from public, anon;
grant execute on function public.board_move_visible(text, text) to authenticated;

revoke all on function public.board_columns(text, text) from public, anon;
grant execute on function public.board_columns(text, text) to authenticated;

revoke all on function public.can_own_list(text) from public, anon;
grant execute on function public.can_own_list(text) to authenticated;

revoke all on function public.person_workspace(text) from public, anon;
grant execute on function public.person_workspace(text) to authenticated;

revoke all on function public.has_paid(text, text) from public, anon;
grant execute on function public.has_paid(text, text) to authenticated;

revoke all on function public.customer_move_is_latest(text) from public, anon;
grant execute on function public.customer_move_is_latest(text) to authenticated;

revoke all on function public.pipeline_move_is_latest(text) from public, anon;
grant execute on function public.pipeline_move_is_latest(text) to authenticated;

revoke all on function public.get_invite(text) from public;
grant execute on function public.get_invite(text) to anon, authenticated;

revoke all on function public.accept_invite(text) from public, anon, authenticated;
grant execute on function public.accept_invite(text) to authenticated;

revoke all on function public.agent_list_card_tasks(text, date, date, boolean, text, text, timestamptz, int, int) from public, anon, service_role;
grant execute on function public.agent_list_card_tasks(text, date, date, boolean, text, text, timestamptz, int, int) to authenticated;

revoke all on function public.agent_update_card_task(text, jsonb) from public, anon, service_role;
grant execute on function public.agent_update_card_task(text, jsonb) to authenticated;

revoke all on function public.agent_complete_card_task(text, boolean) from public, anon, service_role;
grant execute on function public.agent_complete_card_task(text, boolean) to authenticated;

revoke all on function public.agent_list_cards(text, text, boolean, boolean, date, date, boolean, text, int, int) from public, anon, service_role;
grant execute on function public.agent_list_cards(text, text, boolean, boolean, date, date, boolean, text, int, int) to authenticated;

revoke all on function public.agent_list_pipeline_columns(text) from public, anon, service_role;
grant execute on function public.agent_list_pipeline_columns(text) to authenticated;

revoke all on function public.agent_move_pipeline_card(text, text) from public, anon, service_role;
grant execute on function public.agent_move_pipeline_card(text, text) to authenticated;

revoke all on function public.agent_add_customer(text, text, text, text, text) from public, anon, service_role;
grant execute on function public.agent_add_customer(text, text, text, text, text) to authenticated;

revoke all on function public.agent_update_customer(text, jsonb) from public, anon, service_role;
grant execute on function public.agent_update_customer(text, jsonb) to authenticated;

revoke all on function public.agent_list_customers(boolean, text, int, int) from public, anon, service_role;
grant execute on function public.agent_list_customers(boolean, text, int, int) to authenticated;

revoke all on function public.agent_list_prospects(int, text, int) from public, anon, service_role;
grant execute on function public.agent_list_prospects(int, text, int) to authenticated;

revoke all on function public.agent_update_prospect(text, jsonb) from public, anon, service_role;
grant execute on function public.agent_update_prospect(text, jsonb) to authenticated;

revoke all on function public.agent_get_person(text) from public, anon, service_role;
grant execute on function public.agent_get_person(text) to authenticated;

revoke all on function public.agent_whoami() from public, anon, service_role;
grant execute on function public.agent_whoami() to authenticated;

revoke all on function public.people_guard() from public, anon, authenticated;
revoke all on function public.people_after_demote() from public, anon, authenticated;
revoke all on function public.people_before_delete() from public, anon, authenticated;
revoke all on function public.sales_attribute() from public, anon, authenticated;
revoke all on function public.referral_guard() from public, anon, authenticated;
revoke all on function public.invites_for_person() from public, anon, authenticated;
revoke all on function public.pipeline_cards_guard() from public, anon, authenticated;
revoke all on function public.customer_cards_guard() from public, anon, authenticated;
revoke all on function public.card_notes_guard() from public, anon, authenticated;
revoke all on function public.card_tasks_guard() from public, anon, authenticated;
revoke all on function public.customer_moves_after_delete() from public, anon, authenticated;
revoke all on function public.pipeline_moves_after_delete() from public, anon, authenticated;
revoke all on function public.pipeline_step_cancellations_after_insert() from public, anon, authenticated;

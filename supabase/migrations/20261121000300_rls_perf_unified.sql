-- Fork port of upstream 20261121000300_rls_perf_unified.sql; existing hosted migrations remain unchanged.
-- Set-based RLS helpers and indexes for unified contacts board moves.
-- Replaces per-row recursive scalar checks on pipeline_moves and customer_moves
-- SELECT policies (tables written only via SECURITY DEFINER RPCs, never client
-- INSERT ... RETURNING) with a single-pass set-returning InitPlan function so
-- thousands of move rows query in ~10-30ms instead of timing out at 6-8s, while
-- preserving exact visibility and upline_privacy parity.

create index if not exists pipeline_moves_ws_person_owner_idx
  on public.pipeline_moves (workspace_id, person_id, owner_id);

create index if not exists customer_moves_ws_entry_owner_idx
  on public.customer_moves (workspace_id, entry_id, owner_id);

create index if not exists pipeline_step_cancellations_ws_board_card_owner_idx
  on public.pipeline_step_cancellations (workspace_id, board, card_id, owner_id);

create index if not exists sales_ws_customer_person_idx
  on public.sales (workspace_id, customer_id, person_id);

create index if not exists people_ws_owner_sponsor_class_idx
  on public.people (workspace_id, owner_id, sponsor_id, biz_class);

-- Pure single-pass set-returning visibility helper matching board_move_visible(p_kind, id)
-- for 'recruiting' and 'customer' without any per-row scalar function invocation.
create or replace function public.visible_board_move_ids(p_kind text) returns setof text
language sql stable security definer set search_path = ''
as $$
  with recursive me as materialized (
    select m.person_id, m.workspace_id, app_private.chat_eligible(m.person_id) as has_team
      from public.members m
     where m.user_id = auth.uid()
     order by m.joined_at, m.workspace_id
     limit 1
  ),
  team (id) as materialized (
    select vt.id from public.visible_team_ids() as vt(id)
  ),
  priv as materialized (
    select u.person_id, u.contacts_access, u.recruiting_access
      from public.upline_privacy u
      cross join me
     where u.workspace_id = me.workspace_id
  ),
  active_rec as materialized (
    select pc.person_id
      from public.pipeline_cards pc
      cross join me
     where pc.workspace_id = me.workspace_id
       and pc.dropped_at is null
  ),
  contacts (id, biz_class, contacts_ok, recruiting_ok, path) as (
    select c.id,
           c.biz_class,
           (
             coalesce(c.owner_id, c.sponsor_id) = me.person_id
             or coalesce(po.contacts_access, 'edit') <> 'private'
           ) as contacts_ok,
           (
             coalesce(c.owner_id, c.sponsor_id) = me.person_id
             or coalesce(po.recruiting_access, 'edit') <> 'private'
           ) as recruiting_ok,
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
           coalesce(c.owner_id, c.sponsor_id) in (select t.id from team t)
           and (
             coalesce(po.contacts_access, 'edit') <> 'private'
             or coalesce(po.recruiting_access, 'edit') <> 'private'
           )
         )
       )
    union all
    select c.id,
           c.biz_class,
           (
             k.contacts_ok
             and (k.id = me.person_id or coalesce(pk.contacts_access, 'edit') <> 'private')
           ) as contacts_ok,
           (
             k.recruiting_ok
             and (k.id = me.person_id or coalesce(pk.recruiting_access, 'edit') <> 'private')
           ) as recruiting_ok,
           k.path || c.id
      from public.people c
      join contacts k
        on (c.owner_id = k.id or (c.owner_id is null and c.sponsor_id = k.id))
      cross join me
      left join priv pk on pk.person_id = k.id
     where me.has_team
       and c.workspace_id = me.workspace_id
       and c.biz_class in ('contact', 'prospect', 'customer')
       and not (c.id = any(k.path))
       and (
         (k.contacts_ok and (k.id = me.person_id or coalesce(pk.contacts_access, 'edit') <> 'private'))
         or (k.recruiting_ok and (k.id = me.person_id or coalesce(pk.recruiting_access, 'edit') <> 'private'))
       )
  ),
  rec_contacts as materialized (
    select id, biz_class, contacts_ok, recruiting_ok from contacts
  ),
  allowed_rec_cards as materialized (
    select t.id from team t
    union
    select c.id
      from rec_contacts c
     where c.recruiting_ok
       and (
         c.biz_class = 'prospect'
         or c.contacts_ok
         or c.id in (select ar.person_id from active_rec ar)
       )
  ),
  allowed_cust_cards as materialized (
    select c.id from rec_contacts c where c.contacts_ok
  ),
  allowed_missing_rec_owners as materialized (
    select t.id
      from team t
      cross join me
      left join priv p on p.person_id = t.id
     where t.id = me.person_id or coalesce(p.recruiting_access, 'edit') <> 'private'
    union
    select c.id
      from rec_contacts c
      cross join me
      left join priv p on p.person_id = c.id
     where c.recruiting_ok
       and (c.id = me.person_id or coalesce(p.recruiting_access, 'edit') <> 'private')
  ),
  allowed_missing_cust_owners as materialized (
    select t.id
      from team t
      cross join me
      left join priv p on p.person_id = t.id
     where t.id = me.person_id or coalesce(p.contacts_access, 'edit') <> 'private'
    union
    select c.id
      from rec_contacts c
      cross join me
      left join priv p on p.person_id = c.id
     where c.contacts_ok
       and (c.id = me.person_id or coalesce(p.contacts_access, 'edit') <> 'private')
  ),
  existing_people as materialized (
    select pe.id
      from public.people pe
      cross join me
     where pe.workspace_id = me.workspace_id
  )
  select pm.id
    from public.pipeline_moves pm
    cross join me
   where p_kind = 'recruiting'
     and me.has_team
     and pm.workspace_id = me.workspace_id
     and (
       (
         pm.person_id <> me.person_id
         and pm.person_id in (select arc.id from allowed_rec_cards arc)
       )
       or (
         (pm.person_id is null or pm.person_id not in (select ep.id from existing_people ep))
         and pm.owner_id in (select amro.id from allowed_missing_rec_owners amro)
       )
     )
  union all
  select cm.id
    from public.customer_moves cm
    cross join me
   where p_kind = 'customer'
     and me.has_team
     and cm.workspace_id = me.workspace_id
     and (
       cm.entry_id in (select acc.id from allowed_cust_cards acc)
       or (
         (cm.entry_id is null or cm.entry_id not in (select ep.id from existing_people ep))
         and cm.owner_id in (select amco.id from allowed_missing_cust_owners amco)
       )
     )
$$;

revoke all on function public.visible_board_move_ids(text) from public, anon;
grant execute on function public.visible_board_move_ids(text) to authenticated;

drop policy if exists "read moves of your team" on public.pipeline_moves;
create policy "read moves of your team" on public.pipeline_moves
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and id in (select public.visible_board_move_ids('recruiting'))
  );

drop policy if exists "read customer moves of your team" on public.customer_moves;
create policy "read customer moves of your team" on public.customer_moves
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and id in (select public.visible_board_move_ids('customer'))
  );

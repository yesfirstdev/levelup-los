-- Fork port of upstream 20261120000100_security_hardening.sql; existing hosted migrations remain unchanged.
-- Security hardening (Phase 1 audit):
--   1. Revoke EXECUTE from PUBLIC and anon on every non-extension function in
--      public except public.get_invite(text), and revoke authenticated EXECUTE
--      from trigger functions.
--   2. Fix pair_includes_caller() so unauthenticated anon callers (who also
--      have auth.uid() is null) cannot bypass the caller check.
--   3. Scope downline_ids() and internal SECURITY DEFINER lookup helpers to
--      the caller's workspace/visibility when invoked by authenticated users.
--   4. Align chat-media storage upload policy with message posting rules
--      (announcements posting permission + dm_open block check).
--   5. Set statement_timeout on agent_connector (matching authenticated) and
--      enforce the 10-connection cap in agent_private.connector_redeem.

-- ---------------------------------------------------------------------------
-- 1. Trusted DB role helper (distinguishes postgres/service_role from anon)
-- ---------------------------------------------------------------------------

-- Inside a SECURITY DEFINER function owned by postgres, current_user is always
-- 'postgres'. Reading the active role GUC (falling back to session_user when
-- unset/'none') identifies whether the outer caller is a trusted DB role
-- (seed, migration, pgTAP superuser, service_role) versus anon/authenticated.
create function public.is_service_caller() returns boolean
language sql stable security definer set search_path = ''
as $$
  select coalesce(nullif(current_setting('role', true), 'none'), session_user)
         in ('postgres', 'service_role', 'supabase_admin')
$$;

-- ---------------------------------------------------------------------------
-- 2. Harden pair_includes_caller and downline_ids
-- ---------------------------------------------------------------------------

create or replace function public.pair_includes_caller(a text, b text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select public.is_service_caller()
      or (auth.uid() is not null and public.current_person_id() in (a, b))
$$;

create or replace function app_private.downline_ids(p_root text) returns setof text
language sql stable security definer set search_path = ''
as $$
  with recursive team (id) as (
    select p.id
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
    union
    select c.id
    from public.people c
    join team t on c.sponsor_id = t.id
    where c.biz_class <> 'customer'
  )
  select id from team
$$;

-- ---------------------------------------------------------------------------
-- 3. Scope cross-workspace SECURITY DEFINER lookup helpers
-- ---------------------------------------------------------------------------

create or replace function app_private.person_workspace(p_person_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select p.workspace_id
  from public.people p
  where p.id = p_person_id
    and (public.is_service_caller() or p.workspace_id = public.current_workspace_id())
$$;

create or replace function app_private.chat_eligible(p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1
    from public.members m
    join public.people p on p.id = m.person_id
    where m.person_id = p_person_id
      and (public.is_service_caller() or p.workspace_id = public.current_workspace_id())
      and (m.role = 'leader'
        or public.effective_biz_class(p.biz_class, p.business_start_date) in ('apprentice', 'ibo'))
  )
$$;

create or replace function app_private.conversation_kind(p_conversation_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select c.kind
  from public.conversations c
  where c.id = p_conversation_id
    and (public.is_service_caller() or c.workspace_id = public.current_workspace_id())
$$;

create or replace function app_private.conversation_workspace(p_conversation_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select c.workspace_id
  from public.conversations c
  where c.id = p_conversation_id
    and (public.is_service_caller() or c.workspace_id = public.current_workspace_id())
$$;

create or replace function app_private.is_team_chat(p_conversation_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select coalesce((
    select c.kind in ('announcements', 'main') or (c.kind = 'group' and c.pinned)
    from public.conversations c
    where c.id = p_conversation_id
      and (public.is_service_caller() or c.workspace_id = public.current_workspace_id())
  ), false)
$$;

create or replace function app_private.message_conversation_id(p_message_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select m.conversation_id
  from public.messages m
  join public.conversations c on c.id = m.conversation_id
  where m.id = p_message_id
    and (public.is_service_caller() or c.workspace_id = public.current_workspace_id())
$$;

create or replace function app_private.message_author_id(p_message_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select m.author_id
  from public.messages m
  join public.conversations c on c.id = m.conversation_id
  where m.id = p_message_id
    and (public.is_service_caller() or c.workspace_id = public.current_workspace_id())
$$;

create or replace function app_private.cost_owner(p_cost_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select sc.owner_id
  from public.shared_costs sc
  where sc.id = p_cost_id
    and (public.is_service_caller() or sc.workspace_id = public.current_workspace_id())
$$;

create or replace function app_private.cost_workspace(p_cost_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select sc.workspace_id
  from public.shared_costs sc
  where sc.id = p_cost_id
    and (public.is_service_caller() or sc.workspace_id = public.current_workspace_id())
$$;

create or replace function app_private.has_paid(p_cost_id text, p_person_id text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1
    from public.payments pay
    join public.shared_costs sc on sc.id = pay.cost_id
    where pay.cost_id = p_cost_id
      and pay.person_id = p_person_id
      and (public.is_service_caller() or sc.workspace_id = public.current_workspace_id())
  )
$$;

create or replace function app_private.event_workspace(p_event_id text) returns text
language sql stable security definer set search_path = ''
as $$
  select e.workspace_id
  from public.events e
  where e.id = p_event_id
    and (public.is_service_caller() or e.workspace_id = public.current_workspace_id())
$$;

-- ---------------------------------------------------------------------------
-- 4. Lock down function EXECUTE privileges for PUBLIC and anon
-- ---------------------------------------------------------------------------

do $$
declare
  r record;
  v_sig text;
  v_auth_had boolean;
begin
  for r in
    select p.oid, p.proname, p.prorettype = 'trigger'::regtype as is_trig
    from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public'
      and not exists (
        select 1 from pg_depend d where d.objid = p.oid and d.deptype = 'e'
      )
  loop
    v_sig := format('public.%I(%s)', r.proname, pg_get_function_identity_arguments(r.oid));
    if r.proname = 'get_invite' and pg_get_function_identity_arguments(r.oid) = 'p_token text' then
      -- Pre-auth invite preview: explicitly granted to anon and authenticated.
      execute format('revoke all on function %s from public', v_sig);
      execute format('grant execute on function %s to anon, authenticated', v_sig);
    elsif r.is_trig then
      execute format('revoke all on function %s from public, anon, authenticated', v_sig);
    else
      v_auth_had := has_function_privilege('authenticated', r.oid, 'EXECUTE');
      execute format('revoke all on function %s from public, anon', v_sig);
      if v_auth_had then
        execute format('grant execute on function %s to authenticated', v_sig);
      end if;
    end if;
  end loop;
end
$$;

-- ---------------------------------------------------------------------------
-- 5. Align chat-media upload policy with message posting rules
-- ---------------------------------------------------------------------------

drop policy "chat media: members upload" on storage.objects;
create policy "chat media: members upload" on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'chat-media'
    and (storage.foldername(name))[1] in (select public.my_conversation_ids())
    and (app_private.conversation_kind((storage.foldername(name))[1]) <> 'announcements'
         or (select public.is_moderator_or_leader()))
    and app_private.dm_open((storage.foldername(name))[1])
  );

-- ---------------------------------------------------------------------------
-- 6. Agent connector timeout & 10-connection cap on pairing redeem
-- ---------------------------------------------------------------------------

alter role agent_connector set statement_timeout = '8s';

create or replace function agent_private.connector_redeem(p_code_hash text, p_key_hash text, p_label text)
returns table (connection_id uuid, access text, person_name text, workspace_name text, created_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v public.agent_pairings;
  a record;
  v_active int;
  v_conn public.agent_connections;
begin
  if not agent_private.via_connector() then
    raise exception 'only the connector role may call this' using errcode = '42501';
  end if;
  select * into v from public.agent_pairings p
   where p.code_hash = p_code_hash and p.used_at is null and p.expires_at > now()
   for update;
  if not found then
    return;
  end if;
  select * into a from agent_private.access_for(v.user_id);
  if not coalesce(a.allowed, false) or a.person_id is distinct from v.person_id
     or a.workspace_id is distinct from v.workspace_id then
    return;
  end if;
  -- Enforce the same 10-active-connection limit as OAuth redemption so
  -- multiple pending pairing codes cannot bypass the cap.
  perform 1 from public.members m
   where m.user_id = v.user_id and m.workspace_id = v.workspace_id
   for update;
  select count(*) into v_active from public.agent_connections c
   where c.user_id = v.user_id and c.revoked_at is null;
  if v_active >= 10 then
    return;
  end if;
  update public.agent_pairings p set used_at = now() where p.id = v.id;
  insert into public.agent_connections (user_id, person_id, workspace_id, label, key_hash, access)
  values (v.user_id, v.person_id, v.workspace_id, p_label, p_key_hash, v.access)
  returning * into v_conn;
  return query
    select v_conn.id, v_conn.access,
           (select p.name from public.people p where p.id = v_conn.person_id),
           (select w.name from public.workspaces w where w.id = v_conn.workspace_id),
           v_conn.created_at;
end
$$;
revoke all on function agent_private.connector_redeem(text, text, text) from public, anon, authenticated;
grant execute on function agent_private.connector_redeem(text, text, text) to agent_connector;

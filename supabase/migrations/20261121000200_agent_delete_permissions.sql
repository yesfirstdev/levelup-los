-- Fork port of upstream 20261121000200_agent_delete_permissions.sql; existing hosted migrations remain unchanged.
-- Milestone 5: Connected Agent Delete Permissions, 3-Level Live Access & 4h Downline Grant
--
-- Requirements (A1-A5 + F17/F18):
--   * A1: Expand access levels to ('read', 'write', 'delete') across agent_pairings,
--     agent_connections, agent_oauth_codes, OAuth scopes (crm:read/write/delete),
--     plus live owner-only set_agent_connection_access(p_id, p_access).
--   * A4: Add downline_write_until timestamptz to agent_connections (NULL/OFF by default),
--     strictly capped at 4 hours (240 minutes) in trigger & set_agent_connection_downline_grant RPC,
--     and enforced against now() in SQL via agent_private.require_target_ownership_or_downline_grant().
--     Downline grant NEVER overrides upline_privacy or RLS.
--   * A5: Reversible Contact Archive tools (archive_contact / delete_contact, restore_contact,
--     list_archived_contacts), never hard-deleting people or cascading sales/PV, and strictly
--     refusing self, team members (apprentice/ibo), or contacts with a login in public.members.
--   * A2/A3/F17: Full-parity management/delete tools (delete_card_task, delete_card_note,
--     delete_check_in, delete_learning, list_sales, log_sale, update_sale, delete_sale,
--     create_event, update_event, delete_event, list_customer_columns, move_customer_card,
--     undo_pipeline_move, undo_customer_move), plus unified contact fields (list_tier, rating,
--     how_known, revisit_at, revisit_note) and archived contact exclusion on card_lookup.

-- ---------------------------------------------------------------------------
-- 1. Schema: 3-level access constraints & 4h-capped downline_write_until
-- ---------------------------------------------------------------------------

do $$
declare
  r record;
begin
  for r in
    select conrelid::regclass as tbl, conname
      from pg_constraint
     where conrelid in (
       'public.agent_pairings'::regclass,
       'public.agent_connections'::regclass,
       'public.agent_oauth_codes'::regclass
     )
       and contype = 'c'
       and pg_get_constraintdef(oid) ~ '\maccess\M'
  loop
    execute format('alter table %s drop constraint %I', r.tbl, r.conname);
  end loop;
end $$;

alter table public.agent_pairings
  add constraint agent_pairings_access_check
  check (access in ('read', 'write', 'delete'));

alter table public.agent_connections
  add constraint agent_connections_access_check
  check (access in ('read', 'write', 'delete'));

alter table public.agent_oauth_codes
  add constraint agent_oauth_codes_access_check
  check (access in ('read', 'write', 'delete'));

alter table public.agent_connections
  add column if not exists downline_write_until timestamptz;

comment on column public.agent_connections.downline_write_until is
  'Optional time-boxed downline write/delete grant (max 4 hours, NULL/OFF by default). Never overrides upline_privacy.';

grant select (downline_write_until) on public.agent_connections to authenticated;

create or replace function agent_private.agent_connections_guard_downline_grant() returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.downline_write_until is not null
     and (tg_op = 'INSERT' or new.downline_write_until is distinct from old.downline_write_until)
     and new.downline_write_until > now() + interval '4 hours' + interval '2 seconds' then
    raise exception 'Downline grant cannot exceed 4 hours.' using errcode = '22023';
  end if;
  return new;
end
$$;

revoke all on function agent_private.agent_connections_guard_downline_grant()
  from public, anon, authenticated, service_role;

drop trigger if exists agent_connections_downline_grant_cap on public.agent_connections;
create trigger agent_connections_downline_grant_cap
  before insert or update of downline_write_until on public.agent_connections
  for each row execute function agent_private.agent_connections_guard_downline_grant();

-- ---------------------------------------------------------------------------
-- 2. Access guards, ownership / downline grant helpers, pairing & live RPCs
-- ---------------------------------------------------------------------------

create or replace function agent_private.ctx(p_required text)
returns table (
  connection_id uuid,
  person_id text,
  workspace_id text,
  access text,
  downline_write_until timestamptz
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_id uuid;
  c public.agent_connections;
  a record;
  v_req_rank int;
  v_conn_rank int;
begin
  if not agent_private.via_connector() then
    raise exception 'agent functions can only be called through the connector' using errcode = '42501';
  end if;
  begin
    v_id := nullif(current_setting('app.agent_connection_id', true), '')::uuid;
  exception when others then
    v_id := null;
  end;
  if v_id is null then
    raise exception 'agent functions can only be called through the connector' using errcode = '42501';
  end if;
  select * into c from public.agent_connections k
   where k.id = v_id
     and k.user_id = auth.uid()
     and k.revoked_at is null
     and (k.expires_at is null or k.expires_at > now());
  if not found then
    raise exception 'agent connection is not active' using errcode = '28000';
  end if;
  select * into a from agent_private.access_for(auth.uid());
  if a.person_id is distinct from c.person_id or a.workspace_id is distinct from c.workspace_id then
    raise exception 'agent connection no longer matches this login''s person' using errcode = '42501';
  end if;
  if not coalesce(a.allowed, false) then
    raise exception '%', agent_private.access_message(a.reason) using errcode = '42501';
  end if;

  v_req_rank := case coalesce(p_required, 'read')
    when 'read' then 1
    when 'write' then 2
    when 'delete' then 3
    else 99
  end;
  v_conn_rank := case c.access
    when 'read' then 1
    when 'write' then 2
    when 'delete' then 3
    else 0
  end;
  if v_conn_rank < v_req_rank then
    if p_required = 'delete' then
      raise exception 'This connection does not have delete access' using errcode = '42501';
    else
      raise exception 'this connection is read-only' using errcode = '42501';
    end if;
  end if;

  connection_id := c.id;
  person_id := c.person_id;
  workspace_id := c.workspace_id;
  access := c.access;
  downline_write_until := c.downline_write_until;
  return next;
end
$$;

create or replace function agent_private.ctx(p_write boolean)
returns table (connection_id uuid, person_id text, workspace_id text, access text)
language sql
volatile
security definer
set search_path = ''
as $$
  select x.connection_id, x.person_id, x.workspace_id, x.access
    from agent_private.ctx(case when coalesce(p_write, false) then 'write' else 'read' end) x
$$;

-- Only called after confirming caller can see p_person_id in public.people (zero oracle).
create or replace function agent_private.person_has_login(p_person_id text) returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (select 1 from public.members m where m.person_id = p_person_id)
$$;

create or replace function agent_private.target_owner_id(p_person_id text) returns text
language sql
stable
security invoker
set search_path = ''
as $$
  select case
    when p.biz_class in ('contact', 'prospect', 'customer')
    then coalesce(public.contact_team_owner(p.id), p.owner_id, p.sponsor_id)
    else p.id
  end
  from public.people p
  where p.id = p_person_id
$$;

create or replace function agent_private.require_target_ownership_or_downline_grant(p_owner_id text) returns boolean
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
begin
  select * into c from agent_private.ctx('read');
  if p_owner_id is not distinct from c.person_id then
    return true;
  end if;
  if c.downline_write_until is not null and c.downline_write_until > now() then
    return true;
  end if;
  raise exception 'Downline write permission is not active for this connection' using errcode = '42501';
end
$$;

revoke all on function
  agent_private.ctx(text),
  agent_private.ctx(boolean),
  agent_private.person_has_login(text),
  agent_private.target_owner_id(text),
  agent_private.require_target_ownership_or_downline_grant(text)
  from public, anon, service_role;

grant execute on function
  agent_private.ctx(text),
  agent_private.ctx(boolean),
  agent_private.person_has_login(text),
  agent_private.target_owner_id(text),
  agent_private.require_target_ownership_or_downline_grant(text)
  to authenticated;

create or replace function public.create_agent_pairing(p_access text default 'write') returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  a record;
  v_alphabet constant text := 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  v_bytes bytea;
  v_code text := '';
  v_expires timestamptz := now() + interval '10 minutes';
  i int;
begin
  if v_uid is null then
    raise exception 'not signed in' using errcode = '28000';
  end if;
  if p_access is null or p_access not in ('read', 'write', 'delete') then
    raise exception 'access must be read, write or delete' using errcode = '22023';
  end if;
  select * into a from agent_private.access_for(v_uid);
  if not coalesce(a.allowed, false) then
    raise exception '%', agent_private.access_message(a.reason) using errcode = '42501';
  end if;
  if (select count(*) from public.agent_pairings
       where user_id = v_uid and used_at is null and expires_at > now()) >= 5 then
    raise exception 'Too many unused pairing codes: use them or wait for them to expire' using errcode = '54000';
  end if;
  if (select count(*) from public.agent_connections
       where user_id = v_uid and revoked_at is null) >= 10 then
    raise exception 'Too many connected agents: disconnect one first' using errcode = '54000';
  end if;

  v_bytes := extensions.gen_random_bytes(16);
  for i in 0..15 loop
    v_code := v_code || substr(v_alphabet, (get_byte(v_bytes, i) & 31) + 1, 1);
  end loop;

  insert into public.agent_pairings (code_hash, user_id, person_id, workspace_id, access, expires_at)
  values (encode(sha256(convert_to(v_code, 'utf8')), 'hex'), v_uid, a.person_id, a.workspace_id, p_access, v_expires);

  return jsonb_build_object(
    'code', substr(v_code, 1, 4) || '-' || substr(v_code, 5, 4) || '-' || substr(v_code, 9, 4) || '-' || substr(v_code, 13, 4),
    'expires_at', v_expires,
    'access', p_access);
end
$$;

create or replace function public.create_agent_oauth_code(
  p_client_id text,
  p_redirect_uri text,
  p_code_challenge text,
  p_code_challenge_method text default 'S256',
  p_access text default 'write',
  p_resource text default null
) returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  a record;
  v_client public.agent_oauth_clients;
  v_code text;
  v_expires timestamptz := now() + interval '10 minutes';
  v_resource text := nullif(btrim(coalesce(p_resource, '')), '');
begin
  if v_uid is null then
    raise exception 'not signed in' using errcode = '28000';
  end if;
  if p_code_challenge_method is distinct from 'S256' then
    raise exception 'PKCE S256 is required' using errcode = '22023';
  end if;
  if p_code_challenge is null or p_code_challenge !~ '^[A-Za-z0-9_-]{43,128}$' then
    raise exception 'Invalid code_challenge' using errcode = '22023';
  end if;
  if p_access is null or p_access not in ('read', 'write', 'delete') then
    raise exception 'access must be read, write or delete' using errcode = '22023';
  end if;
  if p_redirect_uri is null or char_length(p_redirect_uri) not between 1 and 500 then
    raise exception 'Invalid redirect_uri' using errcode = '22023';
  end if;
  if v_resource is not null and char_length(v_resource) > 500 then
    raise exception 'Invalid resource' using errcode = '22023';
  end if;

  select * into v_client from public.agent_oauth_clients c where c.client_id = p_client_id;
  if not found then
    raise exception 'No such client' using errcode = 'PT404';
  end if;
  if not exists (
    select 1 from unnest(v_client.redirect_uris) u
     where agent_private.redirect_uri_matches(u, p_redirect_uri)
  ) then
    raise exception 'redirect_uri is not registered for this client' using errcode = '22023';
  end if;

  select * into a from agent_private.access_for(v_uid);
  if not coalesce(a.allowed, false) then
    raise exception '%', agent_private.access_message(a.reason) using errcode = '42501';
  end if;
  if (select count(*) from public.agent_oauth_codes
       where user_id = v_uid and used_at is null and expires_at > now()) >= 10 then
    raise exception 'Too many pending authorizations: wait a few minutes and try again' using errcode = '54000';
  end if;
  if (select count(*) from public.agent_connections
       where user_id = v_uid and revoked_at is null) >= 10 then
    raise exception 'Too many connected agents: disconnect one first' using errcode = '54000';
  end if;

  v_code := 'crmac_' || encode(extensions.gen_random_bytes(32), 'hex');

  insert into public.agent_oauth_codes (
    code_hash, client_id, user_id, person_id, workspace_id,
    access, redirect_uri, code_challenge, resource, expires_at
  ) values (
    encode(sha256(convert_to(v_code, 'utf8')), 'hex'),
    v_client.client_id, v_uid, a.person_id, a.workspace_id,
    p_access, p_redirect_uri, p_code_challenge, v_resource, v_expires
  );

  return jsonb_build_object(
    'code', v_code,
    'expires_at', v_expires,
    'access', p_access);
end
$$;

create function public.set_agent_connection_access(p_id uuid, p_access text) returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_row record;
begin
  if v_uid is null then
    raise exception 'not signed in' using errcode = '28000';
  end if;
  if public.is_candidate() then
    raise exception 'Candidates cannot manage agent connections' using errcode = '42501';
  end if;
  if p_access is null or p_access not in ('read', 'write', 'delete') then
    raise exception 'access must be read, write or delete' using errcode = '22023';
  end if;
  update public.agent_connections c
     set access = p_access
   where c.id = p_id
     and c.user_id = v_uid
     and c.person_id = public.current_person_id()
     and c.workspace_id = public.current_workspace_id()
     and c.revoked_at is null
  returning c.id, c.label, c.access, c.created_at, c.last_used_at, c.downline_write_until
    into v_row;
  if not found then
    raise exception 'No such connection' using errcode = 'PT404';
  end if;
  return jsonb_build_object(
    'id', v_row.id,
    'label', v_row.label,
    'access', v_row.access,
    'created_at', v_row.created_at,
    'last_used_at', v_row.last_used_at,
    'downline_write_until', v_row.downline_write_until);
end
$$;

create function public.set_agent_connection_downline_grant(p_id uuid, p_minutes integer default null) returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_until timestamptz;
  v_row record;
begin
  if v_uid is null then
    raise exception 'not signed in' using errcode = '28000';
  end if;
  if public.is_candidate() then
    raise exception 'Candidates cannot manage agent connections' using errcode = '42501';
  end if;
  if p_minutes is not null and (p_minutes < 0 or p_minutes > 240) then
    raise exception 'Downline grant cannot exceed 240 minutes (4 hours).' using errcode = '22023';
  end if;
  v_until := case when p_minutes is null or p_minutes = 0 then null else now() + make_interval(mins => p_minutes) end;

  update public.agent_connections c
     set downline_write_until = v_until
   where c.id = p_id
     and c.user_id = v_uid
     and c.person_id = public.current_person_id()
     and c.workspace_id = public.current_workspace_id()
     and c.revoked_at is null
  returning c.id, c.label, c.access, c.created_at, c.last_used_at, c.downline_write_until
    into v_row;
  if not found then
    raise exception 'No such connection' using errcode = 'PT404';
  end if;
  return jsonb_build_object(
    'id', v_row.id,
    'label', v_row.label,
    'access', v_row.access,
    'created_at', v_row.created_at,
    'last_used_at', v_row.last_used_at,
    'downline_write_until', v_row.downline_write_until);
end
$$;

revoke all on function
  public.create_agent_pairing(text),
  public.create_agent_oauth_code(text, text, text, text, text, text),
  public.set_agent_connection_access(uuid, text),
  public.set_agent_connection_downline_grant(uuid, integer)
  from public, anon, service_role;

grant execute on function
  public.create_agent_pairing(text),
  public.create_agent_oauth_code(text, text, text, text, text, text),
  public.set_agent_connection_access(uuid, text),
  public.set_agent_connection_downline_grant(uuid, integer)
  to authenticated;

-- ---------------------------------------------------------------------------
-- 3. Card lookup archived exclusion & updated existing tools (F17 + A4)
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
     and p.archived_at is null
     and (p.biz_class = 'prospect'
          or (p.biz_class in ('contact', 'customer') and c.person_id is not null and c.dropped_at is null)
          or (p.biz_class in ('apprentice', 'ibo') and public.pipeline_registered_in_progress(p.id)))
     and public.board_card_access('recruiting', p.id, false)
  union all
  select 'customer'::text, p.id, null::text, p.id, p.name, coalesce(p.owner_id, p.sponsor_id), p.workspace_id, false
    from public.people p
    left join public.customer_cards cc on cc.entry_id = p.id
   where p_board = 'customer' and p.id = p_id
     and p.archived_at is null
     and (p.biz_class in ('contact', 'customer') or cc.entry_id is not null)
     and public.board_card_access('customer', p.id, false)
$$;

create or replace function public.agent_whoami() returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_dw timestamptz;
  v_out jsonb;
  v_read constant text[] := array[
    'whoami', 'list_prospects', 'list_team', 'list_customers', 'list_archived_contacts',
    'get_person', 'list_upcoming_events', 'export_events_ics', 'list_learning',
    'list_cards', 'get_card', 'list_card_tasks',
    'list_pipeline_columns', 'list_customer_columns', 'list_check_ins', 'list_sales'
  ];
  v_write constant text[] := array[
    'add_prospect', 'update_prospect', 'update_my_profile', 'log_learning',
    'set_event_answer', 'add_card_task', 'update_card_task', 'complete_card_task',
    'add_card_note', 'move_pipeline_card', 'move_customer_card',
    'add_customer', 'update_customer', 'restore_contact',
    'log_check_in', 'log_sale', 'update_sale', 'create_event', 'update_event'
  ];
  v_delete constant text[] := array[
    'archive_contact', 'delete_contact', 'delete_card_task', 'delete_card_note',
    'delete_check_in', 'delete_learning', 'delete_sale', 'delete_event',
    'undo_pipeline_move', 'undo_customer_move'
  ];
begin
  select * into c from agent_private.ctx(false);
  select k.downline_write_until into v_dw from public.agent_connections k where k.id = c.connection_id;
  select jsonb_build_object(
           'person', jsonb_build_object(
             'id', p.id,
             'name', p.name,
             'stage', public.effective_biz_class(p.biz_class, p.business_start_date)),
           'team_role', (select m.role from public.members m
                          where m.user_id = auth.uid() and m.person_id = c.person_id limit 1),
           'team', (select w.name from public.workspaces w where w.id = c.workspace_id),
           'today', app_private.workspace_today(c.workspace_id),
           'access', c.access,
           'downline_write_until', case when v_dw is not null then agent_private.fmt_utc(v_dw) else null end,
           'downline_write_active', (v_dw is not null and v_dw > now()),
           'can', to_jsonb(case c.access
             when 'delete' then v_read || v_write || v_delete
             when 'write' then v_read || v_write
             else v_read
           end),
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

create or replace function public.agent_get_person(p_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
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
         p.list_tier, p.rating, p.how_known, p.archived_at,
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
             'list_tier', r.list_tier, 'rating', r.rating, 'how_known', r.how_known,
             'archived_at', case when r.archived_at is not null then agent_private.fmt_utc(r.archived_at) end));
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

create or replace function public.agent_list_prospects(
  p_limit int default 50,
  p_search text default null,
  p_offset int default 0
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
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
    select p.id, p.name, p.phone, p.email, p.location, p.notes,
           p.list_tier, p.rating, p.how_known,
           coalesce(p.sponsor_id, p.owner_id) as sponsor_id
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
             select jsonb_agg(
                      jsonb_build_object(
                        'id', g.id, 'full_name', g.name, 'phone', g.phone, 'email', g.email,
                        'location', g.location, 'notes', g.notes,
                        'sponsor_id', s.id, 'sponsor_name', s.name)
                      || jsonb_strip_nulls(jsonb_build_object(
                        'list_tier', g.list_tier, 'rating', g.rating, 'how_known', g.how_known))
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

create or replace function public.agent_list_customers(
  p_mine_only boolean default true,
  p_search text default null,
  p_limit int default 50,
  p_offset int default 0
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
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
    select p.id, p.name, p.phone, p.email, p.location,
           p.list_tier, p.rating, p.how_known,
           coalesce(p.owner_id, p.sponsor_id) as owner_id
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
             select jsonb_agg(
                      jsonb_build_object(
                        'id', g.id, 'full_name', g.name, 'phone', g.phone, 'email', g.email,
                        'location', g.location, 'owner_id', o.id, 'owner_name', o.name)
                      || jsonb_strip_nulls(jsonb_build_object(
                        'list_tier', g.list_tier, 'rating', g.rating, 'how_known', g.how_known))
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

drop function if exists public.agent_add_prospect(text, text);
create function public.agent_add_prospect(
  p_name text,
  p_phone text default null,
  p_list_tier text default null,
  p_rating text default null,
  p_how_known text default null
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := gen_random_uuid()::text;
  v_tier text := nullif(btrim(coalesce(p_list_tier, '')), '');
  v_rating text := nullif(btrim(coalesce(p_rating, '')), '');
  v_how text := nullif(btrim(coalesce(p_how_known, '')), '');
  v_args jsonb := jsonb_build_object('name', p_name, 'phone', p_phone, 'list_tier', p_list_tier,
                                     'rating', p_rating, 'how_known', p_how_known);
  v_out jsonb;
begin
  select * into c from agent_private.ctx(true);
  if p_name is null or btrim(p_name) = '' or char_length(p_name) > 120 or char_length(coalesce(p_phone, '')) > 40 then
    perform agent_private.audit(c.connection_id, 'add_prospect', v_args, 'refused: invalid name or phone');
    return jsonb_build_object('error', 'A name of 1 to 120 characters is required (phone at most 40).');
  end if;
  if v_tier is not null and v_tier not in ('A', 'B', 'C') then
    perform agent_private.audit(c.connection_id, 'add_prospect', v_args, 'refused: invalid list_tier');
    return jsonb_build_object('error', 'list_tier must be A, B, C, or null.');
  end if;
  if v_rating is not null and v_rating not in ('hot', 'warm', 'cold') then
    perform agent_private.audit(c.connection_id, 'add_prospect', v_args, 'refused: invalid rating');
    return jsonb_build_object('error', 'rating must be hot, warm, cold, or null.');
  end if;
  if char_length(coalesce(p_how_known, '')) > 200 then
    perform agent_private.audit(c.connection_id, 'add_prospect', v_args, 'refused: invalid how_known');
    return jsonb_build_object('error', 'how_known must be at most 200 characters.');
  end if;

  insert into public.people (
    id, workspace_id, name, biz_class, pipeline_stage, owner_id, sponsor_id,
    phone, list_tier, rating, how_known, stage_history
  ) values (
    v_id, c.workspace_id, btrim(p_name), 'prospect', 'prospect', c.person_id, c.person_id,
    nullif(btrim(coalesce(p_phone, '')), ''), v_tier, v_rating, v_how,
    jsonb_build_array(jsonb_build_object('stage', 'prospect', 'at', now()))
  );

  select jsonb_build_object(
           'id', p.id, 'name', p.name, 'phone', p.phone, 'sponsor_id', p.sponsor_id)
         || jsonb_strip_nulls(jsonb_build_object(
           'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known))
    into v_out from public.people p where p.id = v_id;

  perform agent_private.audit(c.connection_id, 'add_prospect', v_args, 'created ' || v_id, null, v_out);
  return v_out;
end
$$;

create or replace function public.agent_update_prospect(p_id text, p_patch jsonb) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('id', p_id, 'patch', p_patch);
  v_old jsonb;
  v_new jsonb;
  v_owner text;
  v_key text;
  v_val text;
  v_max int;
  v_allowed constant text[] := array['name', 'phone', 'email', 'location', 'notes', 'list_tier', 'rating', 'how_known'];
begin
  select * into c from agent_private.ctx(true);
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of name, phone, email, location, notes, list_tier, rating, how_known.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    if not (v_key = any (v_allowed)) then
      perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: field ' || left(v_key, 40) || ' is not allowed');
      return jsonb_build_object('error',
        'Only name, phone, email, location, notes, list_tier, rating and how_known can be changed; "' || left(v_key, 40) || '" cannot. Nothing was changed.');
    end if;
    if v_key = 'list_tier' then
      if jsonb_typeof(p_patch -> 'list_tier') not in ('string', 'null')
         or (jsonb_typeof(p_patch -> 'list_tier') = 'string' and (p_patch ->> 'list_tier') not in ('A', 'B', 'C')) then
        perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: bad value for list_tier');
        return jsonb_build_object('error', '"list_tier" must be A, B, C, or null. Nothing was changed.');
      end if;
    elsif v_key = 'rating' then
      if jsonb_typeof(p_patch -> 'rating') not in ('string', 'null')
         or (jsonb_typeof(p_patch -> 'rating') = 'string' and (p_patch ->> 'rating') not in ('hot', 'warm', 'cold')) then
        perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: bad value for rating');
        return jsonb_build_object('error', '"rating" must be hot, warm, cold, or null. Nothing was changed.');
      end if;
    else
      v_max := case v_key when 'name' then 120 when 'phone' then 40 when 'email' then 200
                          when 'location' then 200 when 'how_known' then 200 else 4000 end;
      if jsonb_typeof(p_patch -> v_key) not in ('string', 'null')
         or (v_key = 'name' and (jsonb_typeof(p_patch -> 'name') <> 'string' or btrim(p_patch ->> 'name') = ''))
         or char_length(coalesce(p_patch ->> v_key, '')) > v_max then
        perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: bad value for ' || v_key);
        return jsonb_build_object('error',
          '"' || v_key || '" must be text of at most ' || v_max || ' characters or null (a name cannot be empty or null). Nothing was changed.');
      end if;
    end if;
  end loop;

  select jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes,
                            'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known),
         agent_private.target_owner_id(p.id)
    into v_old, v_owner
    from public.people p
   where p.id = p_id
     and p.archived_at is null
     and p.biz_class in ('contact', 'prospect', 'customer')
     and public.board_card_access('recruiting', p.id, false);
  if v_old is null then
    perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: no such prospect among the visible ones');
    return jsonb_build_object('error', 'No such prospect among the people you can see. Nothing was changed.');
  end if;

  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  update public.people p set
    name = case when p_patch ? 'name' then btrim(p_patch ->> 'name') else p.name end,
    phone = case when p_patch ? 'phone' then nullif(btrim(p_patch ->> 'phone'), '') else p.phone end,
    email = case when p_patch ? 'email' then nullif(btrim(p_patch ->> 'email'), '') else p.email end,
    location = case when p_patch ? 'location' then nullif(btrim(p_patch ->> 'location'), '') else p.location end,
    notes = case when p_patch ? 'notes' then p_patch ->> 'notes' else p.notes end,
    list_tier = case when p_patch ? 'list_tier' then nullif(btrim(coalesce(p_patch ->> 'list_tier', '')), '') else p.list_tier end,
    rating = case when p_patch ? 'rating' then nullif(btrim(coalesce(p_patch ->> 'rating', '')), '') else p.rating end,
    how_known = case when p_patch ? 'how_known' then nullif(btrim(coalesce(p_patch ->> 'how_known', '')), '') else p.how_known end,
    last_updated_at = now()
   where p.id = p_id
     and p.archived_at is null
     and p.biz_class in ('contact', 'prospect', 'customer')
     and public.board_card_access('recruiting', p.id, true)
  returning jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                               'location', p.location, 'notes', p.notes,
                               'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known)
    into v_new;
  if v_new is null then
    perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'refused: not allowed to change that prospect');
    return jsonb_build_object('error', 'You are not allowed to change that prospect. Nothing was changed.');
  end if;
  perform agent_private.audit(c.connection_id, 'update_prospect', v_args, 'updated ' || p_id, v_old, v_new);
  return v_new;
end
$$;

drop function if exists public.agent_add_customer(text, text, text, text, text);
create function public.agent_add_customer(
  p_full_name text,
  p_phone text default null,
  p_email text default null,
  p_location text default null,
  p_notes text default null,
  p_list_tier text default null,
  p_rating text default null,
  p_how_known text default null
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := gen_random_uuid()::text;
  v_tier text := nullif(btrim(coalesce(p_list_tier, '')), '');
  v_rating text := nullif(btrim(coalesce(p_rating, '')), '');
  v_how text := nullif(btrim(coalesce(p_how_known, '')), '');
  v_args jsonb := jsonb_build_object('full_name', p_full_name, 'phone', p_phone, 'email', p_email,
                                     'location', p_location, 'notes', p_notes,
                                     'list_tier', p_list_tier, 'rating', p_rating, 'how_known', p_how_known);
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
  elsif v_tier is not null and v_tier not in ('A', 'B', 'C') then
    v_problem := 'list_tier must be A, B, C, or null.';
  elsif v_rating is not null and v_rating not in ('hot', 'warm', 'cold') then
    v_problem := 'rating must be hot, warm, cold, or null.';
  elsif char_length(coalesce(p_how_known, '')) > 200 then
    v_problem := 'how_known must be at most 200 characters.';
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'add_customer', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was added.');
  end if;

  insert into public.people (
    id, workspace_id, name, biz_class, owner_id, sponsor_id,
    phone, email, location, notes, list_tier, rating, how_known
  ) values (
    v_id, c.workspace_id, btrim(p_full_name), 'customer', c.person_id, c.person_id,
    nullif(btrim(coalesce(p_phone, '')), ''),
    nullif(btrim(coalesce(p_email, '')), ''),
    nullif(btrim(coalesce(p_location, '')), ''),
    nullif(btrim(coalesce(p_notes, '')), ''),
    v_tier, v_rating, v_how
  );

  select jsonb_build_object('id', p.id, 'full_name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id, 'owner_name', o.name,
                            'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known),
         jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id,
                            'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known)
    into v_out, v_audit
    from public.people p left join public.people o on o.id = p.owner_id
   where p.id = v_id;

  perform agent_private.audit(c.connection_id, 'add_customer', v_args, 'created ' || v_id, null, v_audit);
  return v_out;
end
$$;

create or replace function public.agent_update_customer(p_id text, p_patch jsonb) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('id', p_id, 'patch', p_patch);
  v_old jsonb;
  v_new jsonb;
  v_out jsonb;
  v_owner text;
  v_key text;
  v_max int;
  v_allowed constant text[] := array['full_name', 'phone', 'email', 'location', 'notes', 'list_tier', 'rating', 'how_known'];
begin
  select * into c from agent_private.ctx(true);
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of full_name, phone, email, location, notes, list_tier, rating, how_known.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    if not (v_key = any (v_allowed)) then
      perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: field ' || left(v_key, 40) || ' is not allowed');
      return jsonb_build_object('error',
        'Only full_name, phone, email, location, notes, list_tier, rating and how_known can be changed; "' || left(v_key, 40) || '" cannot. Nothing was changed.');
    end if;
    if v_key = 'list_tier' then
      if jsonb_typeof(p_patch -> 'list_tier') not in ('string', 'null')
         or (jsonb_typeof(p_patch -> 'list_tier') = 'string' and (p_patch ->> 'list_tier') not in ('A', 'B', 'C')) then
        perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: bad value for list_tier');
        return jsonb_build_object('error', '"list_tier" must be A, B, C, or null. Nothing was changed.');
      end if;
    elsif v_key = 'rating' then
      if jsonb_typeof(p_patch -> 'rating') not in ('string', 'null')
         or (jsonb_typeof(p_patch -> 'rating') = 'string' and (p_patch ->> 'rating') not in ('hot', 'warm', 'cold')) then
        perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: bad value for rating');
        return jsonb_build_object('error', '"rating" must be hot, warm, cold, or null. Nothing was changed.');
      end if;
    else
      v_max := case v_key when 'full_name' then 120 when 'phone' then 40 when 'email' then 200
                          when 'location' then 200 when 'how_known' then 200 else 4000 end;
      if jsonb_typeof(p_patch -> v_key) not in ('string', 'null')
         or (v_key = 'full_name' and (jsonb_typeof(p_patch -> 'full_name') <> 'string' or btrim(p_patch ->> 'full_name') = ''))
         or char_length(coalesce(p_patch ->> v_key, '')) > v_max then
        perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: bad value for ' || v_key);
        return jsonb_build_object('error',
          '"' || v_key || '" must be text of at most ' || v_max || ' characters or null (full_name cannot be empty or null). Nothing was changed.');
      end if;
    end if;
  end loop;

  select jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes,
                            'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known),
         agent_private.target_owner_id(p.id)
    into v_old, v_owner
    from public.people p
    left join public.customer_cards cc on cc.entry_id = p.id
   where p.id = p_id
     and p.archived_at is null
     and (p.biz_class in ('contact', 'customer') or cc.entry_id is not null)
     and public.board_card_access('customer', p.id, false);
  if v_old is null then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: no such customer among the visible ones');
    return jsonb_build_object('error', 'No such customer among your customers. Nothing was changed.');
  end if;

  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  update public.people p set
    name = case when p_patch ? 'full_name' then btrim(p_patch ->> 'full_name') else p.name end,
    phone = case when p_patch ? 'phone' then nullif(btrim(p_patch ->> 'phone'), '') else p.phone end,
    email = case when p_patch ? 'email' then nullif(btrim(p_patch ->> 'email'), '') else p.email end,
    location = case when p_patch ? 'location' then nullif(btrim(p_patch ->> 'location'), '') else p.location end,
    notes = case when p_patch ? 'notes' then nullif(btrim(p_patch ->> 'notes'), '') else p.notes end,
    list_tier = case when p_patch ? 'list_tier' then nullif(btrim(coalesce(p_patch ->> 'list_tier', '')), '') else p.list_tier end,
    rating = case when p_patch ? 'rating' then nullif(btrim(coalesce(p_patch ->> 'rating', '')), '') else p.rating end,
    how_known = case when p_patch ? 'how_known' then nullif(btrim(coalesce(p_patch ->> 'how_known', '')), '') else p.how_known end,
    last_updated_at = now()
   where p.id = p_id
     and p.archived_at is null
     and public.board_card_access('customer', p.id, true)
  returning jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                               'location', p.location, 'notes', p.notes,
                               'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known)
    into v_new;
  if v_new is null then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: not allowed to change that customer');
    return jsonb_build_object('error', 'You are not allowed to change that customer. Nothing was changed.');
  end if;

  select jsonb_build_object('id', p.id, 'full_name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id, 'owner_name', o.name,
                            'list_tier', p.list_tier, 'rating', p.rating, 'how_known', p.how_known)
    into v_out
    from public.people p left join public.people o on o.id = coalesce(p.owner_id, p.sponsor_id)
   where p.id = p_id;

  perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'updated ' || p_id, v_old, v_new);
  return v_out;
end
$$;

drop function if exists public.agent_move_pipeline_card(text, text);
create function public.agent_move_pipeline_card(
  p_person_id text,
  p_to_column text,
  p_revisit_at date default null,
  p_revisit_note text default null
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_revisit_note text := nullif(btrim(coalesce(p_revisit_note, '')), '');
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'to_column', p_to_column,
                                     'revisit_at', p_revisit_at, 'revisit_note', p_revisit_note);
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_to text := nullif(btrim(coalesce(p_to_column, '')), '');
  v_p record;
  v_owner text;
  v_team_owner text;
  v_band text;
  v_had_card boolean := false;
  v_old_col text;
  v_dropped_at timestamptz;
  v_old_revisit_at date;
  v_old_revisit_note text;
  v_problem text;
  v_stamp jsonb;
  v_move_res jsonb;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_pid is null or char_length(v_pid) > 100 then
    v_problem := 'person_id is required (at most 100 characters).';
  elsif v_to is null or char_length(v_to) > 100 then
    v_problem := 'to_column is required (at most 100 characters).';
  elsif char_length(coalesce(p_revisit_note, '')) > 500 then
    v_problem := 'revisit_note must be at most 500 characters.';
  else
    select p.id, p.name, p.biz_class, p.sponsor_id, p.owner_id into v_p
      from public.people p
     where p.id = v_pid
       and p.archived_at is null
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
    perform agent_private.require_target_ownership_or_downline_grant(v_team_owner);

    select k.column_id, k.dropped_at, k.revisit_at, k.revisit_note
      into v_old_col, v_dropped_at, v_old_revisit_at, v_old_revisit_note
      from public.pipeline_cards k where k.person_id = v_pid;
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

  if v_problem is null and v_had_card and v_dropped_at is not null then
    v_problem := 'That card is off the board.';
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was moved.');
  end if;

  v_stamp := agent_private.card_stamp('recruiting', v_pid);

  if v_had_card and v_old_col = v_to
     and (v_to not in ('not_now', 'referral_source', 'not_interested')
          or (v_old_revisit_at is not distinct from p_revisit_at
              and v_old_revisit_note is not distinct from v_revisit_note)) then
    select d into v_doc from agent_private.card_docs(array['recruiting'], array[v_pid], c.person_id, c.workspace_id, 0) d;
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, 'already in ' || v_to,
                                v_stamp || jsonb_build_object('column_id', v_old_col),
                                v_stamp || jsonb_build_object('column_id', v_to));
    return v_doc || jsonb_build_object('from_column', v_old_col, 'note', 'That card is already in that column.');
  end if;

  begin
    v_move_res := public.move_pipeline_card(
      v_pid, v_to, null, null, null, null, null, null, null, p_revisit_at, v_revisit_note
    );
  exception when insufficient_privilege then
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was moved.');
  end;
  select d into v_doc from agent_private.card_docs(array['recruiting'], array[v_pid], c.person_id, c.workspace_id, 0) d;
  perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, 'moved to ' || v_to,
                              v_stamp || jsonb_build_object('column_id', v_old_col),
                              v_stamp || jsonb_build_object('column_id', v_to));
  return v_doc || jsonb_build_object('from_column', v_old_col, 'move_id', v_move_res -> 'move' ->> 'id');
end
$$;

-- Enforce downline grant on card task/note write tools
create or replace function public.agent_add_card_task(
  p_person_id text, p_title text, p_board text default 'recruiting', p_due_date date default null,
  p_due_time time default null, p_assignee_id text default null) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_board text := coalesce(nullif(btrim(coalesce(p_board, '')), ''), 'recruiting');
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'board', p_board, 'title', p_title,
                                     'due_date', p_due_date, 'due_time', p_due_time, 'assignee_id', p_assignee_id);
  v_title text := btrim(coalesce(p_title, ''));
  v_assignee text := nullif(btrim(coalesce(p_assignee_id, '')), '');
  v_id text := gen_random_uuid()::text;
  k record;
  v_owner text;
  v_problem text;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_board not in ('recruiting', 'customer') then
    v_problem := 'board must be recruiting or customer.';
  elsif char_length(v_title) not between 1 and 200 then
    v_problem := 'title must be 1 to 200 characters.';
  elsif p_due_time is not null and p_due_date is null then
    v_problem := 'due_time needs a due_date: a time of day belongs to a day.';
  elsif p_due_date is not null and p_due_date not between date '2000-01-01' and date '2100-01-01' then
    v_problem := 'due_date must be between 2000-01-01 and 2100-01-01.';
  elsif p_due_time is not null and extract(second from p_due_time) <> 0 then
    v_problem := 'due_time must be a time of day to the minute, HH:MM.';
  end if;
  if v_problem is null then
    select * into k from agent_private.card_lookup(v_board, p_person_id);
    if not found then
      v_problem := 'No such card among the cards you can see on the ' || v_board || ' board.';
    else
      v_owner := agent_private.target_owner_id(k.card_id);
      perform agent_private.require_target_ownership_or_downline_grant(v_owner);
      if not public.board_card_access(v_board, k.card_id, true) then
        v_problem := case v_board when 'recruiting' then 'Recruiting cards for this person are view-only.'
                                  else 'Customer cards for this person are view-only.' end;
      elsif v_assignee is not null
            and (not (v_assignee = c.person_id or v_assignee is not distinct from k.owner_id)
                 or not public.card_task_registered(v_assignee)) then
        v_problem := 'assignee_id must be the card''s owner' || coalesce(' (' || (select o.name from agent_private.card_names(array[k.owner_id]) o limit 1) || ')', '')
                     || ' or you.';
      elsif (select count(*) from public.card_tasks t where t.person_id = k.person_id or t.entry_id = k.entry_id) >= 100 then
        v_problem := 'A card holds at most 100 tasks.';
      end if;
    end if;
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'add_card_task', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was added.');
  end if;
  insert into public.card_tasks (id, workspace_id, person_id, entry_id, title, due_date, due_time, assignee_id, position)
  values (v_id, c.workspace_id, k.person_id, k.entry_id, v_title, p_due_date, p_due_time, v_assignee,
          coalesce((select max(t.position) + 1 from public.card_tasks t
                     where t.person_id = k.person_id or t.entry_id = k.entry_id), 0));
  select d into v_doc from agent_private.card_docs(array[v_board], array[k.card_id], c.person_id, c.workspace_id, 1) d;
  perform agent_private.audit(c.connection_id, 'add_card_task', v_args, 'added task ' || v_id, null,
                              agent_private.card_stamp(v_board, k.card_id) || agent_private.task_stamp(v_id));
  return v_doc || jsonb_build_object('task', (select e from jsonb_array_elements(v_doc -> 'tasks') e where e ->> 'id' = v_id));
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
  v_key text;
  v_allowed constant text[] := array['title', 'due_date', 'due_time', 'assignee_id'];
  t public.card_tasks;
  v_board text;
  v_card text;
  v_owner text;
  v_target_owner text;
  v_title text;
  v_due_date date;
  v_due_time time;
  v_assignee text;
  v_old jsonb;
  v_problem text;
  v_stamp jsonb;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of title, due_date, due_time, assignee_id.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    if not (v_key = any(v_allowed)) then
      perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: field ' || left(v_key, 40) || ' is not allowed');
      return jsonb_build_object('error',
        'Only title, due_date, due_time and assignee_id can be changed here; "' || left(v_key, 40)
        || '" cannot (complete_card_task ticks a task). Nothing was changed.');
    end if;
  end loop;

  select * into t from public.card_tasks x where x.id = p_task_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: no such task among the visible cards');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was changed.');
  end if;

  v_board := case when t.person_id is not null then 'recruiting' else 'customer' end;
  v_card := coalesce(t.person_id, t.entry_id);
  select cp.archived_at into v_problem from public.people cp where cp.id = v_card;
  if not found or v_problem is not null then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'refused: card is archived or not visible');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was changed.');
  end if;
  v_problem := null;

  v_target_owner := agent_private.target_owner_id(v_card);
  perform agent_private.require_target_ownership_or_downline_grant(v_target_owner);

  if not public.board_card_access(v_board, v_card, true) then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args,
                                'refused: ' || v_board || ' card is view-only');
    return jsonb_build_object('error', 'You are not allowed to change that task. Nothing was changed.');
  end if;

  select k.owner_id into v_owner from agent_private.card_lookup(v_board, v_card) k;
  v_title := t.title;
  v_due_date := t.due_date;
  v_due_time := t.due_time;
  v_assignee := t.assignee_id;

  if p_patch ? 'title' then
    if jsonb_typeof(p_patch -> 'title') <> 'string' or btrim(p_patch ->> 'title') = '' or char_length(btrim(p_patch ->> 'title')) > 200 then
      v_problem := 'title must be text of 1 to 200 characters.';
    else
      v_title := btrim(p_patch ->> 'title');
    end if;
  end if;
  if v_problem is null and p_patch ? 'due_date' then
    if jsonb_typeof(p_patch -> 'due_date') = 'null' then
      v_due_date := null;
    elsif jsonb_typeof(p_patch -> 'due_date') = 'string' and (p_patch ->> 'due_date') ~ '^\d{4}-\d{2}-\d{2}$' then
      begin
        v_due_date := (p_patch ->> 'due_date')::date;
      exception when others then
        v_problem := 'due_date must be a real date, YYYY-MM-DD, or null.';
      end;
      if v_problem is null and v_due_date not between date '2000-01-01' and date '2100-01-01' then
        v_problem := 'due_date must be between 2000-01-01 and 2100-01-01.';
      end if;
    else
      v_problem := 'due_date must be a real date, YYYY-MM-DD, or null.';
    end if;
  end if;
  if v_problem is null and p_patch ? 'due_time' then
    if jsonb_typeof(p_patch -> 'due_time') = 'null' then
      v_due_time := null;
    elsif jsonb_typeof(p_patch -> 'due_time') = 'string' and (p_patch ->> 'due_time') ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' then
      v_due_time := (p_patch ->> 'due_time')::time;
    else
      v_problem := 'due_time must be a time of day, HH:MM (24 hours), or null.';
    end if;
  end if;
  if v_problem is null and v_due_time is not null and v_due_date is null then
    v_problem := 'due_time needs a due_date. To remove the due date, send due_date and due_time both as null.';
  end if;
  if v_problem is null and p_patch ? 'assignee_id' then
    if jsonb_typeof(p_patch -> 'assignee_id') = 'null' then
      v_assignee := null;
    elsif jsonb_typeof(p_patch -> 'assignee_id') = 'string' and nullif(btrim(p_patch ->> 'assignee_id'), '') is not null then
      v_assignee := btrim(p_patch ->> 'assignee_id');
      if not (v_assignee = c.person_id or v_assignee is not distinct from v_owner) or not public.card_task_registered(v_assignee) then
        v_problem := 'assignee_id must be the card''s owner' || coalesce(' (' || (select o.name from agent_private.card_names(array[v_owner]) o limit 1) || ')', '') || ' or you.';
      end if;
    else
      v_problem := 'assignee_id must be an id or null.';
    end if;
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was changed.');
  end if;

  v_stamp := agent_private.card_stamp(v_board, v_card) || agent_private.task_stamp(t.id);
  v_old := v_stamp || jsonb_build_object('title', t.title, 'due_date', t.due_date, 'due_time', t.due_time, 'assignee_id', t.assignee_id);
  if (v_title, v_due_date, v_due_time, v_assignee) is not distinct from (t.title, t.due_date, t.due_time, t.assignee_id) then
    select d into v_doc from agent_private.card_docs(array[v_board], array[v_card], c.person_id, c.workspace_id, 1) d;
    perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'no change', v_old, v_old);
    return v_doc || jsonb_build_object('note', 'Nothing changed: the task already has those values.');
  end if;

  update public.card_tasks x
     set title = v_title, due_date = v_due_date, due_time = v_due_time, assignee_id = v_assignee
   where x.id = t.id;
  select d into v_doc from agent_private.card_docs(array[v_board], array[v_card], c.person_id, c.workspace_id, 1) d;
  perform agent_private.audit(c.connection_id, 'update_card_task', v_args, 'updated task ' || t.id, v_old,
                              v_stamp || jsonb_build_object('title', v_title, 'due_date', v_due_date, 'due_time', v_due_time, 'assignee_id', v_assignee));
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
  t public.card_tasks;
  v_board text;
  v_card text;
  v_arch timestamptz;
  v_target_owner text;
  v_stamp jsonb;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  select * into t from public.card_tasks x where x.id = p_task_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'complete_card_task', v_args, 'refused: no such task among the visible cards');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was changed.');
  end if;
  v_board := case when t.person_id is not null then 'recruiting' else 'customer' end;
  v_card := coalesce(t.person_id, t.entry_id);
  select cp.archived_at into v_arch from public.people cp where cp.id = v_card;
  if not found or v_arch is not null then
    perform agent_private.audit(c.connection_id, 'complete_card_task', v_args, 'refused: card is archived or not visible');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was changed.');
  end if;

  v_target_owner := agent_private.target_owner_id(v_card);
  perform agent_private.require_target_ownership_or_downline_grant(v_target_owner);

  if not public.board_card_access(v_board, v_card, true) then
    perform agent_private.audit(c.connection_id, 'complete_card_task', v_args,
                                'refused: ' || v_board || ' card is view-only');
    return jsonb_build_object('error', 'You are not allowed to change that task. Nothing was changed.');
  end if;

  v_stamp := agent_private.card_stamp(v_board, v_card) || agent_private.task_stamp(t.id);
  if t.done = v_done then
    select d into v_doc from agent_private.card_docs(array[v_board], array[v_card], c.person_id, c.workspace_id, 1) d;
    perform agent_private.audit(c.connection_id, 'complete_card_task', v_args, 'already ' || case when v_done then 'done' else 'open' end,
                                v_stamp || jsonb_build_object('done', t.done), v_stamp || jsonb_build_object('done', t.done));
    return v_doc || jsonb_build_object('task', (select e from jsonb_array_elements(v_doc -> 'tasks') e where e ->> 'id' = t.id),
                                       'note', case when v_done then 'That task was already done.' else 'That task is already open.' end);
  end if;
  update public.card_tasks x set done = v_done where x.id = t.id;
  select d into v_doc from agent_private.card_docs(array[v_board], array[v_card], c.person_id, c.workspace_id, 1) d;
  perform agent_private.audit(c.connection_id, 'complete_card_task', v_args, case when v_done then 'completed ' else 'reopened ' end || t.id,
                              v_stamp || jsonb_build_object('done', t.done), v_stamp || jsonb_build_object('done', v_done));
  return v_doc || jsonb_build_object('task', (select e from jsonb_array_elements(v_doc -> 'tasks') e where e ->> 'id' = t.id));
end
$$;

create or replace function public.agent_add_card_note(p_person_id text, p_body text, p_board text default 'recruiting') returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_board text := coalesce(nullif(btrim(coalesce(p_board, '')), ''), 'recruiting');
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'board', p_board, 'body', p_body);
  v_body text := btrim(coalesce(p_body, ''));
  v_id text := gen_random_uuid()::text;
  k record;
  v_owner text;
  v_problem text;
  v_name text;
  v_at timestamptz;
  v_count int;
begin
  select * into c from agent_private.ctx(true);
  if v_board not in ('recruiting', 'customer') then
    v_problem := 'board must be recruiting or customer.';
  elsif char_length(v_body) not between 1 and 2000 then
    v_problem := 'body must be 1 to 2000 characters.';
  else
    select * into k from agent_private.card_lookup(v_board, p_person_id);
    if not found then
      v_problem := 'No such card among the cards you can see on the ' || v_board || ' board.';
    else
      v_owner := agent_private.target_owner_id(k.card_id);
      perform agent_private.require_target_ownership_or_downline_grant(v_owner);
      if not public.board_card_access(v_board, k.card_id, true) then
        v_problem := case v_board when 'recruiting' then 'Recruiting cards for this person are view-only.'
                                  else 'Customer cards for this person are view-only.' end;
      end if;
    end if;
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'add_card_note', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was added.');
  end if;
  insert into public.card_notes (id, workspace_id, person_id, entry_id, body)
  values (v_id, c.workspace_id, k.person_id, k.entry_id, v_body);
  select n.created_at into v_at from public.card_notes n where n.id = v_id;
  select p.name into v_name from public.people p where p.id = c.person_id;
  select count(*)::int into v_count from public.card_notes n where n.person_id = k.person_id or n.entry_id = k.entry_id;
  perform agent_private.audit(c.connection_id, 'add_card_note', v_args, 'added note ' || v_id, null,
                              agent_private.card_stamp(v_board, k.card_id) || jsonb_build_object('note_id', v_id));
  return jsonb_build_object(
    'card', jsonb_build_object('board', v_board, 'person', jsonb_build_object('id', k.card_id, 'full_name', k.name)),
    'note', jsonb_build_object('id', v_id, 'author', jsonb_build_object('id', c.person_id, 'full_name', v_name),
                               'body', v_body, 'created_at', agent_private.fmt_utc(v_at)),
    'notes_count', v_count);
end
$$;

-- ---------------------------------------------------------------------------
-- 4. A5: Reversible Contact Archive, Restore & List Archived
-- ---------------------------------------------------------------------------

create or replace function agent_private.do_archive_contact(
  p_conn_id uuid,
  p_caller text,
  p_id text,
  p_tool text
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  v_id text := nullif(btrim(coalesce(p_id, '')), '');
  v_args jsonb := jsonb_build_object('id', p_id);
  v_p record;
  v_owner text;
  v_arch_at timestamptz;
  v_arch_by text;
  v_old jsonb;
  v_new jsonb;
begin
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'refused: invalid id');
    return jsonb_build_object('error', 'id is required (at most 100 characters). Nothing was changed.');
  end if;

  select p.id, p.name, p.biz_class, p.owner_id, p.sponsor_id, p.archived_at
    into v_p
    from public.people p
   where p.id = v_id;
  if not found then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'refused: no such contact among the visible ones');
    return jsonb_build_object('error', 'No such contact among the people you can see. Nothing was changed.');
  end if;

  if v_p.id = p_caller then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'refused: cannot archive self');
    return jsonb_build_object('error', 'You cannot archive yourself. Nothing was changed.');
  end if;

  if v_p.biz_class not in ('contact', 'prospect', 'customer') then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'refused: cannot archive registered team member');
    return jsonb_build_object('error', 'Registered team members cannot be archived. Nothing was changed.');
  end if;

  if agent_private.person_has_login(v_p.id) then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'refused: contact has team login');
    return jsonb_build_object('error', 'Contacts with an account login cannot be archived. Nothing was changed.');
  end if;

  v_owner := agent_private.target_owner_id(v_p.id);
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if v_p.archived_at is not null then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'already archived ' || v_p.id);
    return jsonb_build_object(
      'id', v_p.id,
      'full_name', v_p.name,
      'archived_at', agent_private.fmt_utc(v_p.archived_at),
      'note', 'That contact was already archived.');
  end if;

  if v_owner is distinct from p_caller
     and (not public.board_card_access('customer', v_p.id, true)
          or not public.board_card_access('recruiting', v_p.id, true)) then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'refused: contacts or recruiting access is view-only or private');
    return jsonb_build_object('error', 'Contacts or recruiting access for this person is view-only or private. Nothing was changed.');
  end if;

  begin
    update public.people p
       set archived_at = now(),
           archived_by = p_caller
     where p.id = v_p.id
       and p.archived_at is null
    returning p.archived_at, p.archived_by into v_arch_at, v_arch_by;
  exception when insufficient_privilege then
    perform agent_private.audit(p_conn_id, p_tool, v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was changed.');
  end;

  if not found then
    perform agent_private.audit(p_conn_id, p_tool, v_args, 'refused: not allowed to archive contact');
    return jsonb_build_object('error', 'You are not allowed to archive this contact. Nothing was changed.');
  end if;

  v_old := jsonb_build_object('id', v_p.id, 'name', v_p.name, 'biz_class', v_p.biz_class, 'archived_at', null);
  v_new := jsonb_build_object('id', v_p.id, 'name', v_p.name, 'biz_class', v_p.biz_class, 'archived_at', agent_private.fmt_utc(v_arch_at));
  perform agent_private.audit(p_conn_id, p_tool, v_args, 'archived ' || v_p.id, v_old, v_new);

  return jsonb_build_object(
    'id', v_p.id,
    'full_name', v_p.name,
    'archived_at', agent_private.fmt_utc(v_arch_at),
    'archived_by', v_arch_by);
end
$$;

revoke all on function agent_private.do_archive_contact(uuid, text, text, text)
  from public, anon, service_role;
grant execute on function agent_private.do_archive_contact(uuid, text, text, text)
  to authenticated;

create function public.agent_archive_contact(p_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
begin
  select * into c from agent_private.ctx('delete');
  return agent_private.do_archive_contact(c.connection_id, c.person_id, p_id, 'archive_contact');
end
$$;

create function public.agent_delete_contact(p_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
begin
  select * into c from agent_private.ctx('delete');
  return agent_private.do_archive_contact(c.connection_id, c.person_id, p_id, 'delete_contact');
end
$$;

create function public.agent_restore_contact(p_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_id, '')), '');
  v_args jsonb := jsonb_build_object('id', p_id);
  v_p record;
  v_owner text;
  v_old jsonb;
  v_new jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'restore_contact', v_args, 'refused: invalid id');
    return jsonb_build_object('error', 'id is required (at most 100 characters). Nothing was changed.');
  end if;

  select p.id, p.name, p.biz_class, p.archived_at
    into v_p
    from public.people p
   where p.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'restore_contact', v_args, 'refused: no such contact among the visible ones');
    return jsonb_build_object('error', 'No such contact among the people you can see. Nothing was changed.');
  end if;

  if v_p.biz_class not in ('contact', 'prospect', 'customer') then
    perform agent_private.audit(c.connection_id, 'restore_contact', v_args, 'refused: team member cannot be restored');
    return jsonb_build_object('error', 'Registered team members are never archived. Nothing was changed.');
  end if;

  v_owner := agent_private.target_owner_id(v_p.id);
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if v_p.archived_at is null then
    perform agent_private.audit(c.connection_id, 'restore_contact', v_args, 'not archived ' || v_p.id);
    return jsonb_build_object('id', v_p.id, 'full_name', v_p.name, 'restored', false, 'note', 'That contact is not archived.');
  end if;

  if v_owner is distinct from c.person_id
     and (not public.board_card_access('customer', v_p.id, true)
          or not public.board_card_access('recruiting', v_p.id, true)) then
    perform agent_private.audit(c.connection_id, 'restore_contact', v_args, 'refused: contacts or recruiting access is view-only or private');
    return jsonb_build_object('error', 'Contacts or recruiting access for this person is view-only or private. Nothing was changed.');
  end if;

  begin
    update public.people p
       set archived_at = null,
           archived_by = null
     where p.id = v_p.id
       and p.archived_at is not null;
  exception when insufficient_privilege then
    perform agent_private.audit(c.connection_id, 'restore_contact', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was changed.');
  end;

  if not found then
    perform agent_private.audit(c.connection_id, 'restore_contact', v_args, 'refused: not allowed to restore contact');
    return jsonb_build_object('error', 'You are not allowed to restore this contact. Nothing was changed.');
  end if;

  v_old := jsonb_build_object('id', v_p.id, 'name', v_p.name, 'archived_at', agent_private.fmt_utc(v_p.archived_at));
  v_new := jsonb_build_object('id', v_p.id, 'name', v_p.name, 'archived_at', null);
  perform agent_private.audit(c.connection_id, 'restore_contact', v_args, 'restored ' || v_p.id, v_old, v_new);

  return jsonb_build_object(
    'id', v_p.id,
    'full_name', v_p.name,
    'kind', v_p.biz_class,
    'restored', true);
end
$$;

create function public.agent_list_archived_contacts(
  p_search text default null,
  p_limit int default 50,
  p_offset int default 0
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_limit int := least(greatest(coalesce(p_limit, 50), 1), 200);
  v_offset int := greatest(coalesce(p_offset, 0), 0);
  v_search text := nullif(btrim(coalesce(p_search, '')), '');
  v_args jsonb := jsonb_build_object('search', p_search, 'limit', v_limit, 'offset', v_offset);
  v_res jsonb;
  v_total int;
  v_all int;
  v_note text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  if char_length(coalesce(p_search, '')) > 100 then
    perform agent_private.audit(c.connection_id, 'list_archived_contacts', v_args, 'refused: search is too long');
    return jsonb_build_object('error', 'search must be at most 100 characters.');
  end if;

  with t as (
    select p.id, p.name, p.biz_class, p.phone, p.email, p.location,
           p.list_tier, p.rating, p.how_known, p.archived_at,
           coalesce(p.owner_id, p.sponsor_id) as owner_id
      from public.people p
     where p.workspace_id = c.workspace_id
       and p.biz_class in ('contact', 'prospect', 'customer')
       and p.archived_at is not null
  ), hits as (
    select * from t where v_search is null or t.name ilike agent_private.like_pattern(v_search)
  ), page as (
    select * from hits order by archived_at desc, lower(name), id limit v_limit offset v_offset
  )
  select jsonb_build_object(
           'total', (select count(*) from hits),
           'all', (select count(*) from t),
           'rows', coalesce((
             select jsonb_agg(
                      jsonb_strip_nulls(jsonb_build_object(
                        'id', g.id, 'full_name', g.name, 'kind', g.biz_class,
                        'phone', g.phone, 'email', g.email, 'location', g.location,
                        'list_tier', g.list_tier, 'rating', g.rating, 'how_known', g.how_known,
                        'owner_id', o.id, 'owner_name', o.name,
                        'archived_at', agent_private.fmt_utc(g.archived_at)))
                    order by g.archived_at desc, lower(g.name), g.id)
               from page g left join public.people o on o.id = g.owner_id), '[]'::jsonb))
    into v_res;

  v_total := (v_res ->> 'total')::int;
  v_all := (v_res ->> 'all')::int;
  v_note := case
    when v_all = 0 then 'No archived contacts.'
    when v_total = 0 then 'No archived contact matches that search.'
    when jsonb_array_length(v_res -> 'rows') = 0 then 'offset is past the last archived contact (total ' || v_total || ').'
  end;
  v_out := jsonb_build_object('total', v_total, 'limit', v_limit, 'offset', v_offset, 'contacts', v_res -> 'rows')
           || case when v_note is null then '{}'::jsonb else jsonb_build_object('note', v_note) end;
  perform agent_private.audit(c.connection_id, 'list_archived_contacts', v_args,
                              jsonb_array_length(v_res -> 'rows') || ' of ' || v_total || ' rows');
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- 5. A2/A3: Delete Card Task, Card Note, Check-In, Learning
-- ---------------------------------------------------------------------------

create function public.agent_delete_card_task(p_task_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_task_id, '')), '');
  v_args jsonb := jsonb_build_object('task_id', p_task_id);
  t public.card_tasks;
  v_board text;
  v_card text;
  v_card_name text;
  v_arch timestamptz;
  v_owner text;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'delete_card_task', v_args, 'refused: invalid task_id');
    return jsonb_build_object('error', 'task_id is required. Nothing was deleted.');
  end if;

  select * into t from public.card_tasks x where x.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_card_task', v_args, 'refused: no such task among the visible cards');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was deleted.');
  end if;

  v_board := case when t.person_id is not null then 'recruiting' else 'customer' end;
  v_card := coalesce(t.person_id, t.entry_id);
  select cp.name, cp.archived_at into v_card_name, v_arch from public.people cp where cp.id = v_card;
  if not found or v_arch is not null then
    perform agent_private.audit(c.connection_id, 'delete_card_task', v_args, 'refused: card is archived or not visible');
    return jsonb_build_object('error', 'No such task among the cards you can see. Nothing was deleted.');
  end if;

  v_owner := agent_private.target_owner_id(v_card);
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if not public.board_card_access(v_board, v_card, true) then
    perform agent_private.audit(c.connection_id, 'delete_card_task', v_args, 'refused: ' || v_board || ' card is view-only');
    return jsonb_build_object('error',
      case v_board when 'recruiting' then 'Recruiting cards for this person are view-only.'
                   else 'Customer cards for this person are view-only.' end || ' Nothing was deleted.');
  end if;

  v_old := jsonb_build_object('id', t.id, 'card_id', v_card, 'board', v_board, 'name', v_card_name, 'title', t.title);
  delete from public.card_tasks x where x.id = t.id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_card_task', v_args, 'refused: not allowed to delete task');
    return jsonb_build_object('error', 'You are not allowed to delete this task. Nothing was deleted.');
  end if;

  perform agent_private.audit(c.connection_id, 'delete_card_task', v_args, 'deleted task ' || t.id, v_old, null);
  return jsonb_build_object(
    'deleted', true,
    'id', t.id,
    'card', jsonb_build_object('board', v_board, 'person', jsonb_build_object('id', v_card, 'full_name', v_card_name)));
end
$$;

create function public.agent_delete_card_note(p_note_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_note_id, '')), '');
  v_args jsonb := jsonb_build_object('note_id', p_note_id);
  n public.card_notes;
  v_board text;
  v_card text;
  v_card_name text;
  v_arch timestamptz;
  v_owner text;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'delete_card_note', v_args, 'refused: invalid note_id');
    return jsonb_build_object('error', 'note_id is required. Nothing was deleted.');
  end if;

  select * into n from public.card_notes x where x.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_card_note', v_args, 'refused: no such note among the visible cards');
    return jsonb_build_object('error', 'No such note among the cards you can see. Nothing was deleted.');
  end if;

  v_board := case when n.person_id is not null then 'recruiting' else 'customer' end;
  v_card := coalesce(n.person_id, n.entry_id);
  select cp.name, cp.archived_at into v_card_name, v_arch from public.people cp where cp.id = v_card;
  if not found or v_arch is not null then
    perform agent_private.audit(c.connection_id, 'delete_card_note', v_args, 'refused: card is archived or not visible');
    return jsonb_build_object('error', 'No such note among the cards you can see. Nothing was deleted.');
  end if;

  if n.author_id is distinct from c.person_id then
    perform agent_private.audit(c.connection_id, 'delete_card_note', v_args, 'refused: author-only note deletion');
    return jsonb_build_object('error', 'Only the author who wrote this note can delete it. Nothing was deleted.');
  end if;

  v_owner := agent_private.target_owner_id(v_card);
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if not public.board_card_access(v_board, v_card, true) then
    perform agent_private.audit(c.connection_id, 'delete_card_note', v_args, 'refused: ' || v_board || ' card is view-only');
    return jsonb_build_object('error',
      case v_board when 'recruiting' then 'Recruiting cards for this person are view-only.'
                   else 'Customer cards for this person are view-only.' end || ' Nothing was deleted.');
  end if;

  v_old := jsonb_build_object('id', n.id, 'card_id', v_card, 'board', v_board, 'name', v_card_name, 'body', left(n.body, 200));
  delete from public.card_notes x where x.id = n.id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_card_note', v_args, 'refused: not allowed to delete note');
    return jsonb_build_object('error', 'You are not allowed to delete this note. Nothing was deleted.');
  end if;

  perform agent_private.audit(c.connection_id, 'delete_card_note', v_args, 'deleted note ' || n.id, v_old, null);
  return jsonb_build_object(
    'deleted', true,
    'id', n.id,
    'card', jsonb_build_object('board', v_board, 'person', jsonb_build_object('id', v_card, 'full_name', v_card_name)));
end
$$;

create function public.agent_delete_check_in(p_check_in_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_check_in_id, '')), '');
  v_args jsonb := jsonb_build_object('check_in_id', p_check_in_id);
  k public.contacts;
  v_person record;
  v_owner text;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'delete_check_in', v_args, 'refused: invalid check_in_id');
    return jsonb_build_object('error', 'check_in_id is required. Nothing was deleted.');
  end if;

  select * into k from public.contacts x where x.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_check_in', v_args, 'refused: no such check-in among the visible ones');
    return jsonb_build_object('error', 'No such check-in among the people you can see. Nothing was deleted.');
  end if;

  select p.id, p.name, p.biz_class into v_person from public.people p where p.id = k.person_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_check_in', v_args, 'refused: person not visible');
    return jsonb_build_object('error', 'No such check-in among the people you can see. Nothing was deleted.');
  end if;

  if k.source <> 'manual' then
    perform agent_private.audit(c.connection_id, 'delete_check_in', v_args, 'refused: only manual check-ins can be deleted');
    return jsonb_build_object('error', 'Only manual check-ins can be deleted (event and message check-ins cannot). Nothing was deleted.');
  end if;

  v_owner := case
    when v_person.biz_class in ('contact', 'prospect', 'customer') then agent_private.target_owner_id(v_person.id)
    else coalesce(k.by_id, v_person.id)
  end;
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if not public.can_edit_person_contact(k.person_id) then
    perform agent_private.audit(c.connection_id, 'delete_check_in', v_args, 'refused: contacts for this person are view-only');
    return jsonb_build_object('error', 'Contacts for this person are view-only or private. Nothing was deleted.');
  end if;

  v_old := jsonb_build_object('id', k.id, 'person_id', k.person_id, 'name', v_person.name, 'date', k.date, 'source', k.source);
  delete from public.contacts x where x.id = k.id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_check_in', v_args, 'refused: not allowed to delete check-in');
    return jsonb_build_object('error', 'You are not allowed to delete this check-in. Nothing was deleted.');
  end if;

  perform agent_private.audit(c.connection_id, 'delete_check_in', v_args, 'deleted check-in ' || k.id, v_old, null);
  return jsonb_build_object(
    'deleted', true,
    'id', k.id,
    'person', jsonb_build_object('id', v_person.id, 'full_name', v_person.name));
end
$$;

create function public.agent_delete_learning(p_entry_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_entry_id, '')), '');
  v_args jsonb := jsonb_build_object('entry_id', p_entry_id);
  l public.learning;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'delete_learning', v_args, 'refused: invalid entry_id');
    return jsonb_build_object('error', 'entry_id is required. Nothing was deleted.');
  end if;

  -- Strictly own learning entries only (never another team member's, even with a downline grant).
  select * into l from public.learning x where x.id = v_id and x.person_id = c.person_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_learning', v_args, 'refused: no such learning entry of yours');
    return jsonb_build_object('error', 'No such learning entry of yours. Nothing was deleted.');
  end if;

  v_old := jsonb_build_object('id', l.id, 'title', l.title, 'kind', l.kind, 'amount', trim_scale(l.amount), 'date', l.date);
  delete from public.learning x where x.id = l.id and x.person_id = c.person_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_learning', v_args, 'refused: not allowed to delete learning entry');
    return jsonb_build_object('error', 'You are not allowed to delete this learning entry. Nothing was deleted.');
  end if;

  perform agent_private.audit(c.connection_id, 'delete_learning', v_args, 'deleted learning ' || l.id, v_old, null);
  return jsonb_build_object('deleted', true, 'id', l.id);
end
$$;

-- ---------------------------------------------------------------------------
-- 6. A2/A3: Sales Parity (list_sales, log_sale, update_sale, delete_sale)
-- ---------------------------------------------------------------------------

create function public.agent_list_sales(
  p_customer_id text default null,
  p_from date default null,
  p_until date default null,
  p_limit int default 50,
  p_offset int default 0
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_cust_id text := nullif(btrim(coalesce(p_customer_id, '')), '');
  v_limit int := least(greatest(coalesce(p_limit, 50), 1), 200);
  v_offset int := greatest(coalesce(p_offset, 0), 0);
  v_args jsonb := jsonb_build_object('customer_id', p_customer_id, 'from', p_from, 'until', p_until,
                                     'limit', v_limit, 'offset', v_offset);
  v_res jsonb;
  v_total int;
  v_note text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  if p_from is not null and p_until is not null and p_until < p_from then
    perform agent_private.audit(c.connection_id, 'list_sales', v_args, 'refused: until before from');
    return jsonb_build_object('error', 'until must not be before from.');
  end if;
  if v_cust_id is not null and not exists (select 1 from public.people p where p.id = v_cust_id) then
    perform agent_private.audit(c.connection_id, 'list_sales', v_args, 'refused: customer not visible');
    return jsonb_build_object('error', 'No such person among the people you can see.');
  end if;

  with hits as (
    select s.id, s.customer_id, cu.name as customer_name,
           s.person_id as seller_id, sl.name as seller_name,
           s.product, s.amount, s.pv, s.date, s.created_at
      from public.sales s
      left join public.people cu on cu.id = s.customer_id
      left join public.people sl on sl.id = s.person_id
     where (v_cust_id is null or s.customer_id = v_cust_id)
       and (p_from is null or s.date >= p_from)
       and (p_until is null or s.date <= p_until)
  ), page as (
    select * from hits order by date desc, created_at desc, id limit v_limit offset v_offset
  )
  select jsonb_build_object(
           'total', (select count(*) from hits),
           'rows', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'id', g.id,
                      'customer_id', g.customer_id,
                      'customer_name', g.customer_name,
                      'seller_id', g.seller_id,
                      'seller_name', g.seller_name,
                      'product', g.product,
                      'amount', g.amount,
                      'pv', g.pv,
                      'date', g.date,
                      'created_at', agent_private.fmt_utc(g.created_at))
                    order by g.date desc, g.created_at desc, g.id)
               from page g), '[]'::jsonb))
    into v_res;

  v_total := (v_res ->> 'total')::int;
  v_note := case
    when v_total = 0 then 'No visible sales match those filters.'
    when jsonb_array_length(v_res -> 'rows') = 0 then 'offset is past the last sale (total ' || v_total || ').'
  end;
  v_out := jsonb_build_object('total', v_total, 'limit', v_limit, 'offset', v_offset, 'sales', v_res -> 'rows')
           || case when v_note is null then '{}'::jsonb else jsonb_build_object('note', v_note) end;
  perform agent_private.audit(c.connection_id, 'list_sales', v_args,
                              jsonb_array_length(v_res -> 'rows') || ' of ' || v_total || ' rows');
  return v_out;
end
$$;

create function public.agent_log_sale(
  p_customer_id text,
  p_product text,
  p_amount numeric default null,
  p_pv numeric default null,
  p_date date default null
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_cust_id text := nullif(btrim(coalesce(p_customer_id, '')), '');
  v_product text := btrim(coalesce(p_product, ''));
  v_date date;
  v_args jsonb := jsonb_build_object('customer_id', p_customer_id, 'product', p_product,
                                     'amount', p_amount, 'pv', p_pv, 'date', p_date);
  v_cust record;
  v_owner text;
  v_id text := gen_random_uuid()::text;
  v_out jsonb;
  v_audit jsonb;
begin
  select * into c from agent_private.ctx(true);
  v_date := coalesce(p_date, app_private.workspace_today(c.workspace_id));

  if v_cust_id is null or char_length(v_cust_id) > 100 then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'refused: invalid customer_id');
    return jsonb_build_object('error', 'customer_id is required. Nothing was logged.');
  end if;
  if char_length(v_product) not between 1 and 200 then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'refused: invalid product');
    return jsonb_build_object('error', 'product must be 1 to 200 characters. Nothing was logged.');
  end if;
  if p_amount is not null and p_amount < 0 then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'refused: negative amount');
    return jsonb_build_object('error', 'amount must be 0 or greater. Nothing was logged.');
  end if;
  if p_pv is not null and p_pv < 0 then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'refused: negative pv');
    return jsonb_build_object('error', 'pv must be 0 or greater. Nothing was logged.');
  end if;
  if v_date not between date '2000-01-01' and date '2100-01-01' then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'refused: invalid date');
    return jsonb_build_object('error', 'date must be between 2000-01-01 and 2100-01-01. Nothing was logged.');
  end if;

  select p.id, p.name, p.biz_class, p.archived_at into v_cust from public.people p where p.id = v_cust_id;
  if not found or v_cust.archived_at is not null then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'refused: customer not visible or archived');
    return jsonb_build_object('error', 'No such active customer or team member among the people you can see. Nothing was logged.');
  end if;

  v_owner := agent_private.target_owner_id(v_cust.id);
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if not public.sales_can_write_customer(v_cust.id) then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'refused: sales access for this person is view-only or private');
    return jsonb_build_object('error', 'Sales for this person are view-only or private. Nothing was logged.');
  end if;

  begin
    insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv)
    values (v_id, c.workspace_id, v_cust.id, v_product, v_date, round(p_amount, 2), round(p_pv, 2));
  exception when insufficient_privilege or check_violation then
    perform agent_private.audit(c.connection_id, 'log_sale', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was logged.');
  end;

  select jsonb_build_object(
           'id', s.id, 'customer_id', s.customer_id, 'customer_name', v_cust.name,
           'seller_id', s.person_id, 'product', s.product, 'amount', s.amount,
           'pv', s.pv, 'date', s.date, 'created_at', agent_private.fmt_utc(s.created_at)),
         jsonb_build_object(
           'id', s.id, 'customer_id', s.customer_id, 'name', v_cust.name,
           'product', s.product, 'amount', s.amount, 'pv', s.pv, 'date', s.date)
    into v_out, v_audit
    from public.sales s where s.id = v_id;

  perform agent_private.audit(c.connection_id, 'log_sale', v_args, 'logged sale ' || v_id, null, v_audit);
  return v_out;
end
$$;

create function public.agent_update_sale(p_sale_id text, p_patch jsonb) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_sale_id, '')), '');
  v_args jsonb := jsonb_build_object('sale_id', p_sale_id, 'patch', p_patch);
  v_allowed constant text[] := array['product', 'amount', 'pv', 'date'];
  v_key text;
  s public.sales;
  v_cust_name text;
  v_owner text;
  v_product text;
  v_amount numeric(12, 2);
  v_pv numeric(10, 2);
  v_date date;
  v_old jsonb;
  v_new jsonb;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: invalid sale_id');
    return jsonb_build_object('error', 'sale_id is required. Nothing was changed.');
  end if;
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of product, amount, pv, date.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    if not (v_key = any(v_allowed)) then
      perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: field ' || left(v_key, 40) || ' is not allowed');
      return jsonb_build_object('error',
        'Only product, amount, pv and date can be changed; "' || left(v_key, 40) || '" cannot. Nothing was changed.');
    end if;
  end loop;

  select * into s from public.sales x where x.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: no such sale among the visible ones');
    return jsonb_build_object('error', 'No such sale among the sales you can see. Nothing was changed.');
  end if;

  select cu.name into v_cust_name from public.people cu where cu.id = s.customer_id;
  v_owner := coalesce(s.person_id, agent_private.target_owner_id(s.customer_id));
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if not public.sales_can_write_customer(s.customer_id)
     or not (s.person_id is not distinct from s.customer_id or public.sales_pre_reg_access(s.customer_id, true)) then
    perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: sales access for this person is view-only or private');
    return jsonb_build_object('error', 'Sales for this person are view-only or private. Nothing was changed.');
  end if;

  v_product := s.product;
  v_amount := s.amount;
  v_pv := s.pv;
  v_date := s.date;

  if p_patch ? 'product' then
    if jsonb_typeof(p_patch -> 'product') <> 'string' or char_length(btrim(p_patch ->> 'product')) not between 1 and 200 then
      perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: bad value for product');
      return jsonb_build_object('error', '"product" must be text of 1 to 200 characters. Nothing was changed.');
    end if;
    v_product := btrim(p_patch ->> 'product');
  end if;
  if p_patch ? 'amount' then
    if jsonb_typeof(p_patch -> 'amount') = 'null' then
      v_amount := null;
    elsif jsonb_typeof(p_patch -> 'amount') = 'number' and (p_patch ->> 'amount')::numeric >= 0 then
      v_amount := round((p_patch ->> 'amount')::numeric, 2);
    else
      perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: bad value for amount');
      return jsonb_build_object('error', '"amount" must be a non-negative number or null. Nothing was changed.');
    end if;
  end if;
  if p_patch ? 'pv' then
    if jsonb_typeof(p_patch -> 'pv') = 'null' then
      v_pv := null;
    elsif jsonb_typeof(p_patch -> 'pv') = 'number' and (p_patch ->> 'pv')::numeric >= 0 then
      v_pv := round((p_patch ->> 'pv')::numeric, 2);
    else
      perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: bad value for pv');
      return jsonb_build_object('error', '"pv" must be a non-negative number or null. Nothing was changed.');
    end if;
  end if;
  if p_patch ? 'date' then
    if jsonb_typeof(p_patch -> 'date') = 'string' and (p_patch ->> 'date') ~ '^\d{4}-\d{2}-\d{2}$' then
      begin
        v_date := (p_patch ->> 'date')::date;
      exception when others then
        perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: bad value for date');
        return jsonb_build_object('error', '"date" must be a valid YYYY-MM-DD date. Nothing was changed.');
      end;
      if v_date not between date '2000-01-01' and date '2100-01-01' then
        perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: date out of range');
        return jsonb_build_object('error', '"date" must be between 2000-01-01 and 2100-01-01. Nothing was changed.');
      end if;
    else
      perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: bad value for date');
      return jsonb_build_object('error', '"date" must be a valid YYYY-MM-DD date. Nothing was changed.');
    end if;
  end if;

  v_old := jsonb_build_object('id', s.id, 'customer_id', s.customer_id, 'name', v_cust_name,
                              'product', s.product, 'amount', s.amount, 'pv', s.pv, 'date', s.date);
  v_new := jsonb_build_object('id', s.id, 'customer_id', s.customer_id, 'name', v_cust_name,
                              'product', v_product, 'amount', v_amount, 'pv', v_pv, 'date', v_date);

  begin
    update public.sales x
       set product = v_product, amount = v_amount, pv = v_pv, date = v_date
     where x.id = s.id;
  exception when insufficient_privilege or check_violation then
    perform agent_private.audit(c.connection_id, 'update_sale', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was changed.');
  end;
  if not found then
    perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'refused: not allowed to update sale');
    return jsonb_build_object('error', 'You are not allowed to update this sale. Nothing was changed.');
  end if;

  select jsonb_build_object(
           'id', x.id, 'customer_id', x.customer_id, 'customer_name', v_cust_name,
           'seller_id', x.person_id, 'product', x.product, 'amount', x.amount,
           'pv', x.pv, 'date', x.date, 'created_at', agent_private.fmt_utc(x.created_at))
    into v_out
    from public.sales x where x.id = s.id;

  perform agent_private.audit(c.connection_id, 'update_sale', v_args, 'updated sale ' || s.id, v_old, v_new);
  return v_out;
end
$$;

create function public.agent_delete_sale(p_sale_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_sale_id, '')), '');
  v_args jsonb := jsonb_build_object('sale_id', p_sale_id);
  s public.sales;
  v_cust_name text;
  v_owner text;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'delete_sale', v_args, 'refused: invalid sale_id');
    return jsonb_build_object('error', 'sale_id is required. Nothing was deleted.');
  end if;

  select * into s from public.sales x where x.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_sale', v_args, 'refused: no such sale among the visible ones');
    return jsonb_build_object('error', 'No such sale among the sales you can see. Nothing was deleted.');
  end if;

  select cu.name into v_cust_name from public.people cu where cu.id = s.customer_id;
  v_owner := coalesce(s.person_id, agent_private.target_owner_id(s.customer_id));
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if not public.sales_can_write_customer(s.customer_id)
     or not (s.person_id is not distinct from s.customer_id or public.sales_pre_reg_access(s.customer_id, true)) then
    perform agent_private.audit(c.connection_id, 'delete_sale', v_args, 'refused: sales access for this person is view-only or private');
    return jsonb_build_object('error', 'Sales for this person are view-only or private. Nothing was deleted.');
  end if;

  v_old := jsonb_build_object('id', s.id, 'customer_id', s.customer_id, 'name', v_cust_name,
                              'product', s.product, 'amount', s.amount, 'pv', s.pv, 'date', s.date);
  delete from public.sales x where x.id = s.id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_sale', v_args, 'refused: not allowed to delete sale');
    return jsonb_build_object('error', 'You are not allowed to delete this sale. Nothing was deleted.');
  end if;

  perform agent_private.audit(c.connection_id, 'delete_sale', v_args, 'deleted sale ' || s.id, v_old, null);
  return jsonb_build_object('deleted', true, 'id', s.id);
end
$$;

-- ---------------------------------------------------------------------------
-- 7. A2/A3: Events Parity (create_event, update_event, delete_event)
-- ---------------------------------------------------------------------------

create function public.agent_create_event(
  p_name text,
  p_date date,
  p_end_date date default null,
  p_location text default null,
  p_category_id text default null,
  p_format text default 'in_person',
  p_start_time time default null,
  p_end_time time default null,
  p_notes text default null,
  p_ticket_url text default null
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := gen_random_uuid()::text;
  v_name text := btrim(coalesce(p_name, ''));
  v_loc text := nullif(btrim(coalesce(p_location, '')), '');
  v_cat text := nullif(btrim(coalesce(p_category_id, '')), '');
  v_fmt text := coalesce(nullif(btrim(coalesce(p_format, '')), ''), 'in_person');
  v_notes text := nullif(btrim(coalesce(p_notes, '')), '');
  v_url text := nullif(btrim(coalesce(p_ticket_url, '')), '');
  v_args jsonb := jsonb_build_object('name', p_name, 'date', p_date, 'end_date', p_end_date,
                                     'location', p_location, 'category_id', p_category_id, 'format', p_format,
                                     'start_time', p_start_time, 'end_time', p_end_time,
                                     'notes', p_notes, 'ticket_url', p_ticket_url);
  v_problem text;
  v_out jsonb;
  v_audit jsonb;
begin
  select * into c from agent_private.ctx(true);

  if char_length(v_name) not between 1 and 200 then
    v_problem := 'name must be 1 to 200 characters.';
  elsif p_date is null or p_date not between date '2000-01-01' and date '2100-01-01' then
    v_problem := 'date is required (2000-01-01 to 2100-01-01).';
  elsif p_end_date is not null and (p_end_date < p_date or p_end_date > date '2100-01-01') then
    v_problem := 'end_date must not be before date.';
  elsif char_length(coalesce(p_location, '')) > 200 then
    v_problem := 'location must be at most 200 characters.';
  elsif v_fmt not in ('in_person', 'virtual', 'both') then
    v_problem := 'format must be in_person, virtual, or both.';
  elsif p_end_time is not null and p_start_time is null then
    v_problem := 'end_time requires start_time.';
  elsif p_start_time is not null and extract(second from p_start_time) <> 0 then
    v_problem := 'start_time must be HH:MM.';
  elsif p_end_time is not null and extract(second from p_end_time) <> 0 then
    v_problem := 'end_time must be HH:MM.';
  elsif not public.event_times_ok(coalesce(p_end_date - p_date, 0), p_start_time, p_end_time) then
    v_problem := 'On a one-day event, end_time must be after start_time.';
  elsif char_length(coalesce(p_notes, '')) > 4000 then
    v_problem := 'notes must be at most 4000 characters.';
  elsif v_url is not null and (char_length(v_url) > 2000 or v_url !~* '^https?://[^\s]+$') then
    v_problem := 'ticket_url must be an http(s) URL of at most 2000 characters.';
  elsif v_cat is not null and not exists (
    select 1 from public.event_categories ec
     where ec.id = v_cat and ec.workspace_id = c.workspace_id and ec.archived_at is null
  ) then
    v_problem := 'That category_id is not an active event category for this workspace.';
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'create_event', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was created.');
  end if;

  begin
    insert into public.events (
      id, workspace_id, name, category_id, date, end_date, location,
      notes, format, ticket_url, start_time, end_time, created_by
    ) values (
      v_id, c.workspace_id, v_name, v_cat, p_date, p_end_date, v_loc,
      v_notes, v_fmt, v_url, p_start_time, p_end_time, c.person_id
    );
  exception when insufficient_privilege or check_violation then
    perform agent_private.audit(c.connection_id, 'create_event', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was created.');
  end;

  select jsonb_build_object(
           'id', e.id, 'name', e.name, 'category_id', e.category_id,
           'date', e.date, 'end_date', e.end_date, 'location', e.location,
           'format', e.format, 'start_time', to_char(e.start_time, 'HH24:MI'),
           'end_time', to_char(e.end_time, 'HH24:MI'),
           'notes', e.notes, 'ticket_url', e.ticket_url,
           'created_by', e.created_by),
         jsonb_build_object('id', e.id, 'name', e.name, 'date', e.date, 'category_id', e.category_id)
    into v_out, v_audit
    from public.events e where e.id = v_id;

  perform agent_private.audit(c.connection_id, 'create_event', v_args, 'created event ' || v_id, null, v_audit);
  return v_out;
end
$$;

create function public.agent_update_event(p_event_id text, p_patch jsonb) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_event_id, '')), '');
  v_args jsonb := jsonb_build_object('event_id', p_event_id, 'patch', p_patch);
  v_allowed constant text[] := array[
    'name', 'date', 'end_date', 'location', 'category_id', 'format',
    'start_time', 'end_time', 'notes', 'ticket_url'
  ];
  v_key text;
  e public.events;
  v_name text;
  v_date date;
  v_end_date date;
  v_location text;
  v_category_id text;
  v_format text;
  v_start_time time;
  v_end_time time;
  v_notes text;
  v_ticket_url text;
  v_problem text;
  v_old jsonb;
  v_new jsonb;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'update_event', v_args, 'refused: invalid event_id');
    return jsonb_build_object('error', 'event_id is required. Nothing was changed.');
  end if;
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_event', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: provide at least one event field.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    if not (v_key = any(v_allowed)) then
      perform agent_private.audit(c.connection_id, 'update_event', v_args, 'refused: field ' || left(v_key, 40) || ' is not allowed');
      return jsonb_build_object('error', '"' || left(v_key, 40) || '" cannot be changed here. Nothing was changed.');
    end if;
  end loop;

  select * into e from public.events x where x.id = v_id and x.workspace_id = c.workspace_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'update_event', v_args, 'refused: no such event');
    return jsonb_build_object('error', 'No such event. Nothing was changed.');
  end if;

  if e.created_by is distinct from c.person_id
     and not public.is_moderator_or_leader()
     and not public.is_deputy() then
    perform agent_private.audit(c.connection_id, 'update_event', v_args, 'refused: not authorized to edit event');
    return jsonb_build_object('error', 'Only the organizer, a moderator or a team leader can change this event. Nothing was changed.');
  end if;

  v_name := e.name;
  v_date := e.date;
  v_end_date := e.end_date;
  v_location := e.location;
  v_category_id := e.category_id;
  v_format := e.format;
  v_start_time := e.start_time;
  v_end_time := e.end_time;
  v_notes := e.notes;
  v_ticket_url := e.ticket_url;

  if p_patch ? 'name' then
    if jsonb_typeof(p_patch -> 'name') <> 'string' or char_length(btrim(p_patch ->> 'name')) not between 1 and 200 then
      v_problem := 'name must be 1 to 200 characters.';
    else
      v_name := btrim(p_patch ->> 'name');
    end if;
  end if;
  if v_problem is null and p_patch ? 'date' then
    if jsonb_typeof(p_patch -> 'date') = 'string' and (p_patch ->> 'date') ~ '^\d{4}-\d{2}-\d{2}$' then
      begin
        v_date := (p_patch ->> 'date')::date;
      exception when others then
        v_problem := 'date must be a real date, YYYY-MM-DD.';
      end;
    else
      v_problem := 'date must be a real date, YYYY-MM-DD.';
    end if;
  end if;
  if v_problem is null and p_patch ? 'end_date' then
    if jsonb_typeof(p_patch -> 'end_date') = 'null' then
      v_end_date := null;
    elsif jsonb_typeof(p_patch -> 'end_date') = 'string' and (p_patch ->> 'end_date') ~ '^\d{4}-\d{2}-\d{2}$' then
      begin
        v_end_date := (p_patch ->> 'end_date')::date;
      exception when others then
        v_problem := 'end_date must be a real date, YYYY-MM-DD, or null.';
      end;
    else
      v_problem := 'end_date must be a real date, YYYY-MM-DD, or null.';
    end if;
  end if;
  if v_problem is null and v_end_date is not null and v_end_date < v_date then
    v_problem := 'end_date must not be before date.';
  end if;
  if v_problem is null and p_patch ? 'location' then
    if jsonb_typeof(p_patch -> 'location') not in ('string', 'null') or char_length(coalesce(p_patch ->> 'location', '')) > 200 then
      v_problem := 'location must be text of at most 200 characters or null.';
    else
      v_location := nullif(btrim(coalesce(p_patch ->> 'location', '')), '');
    end if;
  end if;
  if v_problem is null and p_patch ? 'notes' then
    if jsonb_typeof(p_patch -> 'notes') not in ('string', 'null') or char_length(coalesce(p_patch ->> 'notes', '')) > 4000 then
      v_problem := 'notes must be text of at most 4000 characters or null.';
    else
      v_notes := nullif(btrim(coalesce(p_patch ->> 'notes', '')), '');
    end if;
  end if;
  if v_problem is null and p_patch ? 'category_id' then
    if jsonb_typeof(p_patch -> 'category_id') <> 'string' or btrim(coalesce(p_patch ->> 'category_id', '')) = '' then
      v_problem := 'category_id must be a non-empty string.';
    else
      v_category_id := btrim(p_patch ->> 'category_id');
    end if;
  end if;
  if v_problem is null and p_patch ? 'format' then
    if jsonb_typeof(p_patch -> 'format') <> 'string' or (p_patch ->> 'format') not in ('in_person', 'virtual', 'both') then
      v_problem := 'format must be in_person, virtual, or both.';
    else
      v_format := p_patch ->> 'format';
    end if;
  end if;
  if v_problem is null and p_patch ? 'start_time' then
    if jsonb_typeof(p_patch -> 'start_time') = 'null' then
      v_start_time := null;
    elsif jsonb_typeof(p_patch -> 'start_time') = 'string' and (p_patch ->> 'start_time') ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' then
      v_start_time := (p_patch ->> 'start_time')::time;
    else
      v_problem := 'start_time must be HH:MM (24h) or null.';
    end if;
  end if;
  if v_problem is null and p_patch ? 'end_time' then
    if jsonb_typeof(p_patch -> 'end_time') = 'null' then
      v_end_time := null;
    elsif jsonb_typeof(p_patch -> 'end_time') = 'string' and (p_patch ->> 'end_time') ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' then
      v_end_time := (p_patch ->> 'end_time')::time;
    else
      v_problem := 'end_time must be HH:MM (24h) or null.';
    end if;
  end if;
  if v_problem is null and not public.event_times_ok(coalesce(v_end_date - v_date, 0), v_start_time, v_end_time) then
    v_problem := 'end_time requires start_time and must follow start_time on one-day events.';
  end if;
  if v_problem is null and p_patch ? 'ticket_url' then
    if jsonb_typeof(p_patch -> 'ticket_url') = 'null' then
      v_ticket_url := null;
    elsif jsonb_typeof(p_patch -> 'ticket_url') = 'string'
          and (nullif(btrim(p_patch ->> 'ticket_url'), '') is null
               or (char_length(btrim(p_patch ->> 'ticket_url')) <= 2000 and btrim(p_patch ->> 'ticket_url') ~* '^https?://[^\s]+$')) then
      v_ticket_url := nullif(btrim(p_patch ->> 'ticket_url'), '');
    else
      v_problem := 'ticket_url must be an http(s) URL of at most 2000 characters or null.';
    end if;
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'update_event', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was changed.');
  end if;

  v_old := jsonb_build_object('id', e.id, 'name', e.name, 'date', e.date, 'location', e.location, 'category_id', e.category_id);
  v_new := jsonb_build_object('id', e.id, 'name', v_name, 'date', v_date, 'location', v_location, 'category_id', v_category_id);

  begin
    update public.events x
       set name = v_name, date = v_date, end_date = v_end_date, location = v_location,
           category_id = v_category_id, format = v_format, start_time = v_start_time,
           end_time = v_end_time, notes = v_notes, ticket_url = v_ticket_url
     where x.id = e.id;
  exception when insufficient_privilege or check_violation then
    perform agent_private.audit(c.connection_id, 'update_event', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was changed.');
  end;

  select jsonb_build_object(
           'id', x.id, 'name', x.name, 'category_id', x.category_id,
           'date', x.date, 'end_date', x.end_date, 'location', x.location,
           'format', x.format, 'start_time', to_char(x.start_time, 'HH24:MI'),
           'end_time', to_char(x.end_time, 'HH24:MI'),
           'notes', x.notes, 'ticket_url', x.ticket_url, 'created_by', x.created_by)
    into v_out from public.events x where x.id = e.id;

  perform agent_private.audit(c.connection_id, 'update_event', v_args, 'updated event ' || e.id, v_old, v_new);
  return v_out;
end
$$;

create function public.agent_delete_event(p_event_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_event_id, '')), '');
  v_args jsonb := jsonb_build_object('event_id', p_event_id);
  e public.events;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'delete_event', v_args, 'refused: invalid event_id');
    return jsonb_build_object('error', 'event_id is required. Nothing was deleted.');
  end if;

  select * into e from public.events x where x.id = v_id and x.workspace_id = c.workspace_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_event', v_args, 'refused: no such event');
    return jsonb_build_object('error', 'No such event. Nothing was deleted.');
  end if;

  if e.created_by is distinct from c.person_id
     and not public.is_moderator_or_leader()
     and not public.is_deputy() then
    perform agent_private.audit(c.connection_id, 'delete_event', v_args, 'refused: not authorized to delete event');
    return jsonb_build_object('error', 'Only the organizer, a moderator or a team leader can delete this event. Nothing was deleted.');
  end if;

  v_old := jsonb_build_object('id', e.id, 'name', e.name, 'date', e.date, 'category_id', e.category_id);
  delete from public.events x where x.id = e.id;
  if not found then
    perform agent_private.audit(c.connection_id, 'delete_event', v_args, 'refused: not allowed to delete event');
    return jsonb_build_object('error', 'You are not allowed to delete this event. Nothing was deleted.');
  end if;

  perform agent_private.audit(c.connection_id, 'delete_event', v_args, 'deleted event ' || e.id, v_old, null);
  return jsonb_build_object('deleted', true, 'id', e.id);
end
$$;

-- ---------------------------------------------------------------------------
-- 8. A2/A3: Customer Columns, Customer Moves & Dual-Board Move Undo
-- ---------------------------------------------------------------------------

create function public.agent_list_customer_columns(p_person_id text default null) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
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
         or public.board_card_access('customer', p.id, false)
       );
    if not found then
      perform agent_private.audit(c.connection_id, 'list_customer_columns', v_args,
                                  'refused: no such person among the visible ones');
      return jsonb_build_object('error', 'No such person among the people you can see.');
    end if;
    v_owner := case
      when v_p.biz_class in ('contact', 'prospect', 'customer')
      then coalesce(v_p.owner_id, v_p.sponsor_id, c.person_id)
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
    select s.stage_key, s.name from public.effective_stage_names(true) s where s.pipeline = 'customer'
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', bc.id,
           'name', coalesce(sn.name, bc.label),
           'band', bc.band,
           'kind', bc.kind) order by bc.ord), '[]'::jsonb)
    into v_cols
    from app_private.board_columns('customer', v_board_owner) bc
    left join sn on sn.stage_key = bc.id;

  v_out := jsonb_build_object(
    'board', 'customer',
    'owner', jsonb_build_object('id', v_owner, 'full_name', v_owner_name),
    'columns', v_cols);
  perform agent_private.audit(c.connection_id, 'list_customer_columns', v_args,
                              jsonb_array_length(v_cols) || ' columns');
  return v_out;
end
$$;

create function public.agent_move_customer_card(
  p_person_id text,
  p_to_column text,
  p_revisit_at date default null,
  p_revisit_note text default null
) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_revisit_note text := nullif(btrim(coalesce(p_revisit_note, '')), '');
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'to_column', p_to_column,
                                     'revisit_at', p_revisit_at, 'revisit_note', p_revisit_note);
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_to text := nullif(btrim(coalesce(p_to_column, '')), '');
  v_p record;
  v_owner text;
  v_team_owner text;
  v_band text;
  v_old_col text;
  v_old_revisit_at date;
  v_old_revisit_note text;
  v_problem text;
  v_stamp jsonb;
  v_move_res jsonb;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_pid is null or char_length(v_pid) > 100 then
    v_problem := 'person_id is required (at most 100 characters).';
  elsif v_to is null or char_length(v_to) > 100 then
    v_problem := 'to_column is required (at most 100 characters).';
  elsif char_length(coalesce(p_revisit_note, '')) > 500 then
    v_problem := 'revisit_note must be at most 500 characters.';
  else
    select p.id, p.name, p.biz_class, p.sponsor_id, p.owner_id into v_p
      from public.people p
     where p.id = v_pid
       and p.archived_at is null
       and (
         p.biz_class in ('apprentice', 'ibo')
         or public.board_card_access('customer', p.id, false)
       );
    if not found then
      v_problem := 'No such contact among the people you can see.';
    elsif v_p.biz_class not in ('contact', 'prospect', 'customer') then
      v_problem := 'Only contacts move on the customer pipeline.';
    end if;
  end if;

  if v_problem is null then
    v_owner := coalesce(v_p.owner_id, v_p.sponsor_id, c.person_id);
    v_team_owner := coalesce(public.contact_team_owner(v_pid), v_owner);
    perform agent_private.require_target_ownership_or_downline_grant(v_team_owner);

    if not public.board_card_access('customer', v_pid, true) then
      perform agent_private.audit(c.connection_id, 'move_customer_card', v_args,
                                  'refused: customer pipeline for this person is view-only');
      return jsonb_build_object('error', 'Customer pipeline for this person is view-only. Nothing was moved.');
    end if;

    v_band := case
      when v_to in ('contact', 'first_meeting', 'first_sale', 'on_ditto') then v_to
      when v_to = 'not_contacted' then 'start'
      when v_to in ('not_now', 'referral_source', 'not_interested', 'do_not_contact') then 'out'
    end;
    if v_band is null then
      select s.band into v_band from public.customer_steps s
       where s.id = v_to and s.workspace_id = c.workspace_id
         and (s.owner_id in (select sc.person_id from public.sponsor_chain(v_team_owner) sc)
              or s.owner_id in (select public.my_chain_ids()));
    end if;
    if v_band is null then
      v_problem := 'That column is not on this board. Use list_customer_columns to see the columns on the customer board.';
    end if;
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'move_customer_card', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was moved.');
  end if;

  select k.column_id, k.revisit_at, k.revisit_note
    into v_old_col, v_old_revisit_at, v_old_revisit_note
    from public.customer_cards k where k.entry_id = v_pid;
  v_stamp := agent_private.card_stamp('customer', v_pid);

  if coalesce(v_old_col, 'not_contacted') = v_to
     and (v_to not in ('not_now', 'referral_source', 'not_interested')
          or (v_old_revisit_at is not distinct from p_revisit_at
              and v_old_revisit_note is not distinct from v_revisit_note)) then
    select d into v_doc from agent_private.card_docs(array['customer'], array[v_pid], c.person_id, c.workspace_id, 0) d;
    perform agent_private.audit(c.connection_id, 'move_customer_card', v_args, 'already in ' || v_to,
                                v_stamp || jsonb_build_object('column_id', v_old_col),
                                v_stamp || jsonb_build_object('column_id', v_to));
    return v_doc || jsonb_build_object('from_column', v_old_col, 'note', 'That card is already in that column.');
  end if;

  begin
    v_move_res := public.move_customer_card(
      v_pid, v_to, null, null, null, null, null, p_revisit_at, v_revisit_note
    );
  exception when insufficient_privilege then
    perform agent_private.audit(c.connection_id, 'move_customer_card', v_args, left('refused: ' || lower(sqlerrm), 500));
    return jsonb_build_object('error', sqlerrm || '. Nothing was moved.');
  end;

  select d into v_doc from agent_private.card_docs(array['customer'], array[v_pid], c.person_id, c.workspace_id, 0) d;
  perform agent_private.audit(c.connection_id, 'move_customer_card', v_args, 'moved to ' || v_to,
                              v_stamp || jsonb_build_object('column_id', v_old_col),
                              v_stamp || jsonb_build_object('column_id', v_to));
  return v_doc || jsonb_build_object('from_column', v_old_col, 'move_id', v_move_res -> 'move' ->> 'id');
end
$$;

create function public.agent_undo_pipeline_move(p_move_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_move_id, '')), '');
  v_args jsonb := jsonb_build_object('move_id', p_move_id);
  pm public.pipeline_moves;
  v_p record;
  v_owner text;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: invalid move_id');
    return jsonb_build_object('error', 'move_id is required. Nothing was undone.');
  end if;

  select * into pm from public.pipeline_moves m where m.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: no such move among the visible ones');
    return jsonb_build_object('error', 'No such pipeline move among the moves you can see. Nothing was undone.');
  end if;

  select p.id, p.name, p.biz_class into v_p from public.people p where p.id = pm.person_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: person not visible');
    return jsonb_build_object('error', 'No such pipeline move among the moves you can see. Nothing was undone.');
  end if;

  -- Safety floor: never demote/un-register a registered team member or anyone with a login.
  if pm.to_column = 'registered' or v_p.biz_class in ('apprentice', 'ibo') or agent_private.person_has_login(v_p.id) then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: cannot undo move of registered person');
    return jsonb_build_object('error', 'Registered team member moves cannot be undone through this connector. Nothing was undone.');
  end if;

  v_owner := agent_private.target_owner_id(v_p.id);
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if pm.moved_by is distinct from c.person_id then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: only the mover may undo');
    return jsonb_build_object('error', 'You can only undo moves you made yourself. Nothing was undone.');
  end if;
  if pm.moved_at <= now() - interval '1 hour' then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: move is older than 1 hour');
    return jsonb_build_object('error', 'Moves older than 1 hour cannot be undone. Nothing was undone.');
  end if;
  if not app_private.pipeline_move_is_latest(pm.id) then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: not the latest move');
    return jsonb_build_object('error', 'Only the latest move on a card can be undone. Nothing was undone.');
  end if;
  if not public.can_undo_pipeline_move(pm.id) then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: not allowed to undo move');
    return jsonb_build_object('error', 'You are not allowed to undo this move. Nothing was undone.');
  end if;

  v_old := jsonb_build_object('id', pm.id, 'person_id', v_p.id, 'name', v_p.name,
                              'from_column', pm.from_column, 'to_column', pm.to_column);
  delete from public.pipeline_moves m where m.id = pm.id;
  if not found then
    perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'refused: undo blocked by RLS');
    return jsonb_build_object('error', 'You are not allowed to undo this move. Nothing was undone.');
  end if;

  perform agent_private.audit(c.connection_id, 'undo_pipeline_move', v_args, 'undid move ' || pm.id, v_old, null);
  return jsonb_build_object(
    'undone', true,
    'move_id', pm.id,
    'person_id', v_p.id,
    'restored_column', coalesce(pm.from_column, 'not_contacted'));
end
$$;

create function public.agent_undo_customer_move(p_move_id text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := nullif(btrim(coalesce(p_move_id, '')), '');
  v_args jsonb := jsonb_build_object('move_id', p_move_id);
  cm public.customer_moves;
  v_p record;
  v_owner text;
  v_old jsonb;
begin
  select * into c from agent_private.ctx('delete');
  if v_id is null or char_length(v_id) > 100 then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: invalid move_id');
    return jsonb_build_object('error', 'move_id is required. Nothing was undone.');
  end if;

  select * into cm from public.customer_moves m where m.id = v_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: no such move among the visible ones');
    return jsonb_build_object('error', 'No such customer move among the moves you can see. Nothing was undone.');
  end if;

  select p.id, p.name, p.biz_class into v_p from public.people p where p.id = cm.entry_id;
  if not found then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: contact not visible');
    return jsonb_build_object('error', 'No such customer move among the moves you can see. Nothing was undone.');
  end if;

  v_owner := agent_private.target_owner_id(v_p.id);
  perform agent_private.require_target_ownership_or_downline_grant(v_owner);

  if cm.moved_by is distinct from c.person_id then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: only the mover may undo');
    return jsonb_build_object('error', 'You can only undo moves you made yourself. Nothing was undone.');
  end if;
  if cm.moved_at <= now() - interval '1 hour' then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: move is older than 1 hour');
    return jsonb_build_object('error', 'Moves older than 1 hour cannot be undone. Nothing was undone.');
  end if;
  if not app_private.customer_move_is_latest(cm.id) then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: not the latest move');
    return jsonb_build_object('error', 'Only the latest move on a card can be undone. Nothing was undone.');
  end if;
  if not public.board_card_access('customer', cm.entry_id, true) then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: customer card is view-only');
    return jsonb_build_object('error', 'Customer pipeline for this person is view-only. Nothing was undone.');
  end if;

  v_old := jsonb_build_object('id', cm.id, 'person_id', v_p.id, 'name', v_p.name,
                              'from_column', cm.from_column, 'to_column', cm.to_column);
  delete from public.customer_moves m where m.id = cm.id;
  if not found then
    perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'refused: undo blocked by RLS');
    return jsonb_build_object('error', 'You are not allowed to undo this move. Nothing was undone.');
  end if;

  perform agent_private.audit(c.connection_id, 'undo_customer_move', v_args, 'undid customer move ' || cm.id, v_old, null);
  return jsonb_build_object(
    'undone', true,
    'move_id', cm.id,
    'person_id', v_p.id,
    'restored_column', coalesce(cm.from_column, 'not_contacted'));
end
$$;

-- ---------------------------------------------------------------------------
-- 9. Lockdown EXECUTE grants on all replaced and new agent_* functions
-- ---------------------------------------------------------------------------

revoke all on function
  public.agent_add_prospect(text, text, text, text, text),
  public.agent_add_customer(text, text, text, text, text, text, text, text),
  public.agent_move_pipeline_card(text, text, date, text),
  public.agent_archive_contact(text),
  public.agent_delete_contact(text),
  public.agent_restore_contact(text),
  public.agent_list_archived_contacts(text, int, int),
  public.agent_delete_card_task(text),
  public.agent_delete_card_note(text),
  public.agent_delete_check_in(text),
  public.agent_delete_learning(text),
  public.agent_list_sales(text, date, date, int, int),
  public.agent_log_sale(text, text, numeric, numeric, date),
  public.agent_update_sale(text, jsonb),
  public.agent_delete_sale(text),
  public.agent_create_event(text, date, date, text, text, text, time, time, text, text),
  public.agent_update_event(text, jsonb),
  public.agent_delete_event(text),
  public.agent_list_customer_columns(text),
  public.agent_move_customer_card(text, text, date, text),
  public.agent_undo_pipeline_move(text),
  public.agent_undo_customer_move(text)
  from public, anon, service_role;

grant execute on function
  public.agent_add_prospect(text, text, text, text, text),
  public.agent_add_customer(text, text, text, text, text, text, text, text),
  public.agent_move_pipeline_card(text, text, date, text),
  public.agent_archive_contact(text),
  public.agent_delete_contact(text),
  public.agent_restore_contact(text),
  public.agent_list_archived_contacts(text, int, int),
  public.agent_delete_card_task(text),
  public.agent_delete_card_note(text),
  public.agent_delete_check_in(text),
  public.agent_delete_learning(text),
  public.agent_list_sales(text, date, date, int, int),
  public.agent_log_sale(text, text, numeric, numeric, date),
  public.agent_update_sale(text, jsonb),
  public.agent_delete_sale(text),
  public.agent_create_event(text, date, date, text, text, text, time, time, text, text),
  public.agent_update_event(text, jsonb),
  public.agent_delete_event(text),
  public.agent_list_customer_columns(text),
  public.agent_move_customer_card(text, text, date, text),
  public.agent_undo_pipeline_move(text),
  public.agent_undo_customer_move(text)
  to authenticated;

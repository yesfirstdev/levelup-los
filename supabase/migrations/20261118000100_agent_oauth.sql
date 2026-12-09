-- Agent connector, OAuth 2.1 support for remote MCP clients (Claude, ChatGPT,
-- and local CLI/desktop clients that speak MCP OAuth 2.1 + PKCE S256).
--
-- Keeps the exact same security boundary as pairing:
--   * No Supabase user JWT is ever handed to an AI agent.
--   * OAuth token exchange creates a normal `agent_connections` row and issues
--     the same opaque `crmak_...` connection key (plus a rotating `crmrt_...`
--     refresh token), stored only as SHA-256 hashes.
--   * Revoking the connection in Settings immediately invalidates both the
--     access token and the refresh token; switching the team's `agents` feature
--     off or demoting the person cuts off both tool calls and refreshes.
--   * The `agent_connector` role keeps zero table privileges and only gains
--     the four narrow `agent_private.connector_oauth_*` functions.

-- ---------------------------------------------------------------------------
-- Tables
-- ---------------------------------------------------------------------------

create table public.agent_oauth_clients (
  client_id text primary key check (client_id ~ '^crmoc_[A-Za-z0-9_-]{22,64}$'),
  client_name text not null check (char_length(client_name) between 1 and 80),
  redirect_uris text[] not null check (cardinality(redirect_uris) between 1 and 10),
  -- Truncated SHA-256 of the registering address (throttle only; never a raw IP).
  ip_hash text check (ip_hash is null or char_length(ip_hash) between 8 and 64),
  created_at timestamptz not null default now(),
  last_used_at timestamptz
);
comment on table public.agent_oauth_clients is
  'OAuth 2.1 clients registered via Dynamic Client Registration (RFC 7591). Read via get_agent_oauth_client(); written only by agent_private functions.';
create index agent_oauth_clients_created_idx on public.agent_oauth_clients (created_at);
create index agent_oauth_clients_ip_created_idx on public.agent_oauth_clients (ip_hash, created_at)
  where ip_hash is not null;

create table public.agent_oauth_codes (
  id uuid primary key default gen_random_uuid(),
  -- SHA-256 (hex) of the authorization code; the code itself is never stored.
  code_hash text not null unique check (code_hash ~ '^[0-9a-f]{64}$'),
  client_id text not null references public.agent_oauth_clients (client_id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  person_id text not null references public.people (id) on delete cascade,
  workspace_id text not null references public.workspaces (id) on delete cascade,
  access text not null check (access in ('read', 'write')),
  redirect_uri text not null check (char_length(redirect_uri) between 1 and 500),
  code_challenge text not null check (code_challenge ~ '^[A-Za-z0-9_-]{43,128}$'),
  resource text check (resource is null or char_length(resource) <= 500),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  used_at timestamptz
);
comment on table public.agent_oauth_codes is
  'One-time OAuth 2.1 authorization codes (hashed, PKCE S256). Created by create_agent_oauth_code(), redeemed once by the agent Edge Function.';
create index agent_oauth_codes_user_idx on public.agent_oauth_codes (user_id) where used_at is null;
create index agent_oauth_codes_client_idx on public.agent_oauth_codes (client_id);

alter table public.agent_oauth_clients enable row level security;
alter table public.agent_oauth_codes enable row level security;

revoke all on public.agent_oauth_clients, public.agent_oauth_codes
  from public, anon, authenticated, service_role;

-- Extend agent_connections for OAuth access-token expiry and rotating refresh tokens.
-- Pairing-code connections keep expires_at = null and refresh_hash = null.
-- None of these columns are granted to client roles (`select *` remains refused).
alter table public.agent_connections
  add column refresh_hash text unique check (refresh_hash is null or refresh_hash ~ '^[0-9a-f]{64}$'),
  add column expires_at timestamptz,
  add column oauth_client_id text references public.agent_oauth_clients (client_id) on delete set null;

create index agent_connections_oauth_client_idx on public.agent_connections (oauth_client_id)
  where oauth_client_id is not null;

-- ---------------------------------------------------------------------------
-- Redirect URI matching (exact for HTTPS; RFC 8252 §7.3 loopback port tolerance)
-- ---------------------------------------------------------------------------

create function agent_private.redirect_uri_matches(p_registered text, p_requested text) returns boolean
language plpgsql
immutable
set search_path = ''
as $$
declare
  v_re constant text := '^http://(127\.0\.0\.1|localhost|\[::1\])(:([0-9]{1,5}))?(/.*)?$';
  v_reg_m text[];
  v_req_m text[];
  v_port int;
begin
  if p_registered is null or p_requested is null or p_requested = '' or p_requested ~ '#' then
    return false;
  end if;
  if p_registered = p_requested then
    return true;
  end if;
  -- RFC 8252 §7.3: loopback HTTP redirect URIs match regardless of ephemeral port,
  -- while scheme, host, path and query must match exactly.
  v_reg_m := regexp_match(p_registered, v_re);
  v_req_m := regexp_match(p_requested, v_re);
  if v_reg_m is null or v_req_m is null then
    return false;
  end if;
  if v_req_m[3] is not null then
    v_port := v_req_m[3]::int;
    if v_port < 1 or v_port > 65535 then
      return false;
    end if;
  end if;
  return v_reg_m[1] = v_req_m[1] and coalesce(v_reg_m[4], '') = coalesce(v_req_m[4], '');
end
$$;
revoke all on function agent_private.redirect_uri_matches(text, text)
  from public, anon, authenticated, service_role;

-- ---------------------------------------------------------------------------
-- Enforce expires_at on connection lookup and tool guard
-- ---------------------------------------------------------------------------

create or replace function agent_private.connector_lookup(p_key_hash text)
returns table (id uuid, user_id uuid, person_id text, workspace_id text, workspace_name text, label text, access text)
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  if not agent_private.via_connector() then
    raise exception 'only the connector role may call this' using errcode = '42501';
  end if;
  update public.agent_connections c set last_used_at = now()
   where c.key_hash = p_key_hash
     and c.revoked_at is null
     and (c.expires_at is null or c.expires_at > now())
     and (c.last_used_at is null or c.last_used_at < now() - interval '1 minute');
  return query
    select c.id, c.user_id, c.person_id, c.workspace_id, w.name, c.label, c.access
      from public.agent_connections c
      join public.workspaces w on w.id = c.workspace_id
     where c.key_hash = p_key_hash
       and c.revoked_at is null
       and (c.expires_at is null or c.expires_at > now());
end
$$;

create or replace function agent_private.ctx(p_write boolean)
returns table (connection_id uuid, person_id text, workspace_id text, access text)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_id uuid;
  c public.agent_connections;
  a record;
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
  if p_write and c.access <> 'write' then
    raise exception 'this connection is read-only' using errcode = '42501';
  end if;
  connection_id := c.id;
  person_id := c.person_id;
  workspace_id := c.workspace_id;
  access := c.access;
  return next;
end
$$;

-- ---------------------------------------------------------------------------
-- For the signed-in app (/oauth/authorize consent screen)
-- ---------------------------------------------------------------------------

-- Look up a registered OAuth client so the consent screen can verify redirect_uri
-- and display the client's name.
create function public.get_agent_oauth_client(p_client_id text) returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  c public.agent_oauth_clients;
begin
  if auth.uid() is null then
    raise exception 'not signed in' using errcode = '28000';
  end if;
  if p_client_id is null or p_client_id !~ '^crmoc_[A-Za-z0-9_-]{22,64}$' then
    raise exception 'No such client' using errcode = 'PT404';
  end if;
  select * into c from public.agent_oauth_clients x where x.client_id = p_client_id;
  if not found then
    raise exception 'No such client' using errcode = 'PT404';
  end if;
  return jsonb_build_object(
    'client_id', c.client_id,
    'client_name', c.client_name,
    'redirect_uris', to_jsonb(c.redirect_uris));
end
$$;

-- Issue a one-time OAuth 2.1 authorization code (10 minutes, PKCE S256 required)
-- after the signed-in person approves access on /oauth/authorize.
create function public.create_agent_oauth_code(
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
  if p_access is null or p_access not in ('read', 'write') then
    raise exception 'access must be read or write' using errcode = '22023';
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

revoke all on function
  public.get_agent_oauth_client(text),
  public.create_agent_oauth_code(text, text, text, text, text, text)
  from public, anon, service_role;
grant execute on function
  public.get_agent_oauth_client(text),
  public.create_agent_oauth_code(text, text, text, text, text, text)
  to authenticated;

-- ---------------------------------------------------------------------------
-- For the Edge Function (agent_connector only)
-- ---------------------------------------------------------------------------

-- Dynamic Client Registration (RFC 7591), throttled per hashed address (20/hour)
-- and globally (200/hour).
create function agent_private.connector_oauth_register(
  p_client_id text,
  p_client_name text,
  p_redirect_uris text[],
  p_ip_hash text
) returns table (client_id text, client_name text, redirect_uris text[], created_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_mine int;
  v_all int;
  v_row public.agent_oauth_clients;
begin
  if not agent_private.via_connector() then
    raise exception 'only the connector role may call this' using errcode = '42501';
  end if;
  if p_ip_hash is null or char_length(p_ip_hash) not between 8 and 64 then
    raise exception 'bad address hash' using errcode = '22023';
  end if;
  select count(*) filter (where c.ip_hash = p_ip_hash), count(*)
    into v_mine, v_all
    from public.agent_oauth_clients c
   where c.created_at > now() - interval '1 hour';
  if v_mine >= 20 or v_all >= 200 then
    raise exception 'Too many client registrations' using errcode = '54000';
  end if;

  insert into public.agent_oauth_clients (client_id, client_name, redirect_uris, ip_hash)
  values (p_client_id, p_client_name, p_redirect_uris, p_ip_hash)
  returning * into v_row;

  return query select v_row.client_id, v_row.client_name, v_row.redirect_uris, v_row.created_at;
end
$$;

-- Redeem a one-time OAuth authorization code (with verified S256 code_challenge)
-- and create the connection row. Returns no rows on any mismatch, expiry, replay,
-- or access change so the caller answers a uniform invalid_grant.
create function agent_private.connector_oauth_redeem(
  p_code_hash text,
  p_client_id text,
  p_redirect_uri text,
  p_code_challenge text,
  p_resource text,
  p_key_hash text,
  p_refresh_hash text,
  p_expires_at timestamptz
) returns table (connection_id uuid, access text, expires_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v public.agent_oauth_codes;
  v_client public.agent_oauth_clients;
  a record;
  v_conn public.agent_connections;
  v_req_res text := nullif(rtrim(btrim(coalesce(p_resource, '')), '/'), '');
  v_code_res text;
begin
  if not agent_private.via_connector() then
    raise exception 'only the connector role may call this' using errcode = '42501';
  end if;
  select * into v from public.agent_oauth_codes o
   where o.code_hash = p_code_hash
   for update;
  if not found then
    return;
  end if;
  if v.used_at is not null or v.expires_at <= now() then
    return;
  end if;
  if v.client_id is distinct from p_client_id
     or v.redirect_uri is distinct from p_redirect_uri
     or v.code_challenge is distinct from p_code_challenge then
    return;
  end if;
  v_code_res := nullif(rtrim(btrim(coalesce(v.resource, '')), '/'), '');
  if v_code_res is not null and v_req_res is not null and v_code_res <> v_req_res then
    return;
  end if;

  select * into a from agent_private.access_for(v.user_id);
  if not coalesce(a.allowed, false)
     or a.person_id is distinct from v.person_id
     or a.workspace_id is distinct from v.workspace_id then
    return;
  end if;
  if (select count(*) from public.agent_connections c
       where c.user_id = v.user_id and c.revoked_at is null) >= 10 then
    return;
  end if;

  select * into v_client from public.agent_oauth_clients c where c.client_id = v.client_id;
  if not found then
    return;
  end if;

  update public.agent_oauth_codes o set used_at = now() where o.id = v.id;
  update public.agent_oauth_clients c set last_used_at = now() where c.client_id = v.client_id;

  insert into public.agent_connections (
    user_id, person_id, workspace_id, label,
    key_hash, refresh_hash, expires_at, oauth_client_id, access
  ) values (
    v.user_id, v.person_id, v.workspace_id, v_client.client_name,
    p_key_hash, p_refresh_hash, p_expires_at, v.client_id, v.access
  )
  returning * into v_conn;

  return query select v_conn.id, v_conn.access, v_conn.expires_at;
end
$$;

-- Rotate access + refresh token on an active OAuth connection (same connection id,
-- preserving Settings row and audit history).
create function agent_private.connector_oauth_refresh(
  p_refresh_hash text,
  p_client_id text,
  p_new_key_hash text,
  p_new_refresh_hash text,
  p_expires_at timestamptz
) returns table (connection_id uuid, access text, expires_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  c public.agent_connections;
  a record;
begin
  if not agent_private.via_connector() then
    raise exception 'only the connector role may call this' using errcode = '42501';
  end if;
  select * into c from public.agent_connections k
   where k.refresh_hash = p_refresh_hash and k.revoked_at is null
   for update;
  if not found then
    return;
  end if;
  if c.oauth_client_id is null then
    return;
  end if;
  if p_client_id is not null and c.oauth_client_id is distinct from p_client_id then
    return;
  end if;

  select * into a from agent_private.access_for(c.user_id);
  if not coalesce(a.allowed, false)
     or a.person_id is distinct from c.person_id
     or a.workspace_id is distinct from c.workspace_id then
    return;
  end if;

  update public.agent_connections k
     set key_hash = p_new_key_hash,
         refresh_hash = p_new_refresh_hash,
         expires_at = p_expires_at,
         last_used_at = now()
   where k.id = c.id;
  update public.agent_oauth_clients cl set last_used_at = now() where cl.client_id = c.oauth_client_id;

  return query select c.id, c.access, p_expires_at;
end
$$;

-- Revoke an OAuth connection by access token hash or refresh token hash (RFC 7009).
create function agent_private.connector_oauth_revoke(
  p_token_hash text,
  p_client_id text default null
) returns boolean
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  if not agent_private.via_connector() then
    raise exception 'only the connector role may call this' using errcode = '42501';
  end if;
  update public.agent_connections c
     set revoked_at = now()
   where (c.key_hash = p_token_hash or c.refresh_hash = p_token_hash)
     and c.revoked_at is null
     and (p_client_id is null or c.oauth_client_id = p_client_id);
  return found;
end
$$;

revoke all on function
  agent_private.connector_oauth_register(text, text, text[], text),
  agent_private.connector_oauth_redeem(text, text, text, text, text, text, text, timestamptz),
  agent_private.connector_oauth_refresh(text, text, text, text, timestamptz),
  agent_private.connector_oauth_revoke(text, text)
  from public, anon, authenticated, service_role;

grant execute on function
  agent_private.connector_oauth_register(text, text, text[], text),
  agent_private.connector_oauth_redeem(text, text, text, text, text, text, text, timestamptz),
  agent_private.connector_oauth_refresh(text, text, text, text, timestamptz),
  agent_private.connector_oauth_revoke(text, text)
  to agent_connector;

-- ---------------------------------------------------------------------------
-- Housekeeping: also prune used/expired OAuth codes (1 day) and stale unused
-- OAuth clients (30 days, with no connections or pending codes).
-- ---------------------------------------------------------------------------

create or replace function public.purge_agent_housekeeping() returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_pairings int;
  v_attempts int;
  v_audit int;
  v_oauth_codes int;
  v_oauth_clients int;
begin
  delete from public.agent_pairings p
   where coalesce(p.used_at, p.expires_at) < now() - interval '1 day';
  get diagnostics v_pairings = row_count;
  delete from public.agent_pair_attempts t where t.at < now() - interval '1 day';
  get diagnostics v_attempts = row_count;
  delete from public.agent_audit x where x.at < now() - interval '180 days';
  get diagnostics v_audit = row_count;
  delete from public.agent_oauth_codes o
   where coalesce(o.used_at, o.expires_at) < now() - interval '1 day';
  get diagnostics v_oauth_codes = row_count;
  delete from public.agent_oauth_clients c
   where coalesce(c.last_used_at, c.created_at) < now() - interval '30 days'
     and not exists (select 1 from public.agent_connections k where k.oauth_client_id = c.client_id)
     and not exists (select 1 from public.agent_oauth_codes o where o.client_id = c.client_id);
  get diagnostics v_oauth_clients = row_count;
  return jsonb_build_object(
    'pairings', v_pairings,
    'attempts', v_attempts,
    'audit', v_audit,
    'oauth_codes', v_oauth_codes,
    'oauth_clients', v_oauth_clients);
end
$$;

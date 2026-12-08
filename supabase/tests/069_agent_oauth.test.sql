-- Agent connector OAuth 2.1 (migration 20261118000100_agent_oauth):
-- Tables & RLS, redirect_uri matching (exact + RFC 8252 loopback), DCR + throttle,
-- consent RPCs (get_agent_oauth_client, create_agent_oauth_code), PKCE S256 code redemption,
-- token expiry in connector_lookup + ctx, refresh rotation, revocation and housekeeping.
-- Self-contained, rolled back.
begin;
create extension if not exists pgtap with schema extensions;
select plan(43);

create function pg_temp.as_ordinary(p_who text) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object(
    'sub', ('00000000-0000-4000-8000-0000000b900' || case p_who when 'l' then '1' when 'a' then '2' when 'd' then '3' else '4' end)::uuid,
    'role', 'authenticated')::text, true);
  perform set_config('app.agent_connection_id', '', true);
  perform set_config('role', 'authenticated', true);
end $$;
create function pg_temp.as_postgres() returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', '', true);
  perform set_config('app.agent_connection_id', '', true);
end $$;
create function pg_temp.hash(p_text text) returns text language sql immutable as $$
  select encode(sha256(convert_to(p_text, 'utf8')), 'hex') $$;
create function pg_temp.pretend_connector_session() returns void language plpgsql as $$
begin
  execute $f$create or replace function agent_private.via_connector() returns boolean
             language sql stable set search_path = '' as 'select true'$f$;
end $$;

insert into public.workspaces (id, name) values ('oaw', 'OAuth Test Team');
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date, pipeline_stage) values
  ('oal', 'oaw', 'Lena Leader', 'ibo', null, current_date - 900, 'ibo'),
  ('oaa', 'oaw', 'Alex Apprentice', 'apprentice', 'oal', current_date - 100, 'apprentice'),
  ('oad', 'oaw', 'Dana Candidate', 'prospect', 'oal', null, 'prospect');
insert into auth.users (instance_id, id, aud, role, email)
select '00000000-0000-0000-0000-000000000000', ('00000000-0000-4000-8000-0000000b900' || n)::uuid,
       'authenticated', 'authenticated', 'oauth-test-' || n || '@agent.test'
  from generate_series(1, 3) n;
insert into public.members (workspace_id, person_id, user_id, role) values
  ('oaw', 'oal', '00000000-0000-4000-8000-0000000b9001', 'leader'),
  ('oaw', 'oaa', '00000000-0000-4000-8000-0000000b9002', 'member'),
  ('oaw', 'oad', '00000000-0000-4000-8000-0000000b9003', 'member');
insert into public.feature_switches (workspace_id, feature, enabled) values ('oaw', 'agents', true);

-- Schema, RLS and column grants ------------------------------------------------------------
select has_table('public', 'agent_oauth_clients', 'agent_oauth_clients exists');
select has_table('public', 'agent_oauth_codes', 'agent_oauth_codes exists');
select is((select count(*)::int from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where n.nspname = 'public' and c.relname in ('agent_oauth_clients', 'agent_oauth_codes')
              and c.relrowsecurity), 2, 'RLS is on for both OAuth tables');
select ok(not has_table_privilege('authenticated', 'public.agent_oauth_clients', 'select'),
  'agent_oauth_clients is not directly readable');
select ok(not has_table_privilege('authenticated', 'public.agent_oauth_codes', 'select'),
  'agent_oauth_codes is not directly readable');
select ok(not has_column_privilege('authenticated', 'public.agent_connections', 'refresh_hash', 'select'),
  'refresh_hash is not readable through the API');

-- Session check before pretending to be agent_connector ------------------------------------
select throws_ok($$select * from agent_private.connector_oauth_register('crmoc_' || repeat('a', 22), 'Claude', array['https://claude.ai/api/mcp/auth_callback'], repeat('a', 32))$$,
  '42501', 'only the connector role may call this', 'register refuses non-connector session');
select throws_ok($$select * from agent_private.connector_oauth_redeem(repeat('a', 64), 'crmoc_' || repeat('a', 22), 'https://claude.ai/api/mcp/auth_callback', repeat('b', 43), null, repeat('c', 64), repeat('d', 64), now() + interval '1 day')$$,
  '42501', null, 'redeem refuses non-connector session');
select throws_ok($$select * from agent_private.connector_oauth_refresh(repeat('a', 64), null, repeat('b', 64), repeat('c', 64), now() + interval '1 day')$$,
  '42501', null, 'refresh refuses non-connector session');
select throws_ok($$select agent_private.connector_oauth_revoke(repeat('a', 64), null)$$,
  '42501', null, 'revoke refuses non-connector session');

-- Redirect URI matching --------------------------------------------------------------------
select ok(agent_private.redirect_uri_matches('https://claude.ai/api/mcp/auth_callback', 'https://claude.ai/api/mcp/auth_callback'),
  'exact HTTPS redirect matches');
select ok(not agent_private.redirect_uri_matches('https://claude.ai/api/mcp/auth_callback', 'https://claude.ai/api/mcp/auth_callback?x=1'),
  'HTTPS redirect with extra query does not match');
select ok(agent_private.redirect_uri_matches('http://127.0.0.1/callback', 'http://127.0.0.1:49375/callback'),
  'RFC 8252 loopback allows ephemeral port');
select ok(agent_private.redirect_uri_matches('http://localhost:3334/oauth/callback', 'http://localhost:9999/oauth/callback'),
  'RFC 8252 localhost allows different port');
select ok(not agent_private.redirect_uri_matches('http://127.0.0.1/callback', 'http://127.0.0.1:49375/other'),
  'loopback still requires exact path');
select ok(not agent_private.redirect_uri_matches('http://localhost/cb', 'http://localhost.evil.com/cb'),
  'loopback refuses lookalike host');
select ok(not agent_private.redirect_uri_matches('http://127.0.0.1/cb', 'http://127.0.0.1:99999/cb'),
  'loopback refuses out-of-range port');

-- Register client as connector -------------------------------------------------------------
select pg_temp.pretend_connector_session();

select is(
  (select client_name from agent_private.connector_oauth_register(
     'crmoc_' || repeat('a', 22),
     'Claude',
     array['https://claude.ai/api/mcp/auth_callback', 'http://127.0.0.1/callback'],
     repeat('1', 32))),
  'Claude', 'connector_oauth_register creates client');

-- Signed-in app RPCs: get_agent_oauth_client & create_agent_oauth_code ---------------------
select pg_temp.as_ordinary('a');
select is(
  (public.get_agent_oauth_client('crmoc_' || repeat('a', 22)) ->> 'client_name'),
  'Claude', 'signed-in person reads client metadata');
select throws_ok($$select public.get_agent_oauth_client('crmoc_' || repeat('z', 22))$$,
  'PT404', 'No such client', 'unknown client returns 404');

-- Validations on create_agent_oauth_code
select throws_ok($$select public.create_agent_oauth_code('crmoc_' || repeat('a', 22), 'https://claude.ai/api/mcp/auth_callback', repeat('C', 43), 'plain', 'write', null)$$,
  '22023', 'PKCE S256 is required', 'refuses plain PKCE');
select throws_ok($$select public.create_agent_oauth_code('crmoc_' || repeat('a', 22), 'https://evil.example/cb', repeat('C', 43), 'S256', 'write', null)$$,
  '22023', 'redirect_uri is not registered for this client', 'refuses unregistered redirect_uri');

-- Candidate cannot authorize
select pg_temp.as_ordinary('d');
select throws_ok($$select public.create_agent_oauth_code('crmoc_' || repeat('a', 22), 'https://claude.ai/api/mcp/auth_callback', repeat('C', 43), 'S256', 'write', null)$$,
  '42501', null, 'candidate is refused OAuth authorization');

-- Registered apprentice creates a code (and loopback port match works too)
select pg_temp.as_ordinary('a');
create temp table _oauth_state (code text, conn_id uuid);
insert into _oauth_state (code)
select public.create_agent_oauth_code(
  'crmoc_' || repeat('a', 22),
  'https://claude.ai/api/mcp/auth_callback',
  repeat('C', 43),
  'S256',
  'write',
  'https://proj.supabase.co/functions/v1/agent/mcp'
) ->> 'code';
select ok((select code ~ '^crmac_[0-9a-f]{64}$' from _oauth_state), 'issued code has expected shape');
select lives_ok($$select public.create_agent_oauth_code('crmoc_' || repeat('a', 22), 'http://127.0.0.1:49375/callback', repeat('D', 43), 'S256', 'read', null)$$,
  'loopback ephemeral port passes redirect_uri check');

-- Redeem code as connector -----------------------------------------------------------------
select pg_temp.as_postgres();

-- Wrong PKCE challenge returns no rows (does not consume the code)
select is(
  (select count(*)::int from agent_private.connector_oauth_redeem(
     pg_temp.hash((select code from _oauth_state)),
     'crmoc_' || repeat('a', 22),
     'https://claude.ai/api/mcp/auth_callback',
     repeat('X', 43),
     'https://proj.supabase.co/functions/v1/agent/mcp',
     pg_temp.hash('k-bad'), pg_temp.hash('r-bad'), now() + interval '1 day')),
  0, 'wrong PKCE challenge is refused');

-- Wrong resource returns no rows
select is(
  (select count(*)::int from agent_private.connector_oauth_redeem(
     pg_temp.hash((select code from _oauth_state)),
     'crmoc_' || repeat('a', 22),
     'https://claude.ai/api/mcp/auth_callback',
     repeat('C', 43),
     'https://other.supabase.co/functions/v1/agent/mcp',
     pg_temp.hash('k-bad'), pg_temp.hash('r-bad'), now() + interval '1 day')),
  0, 'mismatched resource is refused');

-- Correct redemption succeeds and creates the connection row
update _oauth_state set conn_id = (
  select connection_id from agent_private.connector_oauth_redeem(
    pg_temp.hash((select code from _oauth_state)),
    'crmoc_' || repeat('a', 22),
    'https://claude.ai/api/mcp/auth_callback',
    repeat('C', 43),
    'https://proj.supabase.co/functions/v1/agent/mcp/',
    pg_temp.hash('k-1'), pg_temp.hash('r-1'), now() + interval '1 day'
  )
);
select ok((select conn_id is not null from _oauth_state), 'valid redemption creates connection');
select is(
  (select label from public.agent_connections where id = (select conn_id from _oauth_state)),
  'Claude', 'connection inherits client_name as label');

-- Replaying the same code fails
select is(
  (select count(*)::int from agent_private.connector_oauth_redeem(
     pg_temp.hash((select code from _oauth_state)),
     'crmoc_' || repeat('a', 22),
     'https://claude.ai/api/mcp/auth_callback',
     repeat('C', 43),
     null,
     pg_temp.hash('k-replay'), pg_temp.hash('r-replay'), now() + interval '1 day')),
  0, 'code replay is refused');

-- Lookup succeeds while unexpired, fails when expired --------------------------------------
select is(
  (select id from agent_private.connector_lookup(pg_temp.hash('k-1'))),
  (select conn_id from _oauth_state), 'unexpired OAuth access key looks up');

update public.agent_connections set expires_at = now() - interval '1 minute'
 where id = (select conn_id from _oauth_state);
select is(
  (select count(*)::int from agent_private.connector_lookup(pg_temp.hash('k-1'))),
  0, 'expired OAuth access key is rejected by connector_lookup');

-- ctx() also rejects an expired connection
select set_config('request.jwt.claims', json_build_object(
  'sub', '00000000-0000-4000-8000-0000000b9002'::uuid, 'role', 'authenticated', 'aud', 'authenticated')::text, true);
select set_config('app.agent_connection_id', (select conn_id::text from _oauth_state), true);
select set_config('role', 'authenticated', true);
select throws_ok($$select * from agent_private.ctx(false)$$, '28000', 'agent connection is not active',
  'expired OAuth connection is rejected by ctx()');
select pg_temp.as_postgres();

-- Refresh rotates both hashes on the SAME connection id ------------------------------------
select is(
  (select connection_id from agent_private.connector_oauth_refresh(
     pg_temp.hash('r-1'), 'crmoc_' || repeat('a', 22),
     pg_temp.hash('k-2'), pg_temp.hash('r-2'), now() + interval '1 day')),
  (select conn_id from _oauth_state), 'refresh keeps the same connection id');
select is(
  (select count(*)::int from agent_private.connector_lookup(pg_temp.hash('k-1'))),
  0, 'old access key no longer works after refresh');
select is(
  (select id from agent_private.connector_lookup(pg_temp.hash('k-2'))),
  (select conn_id from _oauth_state), 'new access key works after refresh');
select is(
  (select count(*)::int from agent_private.connector_oauth_refresh(
     pg_temp.hash('r-1'), 'crmoc_' || repeat('a', 22),
     pg_temp.hash('k-3'), pg_temp.hash('r-3'), now() + interval '1 day')),
  0, 'old refresh token cannot be reused');
select is(
  (select count(*)::int from agent_private.connector_oauth_refresh(
     pg_temp.hash('r-2'), 'crmoc_' || repeat('z', 22),
     pg_temp.hash('k-3'), pg_temp.hash('r-3'), now() + interval '1 day')),
  0, 'refresh with wrong client_id is refused');

-- Switching team agents off blocks refresh immediately -------------------------------------
update public.feature_switches set enabled = false where workspace_id = 'oaw' and feature = 'agents';
select is(
  (select count(*)::int from agent_private.connector_oauth_refresh(
     pg_temp.hash('r-2'), 'crmoc_' || repeat('a', 22),
     pg_temp.hash('k-3'), pg_temp.hash('r-3'), now() + interval '1 day')),
  0, 'team agents switch off blocks refresh');
update public.feature_switches set enabled = true where workspace_id = 'oaw' and feature = 'agents';

-- Revocation by refresh token kills both access and refresh --------------------------------
select is(
  agent_private.connector_oauth_revoke(pg_temp.hash('r-2'), 'crmoc_' || repeat('a', 22)),
  true, 'connector_oauth_revoke revokes active connection');
select is(
  (select count(*)::int from agent_private.connector_lookup(pg_temp.hash('k-2'))),
  0, 'revoked connection access key stops working');
select is(
  (select count(*)::int from agent_private.connector_oauth_refresh(
     pg_temp.hash('r-2'), 'crmoc_' || repeat('a', 22),
     pg_temp.hash('k-4'), pg_temp.hash('r-4'), now() + interval '1 day')),
  0, 'revoked connection refresh token stops working');

-- Housekeeping prunes old codes and stale unused clients -----------------------------------
insert into public.agent_oauth_clients (client_id, client_name, redirect_uris, created_at)
values ('crmoc_' || repeat('s', 22), 'Stale', array['https://claude.ai/api/mcp/auth_callback'], now() - interval '31 days');
update public.agent_oauth_codes set used_at = now() - interval '2 days' where used_at is not null;
select is((public.purge_agent_housekeeping() ->> 'oauth_clients')::int, 1,
  'housekeeping prunes stale unused OAuth client while keeping active-connection client');

select * from finish();
rollback;

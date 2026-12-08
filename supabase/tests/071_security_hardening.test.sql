-- Security hardening (migration 20261120000100_security_hardening):
--   - anon may execute only get_invite(text) in public
--   - trigger functions are not executable by anon or authenticated
--   - downline_ids and lookup helpers do not leak across workspaces or upline
--   - chat-media uploads follow message posting & DM block rules
--   - agent_connector has statement_timeout set
--   - connector_redeem enforces the 10-connection cap

begin;
select plan(28);

-- ---------------------------------------------------------------------------
-- 1. Function EXECUTE privilege invariants
-- ---------------------------------------------------------------------------

select is(
  (select array_agg(p.proname order by p.proname)
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public'
      and has_function_privilege('anon', p.oid, 'EXECUTE')
      and not exists (
        select 1 from pg_depend d where d.objid = p.oid and d.deptype = 'e'
      )),
  array['get_invite']::name[],
  'anon may execute only public.get_invite(text) among non-extension public functions'
);

select is(
  (select count(*)::int
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public'
      and p.prorettype = 'trigger'::regtype
      and (has_function_privilege('anon', p.oid, 'EXECUTE')
           or has_function_privilege('authenticated', p.oid, 'EXECUTE'))),
  0,
  'no public trigger function is executable by anon or authenticated'
);

select is(
  (select 'statement_timeout=8s' = any(rolconfig)
     from pg_roles where rolname = 'agent_connector'),
  true,
  'agent_connector role has statement_timeout=8s'
);

-- ---------------------------------------------------------------------------
-- 2. Fixture: two isolated workspaces (secA and secB)
-- ---------------------------------------------------------------------------

insert into auth.users (id, email) values
  ('11111111-1111-1111-1111-111111110001', 'leader-a@sec.test'),
  ('11111111-1111-1111-1111-111111110002', 'member-a@sec.test'),
  ('11111111-1111-1111-1111-111111110003', 'peer-a@sec.test'),
  ('11111111-1111-1111-1111-111111110004', 'leader-b@sec.test');

insert into public.workspaces (id, name, timezone) values
  ('secA', 'Security A', 'America/Chicago'),
  ('secB', 'Security B', 'America/Chicago');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date, pipeline_stage) values
  ('sec_la', 'secA', 'Leader A', 'ibo', null, current_date - 400, 'ibo'),
  ('sec_ma', 'secA', 'Member A', 'apprentice', 'sec_la', current_date - 100, 'apprentice'),
  ('sec_pa', 'secA', 'Peer A', 'apprentice', 'sec_la', current_date - 100, 'apprentice'),
  ('sec_lb', 'secB', 'Leader B', 'ibo', null, current_date - 400, 'ibo'),
  ('sec_mb', 'secB', 'Member B', 'apprentice', 'sec_lb', current_date - 100, 'apprentice');

insert into public.members (workspace_id, person_id, user_id, role) values
  ('secA', 'sec_la', '11111111-1111-1111-1111-111111110001', 'leader'),
  ('secA', 'sec_ma', '11111111-1111-1111-1111-111111110002', 'member'),
  ('secA', 'sec_pa', '11111111-1111-1111-1111-111111110003', 'member'),
  ('secB', 'sec_lb', '11111111-1111-1111-1111-111111110004', 'leader');

insert into public.conversations (id, workspace_id, kind, title, pinned, created_by) values
  ('sec_ann_a', 'secA', 'announcements', 'Announcements A', true, 'sec_la'),
  ('sec_dm_a',  'secA', 'dm', null, false, 'sec_ma'),
  ('sec_grp_b', 'secB', 'group', 'Group B', true, 'sec_lb');

insert into public.conversation_members (conversation_id, person_id, role) values
  ('sec_ann_a', 'sec_la', 'admin'),
  ('sec_ann_a', 'sec_ma', 'member'),
  ('sec_dm_a',  'sec_ma', 'member'),
  ('sec_dm_a',  'sec_pa', 'member'),
  ('sec_grp_b', 'sec_lb', 'admin')
on conflict do nothing;

insert into public.messages (id, conversation_id, author_id, body) values
  ('sec_msg_b', 'sec_grp_b', 'sec_lb', 'Secret in B');

insert into public.events (id, workspace_id, name, date, created_by) values
  ('sec_ev_b', 'secB', 'Event B', current_date + 7, 'sec_lb');

insert into public.shared_costs (id, workspace_id, event_id, owner_id, name, total) values
  ('sec_cost_b', 'secB', 'sec_ev_b', 'sec_lb', 'Cost B', 100);

insert into public.payments (cost_id, person_id, ref, amount) values
  ('sec_cost_b', 'sec_lb', 'ref_sec_b', 100);

-- ---------------------------------------------------------------------------
-- 3. anon cannot call internal SECURITY DEFINER helpers
-- ---------------------------------------------------------------------------

set local role anon;
select set_config('request.jwt.claims', '{}', true);

select throws_ok(
  $$select * from app_private.downline_ids('sec_lb')$$,
  '42501', null,
  'anon cannot execute downline_ids'
);
select throws_ok(
  $$select public.pair_includes_caller('sec_la', 'sec_ma')$$,
  '42501', null,
  'anon cannot execute pair_includes_caller'
);
select throws_ok(
  $$select public.is_blocked_between('sec_la', 'sec_ma')$$,
  '42501', null,
  'anon cannot execute is_blocked_between'
);
select throws_ok(
  $$select public.can_dm('sec_la', 'sec_ma')$$,
  '42501', null,
  'anon cannot execute can_dm'
);
select throws_ok(
  $$select app_private.person_workspace('sec_lb')$$,
  '42501', null,
  'anon cannot execute person_workspace'
);
select throws_ok(
  $$select app_private.cost_owner('sec_cost_b')$$,
  '42501', null,
  'anon cannot execute cost_owner'
);

reset role;

-- ---------------------------------------------------------------------------
-- 4. Authenticated user in secA cannot probe secB or enumerate upline downline
-- ---------------------------------------------------------------------------

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"11111111-1111-1111-1111-111111110002","role":"authenticated"}', true);

select is(
  (select count(*)::int from app_private.downline_ids('sec_lb')),
  0,
  'member in secA cannot enumerate downline_ids of secB'
);
select is(
  (select count(*)::int from app_private.downline_ids('sec_la')),
  0,
  'member in secA cannot enumerate upline leader downline_ids'
);
select is(
  (select array_agg(d.id) from app_private.downline_ids('sec_ma') as d(id)),
  array['sec_ma'],
  'member in secA can still query their own downline_ids'
);
select is(app_private.person_workspace('sec_lb'), null, 'person_workspace hides other workspace');
select is(app_private.chat_eligible('sec_lb'), false, 'chat_eligible hides other workspace');
select is(app_private.conversation_kind('sec_grp_b'), null, 'conversation_kind hides other workspace');
select is(app_private.conversation_workspace('sec_grp_b'), null, 'conversation_workspace hides other workspace');
select is(app_private.is_team_chat('sec_grp_b'), false, 'is_team_chat hides other workspace');
select is(app_private.message_conversation_id('sec_msg_b'), null, 'message_conversation_id hides other workspace');
select is(app_private.message_author_id('sec_msg_b'), null, 'message_author_id hides other workspace');
select is(app_private.cost_owner('sec_cost_b'), null, 'cost_owner hides other workspace');
select is(app_private.cost_workspace('sec_cost_b'), null, 'cost_workspace hides other workspace');
select is(app_private.has_paid('sec_cost_b', 'sec_lb'), false, 'has_paid hides other workspace');
select is(app_private.event_workspace('sec_ev_b'), null, 'event_workspace hides other workspace');

-- ---------------------------------------------------------------------------
-- 5. chat-media storage upload policy enforces announcements & DM block rules
-- ---------------------------------------------------------------------------

select throws_ok(
  $$insert into storage.objects (bucket_id, name, owner_id)
    values ('chat-media', 'sec_ann_a/m1/file.png', auth.uid()::text)$$,
  '42501', null,
  'plain member cannot upload to announcements chat-media folder'
);

select lives_ok(
  $$insert into storage.objects (bucket_id, name, owner_id)
    values ('chat-media', 'sec_dm_a/m1/file.png', auth.uid()::text)$$,
  'member can upload to an unblocked DM chat-media folder'
);

-- Block the DM partner; uploads to that DM folder must now be rejected.
insert into public.blocks (blocker_id, blocked_id) values ('sec_ma', 'sec_pa');

select throws_ok(
  $$insert into storage.objects (bucket_id, name, owner_id)
    values ('chat-media', 'sec_dm_a/m2/file.png', auth.uid()::text)$$,
  '42501', null,
  'member cannot upload to a blocked DM chat-media folder'
);

-- Leader can upload to announcements.
select set_config('request.jwt.claims', '{"sub":"11111111-1111-1111-1111-111111110001","role":"authenticated"}', true);
select lives_ok(
  $$insert into storage.objects (bucket_id, name, owner_id)
    values ('chat-media', 'sec_ann_a/m3/file.png', auth.uid()::text)$$,
  'leader can upload to announcements chat-media folder'
);

reset role;
select set_config('request.jwt.claims', '', true);

-- ---------------------------------------------------------------------------
-- 6. connector_redeem enforces the 10-active-connection cap
-- ---------------------------------------------------------------------------

insert into public.agent_connections (user_id, person_id, workspace_id, label, key_hash, access)
select '11111111-1111-1111-1111-111111110001', 'sec_la', 'secA', 'c' || n,
       encode(extensions.digest('seckey' || n, 'sha256'), 'hex'), 'read'
  from generate_series(1, 10) n;

insert into public.agent_pairings (user_id, person_id, workspace_id, code_hash, access, expires_at)
values ('11111111-1111-1111-1111-111111110001', 'sec_la', 'secA',
        encode(extensions.digest('secpair11', 'sha256'), 'hex'), 'read', now() + interval '5 minutes');

create or replace function agent_private.via_connector() returns boolean
language sql stable set search_path = '' as $$ select true $$;

select is(
  (select count(*)::int from agent_private.connector_redeem(
    encode(extensions.digest('secpair11', 'sha256'), 'hex'),
    encode(extensions.digest('seckey11', 'sha256'), 'hex'),
    'eleventh'
  )),
  0,
  'connector_redeem refuses to create an 11th active connection'
);

select * from finish();
rollback;

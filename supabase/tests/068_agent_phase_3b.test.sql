-- Agent connector, part 3b (migration 20261117000200_agent_phase_3b.sql):
--  * list_pipeline_columns: columns short of Registered (with effective stage names and custom steps)
--  * move_pipeline_card: moves a visible prospect short of Registered (never Registered or steps after it,
--    never registered people or customers, never off-board cards)
--  * add_customer / update_customer: owner-private customers, vCard fields only, disallowed fields refused by name
--  * log_check_in / list_check_ins: manual check-ins in public.contacts, team timezone, RLS visibility, windowing
--  * IBO# and LTD# never appear in any response or audit row.
begin;
create extension if not exists pgtap with schema extensions;
select plan(100);

create function pg_temp.login(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-0000000f100' || p_n)::uuid $$;
create function pg_temp.conn(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-0000000f200' || p_n)::uuid $$;
create function pg_temp.hash(p_text text) returns text language sql immutable as $$
  select encode(sha256(convert_to(p_text, 'utf8')), 'hex') $$;

create function pg_temp.as_connector(p_login int, p_conn int) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object('sub', pg_temp.login(p_login),
    'role', 'authenticated', 'aud', 'authenticated')::text, true);
  perform set_config('app.agent_connection_id', pg_temp.conn(p_conn)::text, true);
  perform set_config('role', 'authenticated', true);
end $$;

create function pg_temp.as_postgres() returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', '', true);
  perform set_config('app.agent_connection_id', '', true);
end $$;

create function pg_temp.q(p_sql text) returns text language plpgsql as $$
declare
  v_prev text := current_setting('role');
  v text;
begin
  perform set_config('role', 'postgres', true);
  execute p_sql into v;
  perform set_config('role', v_prev, true);
  return v;
end $$;

create function pg_temp.pretend_connector_session() returns void language plpgsql as $$
begin
  execute $f$create or replace function agent_private.via_connector() returns boolean
             language sql stable set search_path = '' as 'select true'$f$;
end $$;

create temp table seen (tool text, doc jsonb);
grant insert on seen to public;
create function pg_temp.keep(p_tool text, p_doc jsonb) returns jsonb language plpgsql as $$
begin
  insert into pg_temp.seen values (p_tool, p_doc);
  return p_doc;
end $$;

-- Team 'p3b' in a non-UTC timezone so workspace_today() differs from UTC.
insert into public.workspaces (id, name, timezone) values
  ('p3b', 'Phase 3b Team',
   case when extract(hour from now() at time zone 'UTC') >= 10 then 'Pacific/Kiritimati' else 'Pacific/Pago_Pago' end);

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date, phone, email, location, notes, ibo_number, ltd_number) values
  ('p3l',  'p3b', 'Lena Leader',     'ibo',        null,  null,  app_private.workspace_today('p3b') - 900, '555-0001', 'lena@p3b.test', 'Austin, TX', null, 'IBO-3B-SECRET-L', 'LTD-3B-SECRET-L'),
  ('p3a',  'p3b', 'Alex Apprentice', 'apprentice', 'p3l', null,  app_private.workspace_today('p3b') - 100, '555-0002', 'alex@p3b.test', 'Dallas, TX', null, 'IBO-3B-SECRET-A', 'LTD-3B-SECRET-A'),
  ('p3b1', 'p3b', 'Bea Ibo',         'ibo',        'p3a', null,  app_private.workspace_today('p3b') - 700, '555-0003', null,            null,         null, 'IBO-3B-SECRET-B', null),
  ('p3x',  'p3b', 'Xavier Outsider', 'ibo',        null,  null,  app_private.workspace_today('p3b') - 800, '555-0004', null,            null,         null, 'IBO-3B-SECRET-X', null),
  ('p3p1', 'p3b', 'Pat Prospect',    'prospect',   'p3a', null,  null, '555-0101', null, null, null, null, null),
  ('p3p2', 'p3b', 'Pia Dropped',     'prospect',   'p3a', null,  null, null, null, null, null, null, null),
  ('p3p3', 'p3b', 'Pax Outside',     'prospect',   'p3x', null,  null, null, null, null, null, null, null),
  ('p3c1', 'p3b', 'Cora Customer',   'customer',   null,  'p3a', null, '555-0201', 'cora@p3b.test', 'Waco, TX', 'likes tea', null, null),
  ('p3c2', 'p3b', 'Chad LeaderCust', 'customer',   null,  'p3l', null, '555-0202', null, null, null, null, null);

insert into public.pipeline_steps (id, workspace_id, owner_id, band, label, position) values
  ('p3s-pre',  'p3b', 'p3l', 'contact',    'Book coffee',   0),
  ('p3s-post', 'p3b', 'p3l', 'registered', 'Getting started', 0),
  ('p3s-x',    'p3b', 'p3x', 'contact',    'Xavier step',   0);

insert into public.stage_names (workspace_id, person_id, pipeline, stage_key, name) values
  ('p3b', 'p3l', 'recruiting', 'first_meeting', 'Coffee chat');

insert into public.pipeline_cards (person_id, workspace_id, column_id, dropped_at) values
  ('p3p2', 'p3b', 'contact', now());

insert into auth.users (instance_id, id, aud, role, email)
select '00000000-0000-0000-0000-000000000000', pg_temp.login(n), 'authenticated', 'authenticated', 'p3b-' || n || '@test'
  from generate_series(1, 4) n;
insert into public.members (workspace_id, person_id, user_id, role) values
  ('p3b', 'p3l',  pg_temp.login(1), 'leader'),
  ('p3b', 'p3a',  pg_temp.login(2), 'member'),
  ('p3b', 'p3b1', pg_temp.login(3), 'member'),
  ('p3b', 'p3x',  pg_temp.login(4), 'member');

insert into public.agent_connections (id, user_id, person_id, workspace_id, label, key_hash, access, revoked_at, downline_write_until) values
  (pg_temp.conn(1), pg_temp.login(1), 'p3l',  'p3b', 'Lena write',   pg_temp.hash('3b-1'), 'write', null, now() + interval '4 hours'),
  (pg_temp.conn(2), pg_temp.login(2), 'p3a',  'p3b', 'Alex write',   pg_temp.hash('3b-2'), 'write', null, null),
  (pg_temp.conn(3), pg_temp.login(2), 'p3a',  'p3b', 'Alex read',    pg_temp.hash('3b-3'), 'read',  null, null),
  (pg_temp.conn(4), pg_temp.login(4), 'p3x',  'p3b', 'Xavier write', pg_temp.hash('3b-4'), 'write', null, null);

select pg_temp.pretend_connector_session();

-- ---------------------------------------------------------------------------
-- list_pipeline_columns
-- ---------------------------------------------------------------------------
select pg_temp.as_connector(2, 3); -- Alex read-only
select is(pg_temp.keep('list_pipeline_columns', public.agent_list_pipeline_columns()) ->> 'board', 'recruiting',
  'list_pipeline_columns works on a read-only connection');
select is((select array_agg(x ->> 'id' order by n)
             from jsonb_array_elements(public.agent_list_pipeline_columns() -> 'columns') with ordinality t (x, n)),
  array['not_contacted', 'contact', 'p3s-pre', 'first_meeting', 'first_plan', 'not_now', 'referral_source', 'not_interested', 'do_not_contact'],
  'returns board columns in order with inherited steps, excluding registered and post-registered steps');
select is((select x ->> 'name' from jsonb_array_elements(public.agent_list_pipeline_columns() -> 'columns') x where x ->> 'id' = 'first_meeting'),
  'Coffee chat', 'applies effective stage names from upline');
select is((select count(*)::int from jsonb_array_elements(public.agent_list_pipeline_columns() -> 'columns') x where x ->> 'band' = 'registered'),
  0, 'never lists columns in the registered band');
select is((public.agent_list_pipeline_columns('p3p1') -> 'owner' ->> 'id'), 'p3a',
  'passing a prospect uses their sponsor''s board');
select is((public.agent_list_pipeline_columns('p3b1') -> 'owner' ->> 'id'), 'p3b1',
  'passing a visible team member uses their board');
select is((public.agent_list_pipeline_columns('p3c1') -> 'owner' ->> 'id'), 'p3a',
  'passing a customer contact uses their owner''s board');
select is(public.agent_list_pipeline_columns('p3x') ->> 'error', 'No such person among the people you can see.',
  'refuses an invisible person');
select is(public.agent_list_pipeline_columns('no-such') ->> 'error', 'No such person among the people you can see.',
  'same refusal for non-existent id');

-- ---------------------------------------------------------------------------
-- move_pipeline_card
-- ---------------------------------------------------------------------------
-- Read-only connection refused
select throws_ok($$select public.agent_move_pipeline_card('p3p1', 'first_meeting')$$, '42501', null,
  'read-only connection cannot move a pipeline card');

select pg_temp.as_connector(2, 2); -- Alex write
-- Move to custom pre-registered step
select is(pg_temp.keep('move_pipeline_card', public.agent_move_pipeline_card('p3p1', 'p3s-pre')) -> 'column' ->> 'id', 'p3s-pre',
  'moves prospect to an inherited step short of Registered');
select is(pg_temp.q($$select column_id from public.pipeline_cards where person_id = 'p3p1'$$), 'p3s-pre',
  'pipeline_cards updated');
select is(pg_temp.q($$select count(*)::text from public.pipeline_moves where person_id = 'p3p1' and to_column = 'p3s-pre'$$), '1',
  'pipeline_moves recorded');

-- Moving to same column is idempotent with a note and no extra move
select is(public.agent_move_pipeline_card('p3p1', 'p3s-pre') ->> 'note', 'That card is already in that column.',
  'moving to the current column returns a note');
select is(pg_temp.q($$select count(*)::text from public.pipeline_moves where person_id = 'p3p1'$$), '1',
  'and records no duplicate move');

-- Move to milestone first_meeting (with renamed label) and first_plan and outcome referral_source
select is(public.agent_move_pipeline_card('p3p1', 'first_meeting') -> 'column' ->> 'name', 'Coffee chat',
  'moves to first_meeting with effective stage name');
select is(public.agent_move_pipeline_card('p3p1', 'first_plan') ->> 'from_column', 'first_meeting',
  'moves to first_plan and reports from_column');
select is(public.agent_move_pipeline_card('p3p1', 'referral_source') -> 'column' ->> 'id', 'referral_source',
  'moves to outcome referral_source');
select is(public.agent_move_pipeline_card('p3p1', 'not_interested') -> 'column' ->> 'id', 'not_interested',
  'moves to outcome not_interested');
select is(public.agent_move_pipeline_card('p3p1', 'do_not_contact') -> 'column' ->> 'id', 'do_not_contact',
  'moves to outcome do_not_contact');
select is(public.agent_move_pipeline_card('p3p1', 'not_contacted') -> 'column' ->> 'id', 'not_contacted',
  'moves back to not_contacted');

-- NEVER Registered or post-registered steps!
select ok(public.agent_move_pipeline_card('p3p1', 'registered') ->> 'error' like '%Registered%',
  'refuses moving a prospect to registered');
select ok(public.agent_move_pipeline_card('p3p1', 'p3s-post') ->> 'error' like '%Registered%',
  'refuses moving a prospect to a post-registered step');
select is(pg_temp.q($$select biz_class || ':' || coalesce(business_start_date::text, 'null') from public.people where id = 'p3p1'$$),
  'prospect:null', 'prospect stays prospect with no business_start_date');

-- Refuses registered people, off-board cards, other-line columns, invisible contacts
select ok(public.agent_move_pipeline_card('p3b1', 'p3s-post') ->> 'error' like '%Only contacts%',
  'refuses moving a registered person');
select is(public.agent_move_pipeline_card('p3c1', 'contact') -> 'column' ->> 'id', 'contact',
  'a customer contact can also move on the recruiting board');
-- Clean up temporary recruiting card so p3c1 stays a pure customer for privacy tests below.
select pg_temp.as_postgres();
delete from public.pipeline_cards where person_id = 'p3c1';
delete from public.pipeline_moves where person_id = 'p3c1';
select pg_temp.as_connector(2, 2);
select ok(public.agent_move_pipeline_card('p3p2', 'first_meeting') ->> 'error' like '%off the board%',
  'refuses moving an off-board card');
select ok(public.agent_move_pipeline_card('p3p1', 'p3s-x') ->> 'error' like '%not on this board%',
  'refuses a column from another sponsor line');
select ok(public.agent_move_pipeline_card('p3p3', 'first_meeting') ->> 'error' like '%No such contact%',
  'refuses an invisible contact');
select ok(public.agent_move_pipeline_card('no-such', 'first_meeting') ->> 'error' like '%No such contact%',
  'same refusal for non-existent id');
select is(pg_temp.q($$select new_values ->> 'name' from public.agent_audit where tool = 'move_pipeline_card' and result = 'moved to first_plan' limit 1$$),
  'Pat Prospect', 'audit row carries the prospect name');

-- Leader (upline) can move downline's prospect short of Registered, but still cannot register them
select pg_temp.as_connector(1, 1);
select is(public.agent_move_pipeline_card('p3p1', 'contact') -> 'column' ->> 'id', 'contact',
  'upline can move downline prospect short of Registered');
select ok(public.agent_move_pipeline_card('p3p1', 'registered') ->> 'error' like '%Registered%',
  'upline agent still cannot register a prospect');

-- ---------------------------------------------------------------------------
-- add_customer and update_customer
-- ---------------------------------------------------------------------------
-- Read-only connection refused
select pg_temp.as_connector(2, 3);
select throws_ok($$select public.agent_add_customer('Read Fail')$$, '42501', null, 'read-only cannot add_customer');
select throws_ok($$select public.agent_update_customer('p3c1', '{"phone":"1"}'::jsonb)$$, '42501', null, 'read-only cannot update_customer');

select pg_temp.as_connector(2, 2); -- Alex write
-- Validation refusals on add_customer
select ok(public.agent_add_customer('   ') ->> 'error' like '%full_name%', 'refuses blank full_name');
select ok(public.agent_add_customer(repeat('a', 121)) ->> 'error' like '%full_name%', 'refuses full_name > 120');
select ok(public.agent_add_customer('Valid', repeat('1', 41)) ->> 'error' like '%phone%', 'refuses phone > 40');
select ok(public.agent_add_customer('Valid', null, repeat('e', 201)) ->> 'error' like '%email%', 'refuses email > 200');
select ok(public.agent_add_customer('Valid', null, null, repeat('l', 201)) ->> 'error' like '%location%', 'refuses location > 200');
select ok(public.agent_add_customer('Valid', null, null, null, repeat('n', 4001)) ->> 'error' like '%notes%', 'refuses notes > 4000');

-- Add customer succeeds
select is(pg_temp.keep('add_customer', public.agent_add_customer('  Dana Buyer ', ' 555-9999 ', 'dana@p3b.test', 'Plano, TX', 'Referred by Pat')) ->> 'full_name',
  'Dana Buyer', 'add_customer trims and stores full_name');
select is(pg_temp.q($$select biz_class || ':' || coalesce(owner_id, '') || ':' || coalesce(sponsor_id, 'null') from public.people where name = 'Dana Buyer'$$),
  'customer:p3a:p3a', 'stored as customer owned and sponsored by caller');
select is(pg_temp.q($$select new_values ->> 'name' from public.agent_audit where tool = 'add_customer' and result like 'created %' limit 1$$),
  'Dana Buyer', 'audit row carries customer name');

-- Update customer succeeds and clears with null
select is(pg_temp.keep('update_customer', public.agent_update_customer('p3c1', '{"full_name": "Cora Updated", "phone": null, "notes": "prefers green tea"}'::jsonb)) ->> 'full_name',
  'Cora Updated', 'update_customer updates full_name');
select is(pg_temp.q($$select coalesce(phone, 'NULL') || '|' || coalesce(email, 'NULL') || '|' || coalesce(notes, 'NULL') from public.people where id = 'p3c1'$$),
  'NULL|cora@p3b.test|prefers green tea', 'null clears phone, untouched fields stay, notes updated');
select is(pg_temp.q($$select (old_values ->> 'name') || '->' || (new_values ->> 'name') from public.agent_audit where tool = 'update_customer' and result = 'updated p3c1' limit 1$$),
  'Cora Customer->Cora Updated', 'audit row records old and new names');

-- Refuses empty patch, disallowed fields, bad values
select ok(public.agent_update_customer('p3c1', '{}'::jsonb) ->> 'error' like '%Nothing to change%', 'refuses empty patch');
select ok(public.agent_update_customer('p3c1', '{"biz_class": "ibo"}'::jsonb) ->> 'error' like '%"biz_class"%', 'refuses biz_class by name');
select ok(public.agent_update_customer('p3c1', '{"owner_id": "p3l"}'::jsonb) ->> 'error' like '%"owner_id"%', 'refuses owner_id by name');
select ok(public.agent_update_customer('p3c1', '{"monthly_volume": 500}'::jsonb) ->> 'error' like '%"monthly_volume"%', 'refuses monthly_volume by name');
select ok(public.agent_update_customer('p3c1', '{"ditto_since": "2026-11-01"}'::jsonb) ->> 'error' like '%"ditto_since"%', 'refuses ditto_since by name');
select ok(public.agent_update_customer('p3c1', '{"ibo_number": "123"}'::jsonb) ->> 'error' like '%"ibo_number"%', 'refuses ibo_number by name');
select ok(public.agent_update_customer('p3c1', '{"full_name": null}'::jsonb) ->> 'error' like '%"full_name"%', 'refuses null full_name');
select ok(public.agent_update_customer('p3c1', '{"full_name": "  "}'::jsonb) ->> 'error' like '%"full_name"%', 'refuses blank full_name');
select ok(public.agent_update_customer('p3c1', '{"phone": 123}'::jsonb) ->> 'error' like '%"phone"%', 'refuses non-string phone');

-- Cannot update a prospect, team member, leader's customer, or non-existent id
select is(public.agent_update_customer('p3p1', '{"notes": "nope"}'::jsonb) ->> 'error', 'No such customer among your customers. Nothing was changed.',
  'refuses updating a prospect via update_customer');
select is(public.agent_update_customer('p3b1', '{"notes": "nope"}'::jsonb) ->> 'error', 'No such customer among your customers. Nothing was changed.',
  'refuses updating a team member via update_customer');
select is(public.agent_update_customer('p3c2', '{"notes": "nope"}'::jsonb) ->> 'error', 'No such customer among your customers. Nothing was changed.',
  'refuses updating another person''s customer');
select is(public.agent_update_customer('no-such', '{"notes": "nope"}'::jsonb) ->> 'error', 'No such customer among your customers. Nothing was changed.',
  'same refusal for non-existent id');

-- When Alex marks contacts private, even the team leader cannot see or update Alex's customer
select pg_temp.as_postgres();
insert into public.upline_privacy (workspace_id, person_id, contacts_access) values ('p3b', 'p3a', 'private');
select pg_temp.as_connector(1, 1);
select is(public.agent_update_customer('p3c1', '{"notes": "leader nope"}'::jsonb) ->> 'error', 'No such customer among your customers. Nothing was changed.',
  'leader cannot update downline''s private customer');

-- ---------------------------------------------------------------------------
-- log_check_in and list_check_ins
-- ---------------------------------------------------------------------------
-- Read-only connection refused for log_check_in, allowed for list_check_ins
select pg_temp.as_connector(2, 3);
select throws_ok($$select public.agent_log_check_in('p3p1', 'hi')$$, '42501', null, 'read-only cannot log_check_in');
select is(pg_temp.keep('list_check_ins', public.agent_list_check_ins()) ->> 'total', '0', 'read-only can call list_check_ins');
select ok(public.agent_list_check_ins() ->> 'note' like '%log_check_in%', 'empty list_check_ins explains what to use');

select pg_temp.as_connector(2, 2); -- Alex write
-- Log check-in with prospect (default date = workspace_today), team member (past date), and own customer
select is(pg_temp.keep('log_check_in', public.agent_log_check_in('p3p1', 'Quick text before coffee')) ->> 'date',
  app_private.workspace_today('p3b')::text, 'log_check_in defaults date to workspace_today');
select is((public.agent_log_check_in('p3b1', 'Weekly sync', app_private.workspace_today('p3b') - 5) -> 'person' ->> 'full_name'),
  'Bea Ibo', 'logs check-in with downline team member on a past date');
select is((public.agent_log_check_in('p3c1', 'Order follow-up', app_private.workspace_today('p3b') - 45) ->> 'source'),
  'manual', 'logs manual check-in with own customer 45 days ago');
select is(pg_temp.q($$select count(*)::text from public.contacts where workspace_id = 'p3b' and by_id = 'p3a' and source = 'manual'$$),
  '3', 'all three stored in public.contacts with by_id = caller and source = manual');
select is(pg_temp.q($$select new_values ->> 'name' from public.agent_audit where tool = 'log_check_in' and result like 'logged check-in %' order by id asc limit 1$$),
  'Pat Prospect', 'audit row carries person name');

-- Refusals on log_check_in
select is(public.agent_log_check_in('p3a', 'self') ->> 'error', 'You cannot log a check-in with yourself. Nothing was logged.',
  'refuses logging a check-in with yourself');
select ok(public.agent_log_check_in('p3p1', 'future', app_private.workspace_today('p3b') + 1) ->> 'error' like '%future%',
  'refuses future date against team''s today');
select ok(public.agent_log_check_in('p3p1', 'ancient', date '1999-12-31') ->> 'error' like '%2000-01-01%',
  'refuses date before 2000-01-01');
select ok(public.agent_log_check_in('p3p1', repeat('x', 2001)) ->> 'error' like '%2000 characters%',
  'refuses note over 2000 characters');
select is(public.agent_log_check_in('p3x', 'nope') ->> 'error', 'No such person among the people you can see. Nothing was logged.',
  'refuses invisible person');
select is(public.agent_log_check_in('p3c2', 'nope') ->> 'error', 'No such person among the people you can see. Nothing was logged.',
  'refuses leader''s customer');
select is(public.agent_log_check_in('no-such', 'nope') ->> 'error', 'No such person among the people you can see. Nothing was logged.',
  'same refusal for non-existent id');

-- list_check_ins: default 30-day window excludes the 45-day-old check-in
select is((pg_temp.keep('list_check_ins', public.agent_list_check_ins()) ->> 'total')::int, 2,
  'default 30-day window returns the 2 recent check-ins (not the 45-day-old one)');
select is(public.agent_list_check_ins() ->> 'from', (app_private.workspace_today('p3b') - 29)::text, 'from defaults to today - 29');
select is(public.agent_list_check_ins() ->> 'until', app_private.workspace_today('p3b')::text, 'until defaults to workspace_today');
select is((public.agent_list_check_ins() -> 'check_ins' -> 0 -> 'person' ->> 'id'), 'p3p1', 'ordered newest first');
select is((public.agent_list_check_ins() -> 'check_ins' -> 0 -> 'by' ->> 'full_name'), 'Alex Apprentice', 'includes by person');
select is((public.agent_list_check_ins() -> 'check_ins' -> 1 -> 'person' ->> 'id'), 'p3b1', 'second row is 5 days ago');

-- list_check_ins with person_id and no dates: returns all history (including 45 days ago)
select is((pg_temp.keep('list_check_ins', public.agent_list_check_ins('p3c1')) ->> 'total')::int, 1,
  'with person_id and no dates, returns older check-ins too');
select is(public.agent_list_check_ins('p3c1') ? 'from', false, 'no from when unwindowed');
select is((public.agent_list_check_ins('p3c1') -> 'check_ins' -> 0 ->> 'note'), 'Order follow-up', 'returns the note');

-- Date range validation and pagination
select is((public.agent_list_check_ins(null, app_private.workspace_today('p3b') - 60, app_private.workspace_today('p3b')) ->> 'total')::int, 3,
  '60-day window includes all 3 check-ins');
select is((public.agent_list_check_ins(null, app_private.workspace_today('p3b') - 60, app_private.workspace_today('p3b'), 1, 1) -> 'check_ins' -> 0 -> 'person' ->> 'id'),
  'p3b1', 'limit 1 offset 1 pages through newest-first order');
select ok(public.agent_list_check_ins(null, app_private.workspace_today('p3b') - 60, app_private.workspace_today('p3b'), 5, 10) ->> 'note' like '%offset is past%',
  'offset past end returns a note');
select is(public.agent_list_check_ins(null, date '2026-11-10', date '2026-11-01') ->> 'error', 'until must not be before from.',
  'refuses until before from');
select is(public.agent_list_check_ins(null, date '2025-01-01', date '2026-06-01') ->> 'error', 'the window can be at most 367 days.',
  'refuses window over 367 days');
select is(public.agent_list_check_ins('p3x') ->> 'error', 'No such person among the people you can see.',
  'refuses invisible person_id');

-- Leader sees downline's check-ins (Pat and Bea), never Alex's private customer Cora
select pg_temp.as_connector(1, 1);
select is((public.agent_list_check_ins(null, app_private.workspace_today('p3b') - 60, app_private.workspace_today('p3b')) ->> 'total')::int, 2,
  'leader sees downline check-ins (prospect + team) but never Alex''s private customer check-in');
select is(public.agent_list_check_ins('p3c1') ->> 'error', 'No such person among the people you can see.',
  'leader cannot list check-ins of Alex''s customer');
-- Leader logs a check-in with Bea; Alex sees it with Lena's name resolved via chat_directory/card_names
select is(pg_temp.keep('log_check_in', public.agent_log_check_in('p3b1', 'Leader check-in')) -> 'by' ->> 'full_name', 'Lena Leader',
  'leader can log check-in with downline member');
select pg_temp.as_connector(2, 2);
select is((select x -> 'by' ->> 'full_name' from jsonb_array_elements(public.agent_list_check_ins('p3b1') -> 'check_ins') x
            where x ->> 'note' = 'Leader check-in'),
  'Lena Leader', 'downline sees upline check-in author name via chat_directory fallback');

-- Xavier sees none of Lena/Alex's check-ins
select pg_temp.as_connector(4, 4);
select is((public.agent_list_check_ins(null, app_private.workspace_today('p3b') - 60, app_private.workspace_today('p3b')) ->> 'total')::int, 0,
  'outsider sees zero check-ins from another line');

-- ---------------------------------------------------------------------------
-- No IBO# or LTD# secrets anywhere
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
select ok((select count(*) from pg_temp.seen) >= 7, 'collected tool responses for secret scan');
select is((select count(*)::int from pg_temp.seen where doc::text like '%SECRET%'), 0,
  'no IBO# or LTD# value appears in any Phase 3b answer');
select is((select count(*)::int from pg_temp.seen where doc::text ~* 'ibo_number|ltd_number'), 0,
  'nor any ibo_number / ltd_number field name');
select is((select count(*)::int from public.agent_audit a
            where a.connection_id in (pg_temp.conn(1), pg_temp.conn(2), pg_temp.conn(3), pg_temp.conn(4))
              and (a.arguments::text like '%SECRET%' or a.old_values::text like '%SECRET%'
                   or a.new_values::text like '%SECRET%' or a.result like '%SECRET%')),
  0, 'nor in any audit row');

select * from finish();
rollback;

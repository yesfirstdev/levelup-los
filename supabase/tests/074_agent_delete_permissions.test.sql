-- Milestone 5: Connected agent delete permissions (A1-A5, F17, F18)
--   * A1: 3-tier access ('read', 'write', 'delete'), OAuth scope crm:delete, live set_agent_connection_access
--   * A4: time-boxed 4h-max downline_write_until (OFF by default), cap trigger + RPC, strict now() enforcement,
--         and strict subordination to upline_privacy & RLS
--   * A5: reversible contact archive (archive_contact / delete_contact, restore_contact, list_archived_contacts),
--         preserving sales/PV and strictly refusing self, team members, and contacts with logins
--   * A2/A3/F17: delete_card_task, delete_card_note (author-only), delete_check_in (manual-only), delete_learning (own-only),
--         sales CRUD, events CRUD, dual-board moves + revisit + 1h undo (never demoting registered people), zero IBO#/LTD# leaks.
begin;
create extension if not exists pgtap with schema extensions;
select plan(89);

-- Helpers ---------------------------------------------------------------------------------------------------------
create function pg_temp.login(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-0000000740' || lpad(p_n::text, 2, '0'))::uuid $$;
create function pg_temp.conn(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-000000074c' || lpad(p_n::text, 2, '0'))::uuid $$;
create function pg_temp.hash(p_text text) returns text language sql immutable as $$
  select encode(sha256(convert_to(p_text, 'utf8')), 'hex') $$;

create function pg_temp.as_postgres() returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', '', true);
  perform set_config('app.agent_connection_id', '', true);
end $$;

create function pg_temp.as_ordinary(p_login int) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object(
    'sub', pg_temp.login(p_login), 'role', 'authenticated', 'aud', 'authenticated')::text, true);
  perform set_config('app.agent_connection_id', '', true);
  perform set_config('role', 'authenticated', true);
end $$;

create function pg_temp.as_connector(p_login int, p_conn int) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object(
    'sub', pg_temp.login(p_login), 'role', 'authenticated', 'aud', 'authenticated')::text, true);
  perform set_config('app.agent_connection_id', pg_temp.conn(p_conn)::text, true);
  perform set_config('role', 'authenticated', true);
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

-- Fixtures (workspace w74, far-from-UTC timezone) ----------------------------------------------------------------
insert into public.workspaces (id, name, timezone) values (
  'w74', 'Delete Perm Team',
  case when extract(hour from now() at time zone 'UTC') >= 10 then 'Pacific/Kiritimati' else 'Pacific/Pago_Pago' end
);

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date, phone, email, ibo_number, ltd_number, list_tier, rating, how_known) values
  ('l74',  'w74', 'Lena Leader',     'ibo',        null,  null,  app_private.workspace_today('w74') - 900, '555-7401', 'lena74@test',  'IBO-74-L', 'LTD-74-L', null, null, null),
  ('a74',  'w74', 'Alex Apprentice', 'apprentice', 'l74', null,  app_private.workspace_today('w74') - 100, '555-7402', 'alex74@test',  'IBO-74-A', 'LTD-74-A', null, null, null),
  ('b74',  'w74', 'Bea IBO',         'ibo',        'a74', null,  app_private.workspace_today('w74') - 500, '555-7403', 'bea74@test',   'IBO-74-B', 'LTD-74-B', null, null, null),
  ('x74',  'w74', 'Xavier Outsider', 'ibo',        null,  null,  app_private.workspace_today('w74') - 800, '555-7404', 'xav74@test',   'IBO-74-X', 'LTD-74-X', null, null, null),
  ('d74',  'w74', 'Dana Candidate',  'prospect',   'l74', 'l74', null,                                '555-7405', null,           null,       null,       'A',  'warm', 'Neighbor'),
  ('c74',  'w74', 'Chris Contact',   'contact',    'a74', 'a74', null,                                '555-7406', null,           null,       null,       'B',  'cold', 'Work'),
  ('p74',  'w74', 'Pat Prospect',    'prospect',   'a74', 'a74', null,                                '555-7407', 'pat74@test',   null,       null,       'A',  'hot',  'Gym'),
  ('u74',  'w74', 'Cora Customer',   'customer',   'a74', 'a74', null,                                '555-7408', 'cora74@test',  null,       null,       'A',  'hot',  'Coffee'),
  ('cx74', 'w74', 'Xena Contact',    'customer',   'x74', 'x74', null,                                '555-7409', null,           null,       null,       'C',  'cold', 'Market');

insert into auth.users (instance_id, id, aud, role, email)
select '00000000-0000-0000-0000-000000000000', pg_temp.login(n), 'authenticated', 'authenticated', 'u74-' || n || '@test'
  from generate_series(1, 5) n;

insert into public.members (workspace_id, person_id, user_id, role) values
  ('w74', 'l74', pg_temp.login(1), 'leader'),
  ('w74', 'a74', pg_temp.login(2), 'member'),
  ('w74', 'b74', pg_temp.login(3), 'member'),
  ('w74', 'x74', pg_temp.login(4), 'member'),
  ('w74', 'd74', pg_temp.login(5), 'member');

insert into public.feature_switches (workspace_id, feature, enabled) values ('w74', 'agents', true);

insert into public.agent_connections (id, user_id, person_id, workspace_id, label, key_hash, access, revoked_at, downline_write_until) values
  (pg_temp.conn(1), pg_temp.login(2), 'a74', 'w74', 'Alex Read',    pg_temp.hash('74-k1'), 'read',   null, null),
  (pg_temp.conn(2), pg_temp.login(2), 'a74', 'w74', 'Alex Write',   pg_temp.hash('74-k2'), 'write',  null, null),
  (pg_temp.conn(3), pg_temp.login(2), 'a74', 'w74', 'Alex Delete',  pg_temp.hash('74-k3'), 'delete', null, null),
  (pg_temp.conn(4), pg_temp.login(1), 'l74', 'w74', 'Lena Delete',  pg_temp.hash('74-k4'), 'delete', null, null),
  (pg_temp.conn(5), pg_temp.login(4), 'x74', 'w74', 'Xavier Delete',pg_temp.hash('74-k5'), 'delete', null, null),
  (pg_temp.conn(6), pg_temp.login(3), 'b74', 'w74', 'Bea Delete',   pg_temp.hash('74-k6'), 'delete', null, null),
  (pg_temp.conn(7), pg_temp.login(2), 'a74', 'w74', 'Alex Revoked', pg_temp.hash('74-k7'), 'delete', now() - interval '1 hour', null);

insert into public.agent_oauth_clients (client_id, client_name, redirect_uris) values
  ('crmoc_test74_abcdefghijklmnop', 'Test74 OAuth', array['https://claude.ai/api/mcp/auth_callback']);

insert into public.event_categories (id, workspace_id, name, icon, tone, allows_virtual, uses_tickets, uses_travel, counts_for_missed_followups, welcomes_customers, position) values
  ('cat74', 'w74', 'Team74 Workshop', 'calendar', 'neutral', true, false, false, true, true, 99);

insert into public.events (id, workspace_id, name, category_id, date, format, created_by) values
  ('ev74_a', 'w74', 'Alex Event', 'cat74', app_private.workspace_today('w74') + 5, 'in_person', 'a74'),
  ('ev74_l', 'w74', 'Lena Event', 'cat74', app_private.workspace_today('w74') + 6, 'virtual',   'l74');

insert into public.learning (id, workspace_id, person_id, kind, title, amount, unit, date) values
  ('lrn74_a', 'w74', 'a74', 'pages', 'Alex Book', 15, 'pages', app_private.workspace_today('w74')),
  ('lrn74_l', 'w74', 'l74', 'pages', 'Lena Book', 20, 'pages', app_private.workspace_today('w74'));

insert into public.contacts (id, workspace_id, person_id, by_id, date, note, source) values
  ('ci74_m',  'w74', 'p74', 'a74', app_private.workspace_today('w74'), 'Manual call', 'manual'),
  ('ci74_ev', 'w74', 'p74', 'a74', app_private.workspace_today('w74'), 'Event note',  'event'),
  ('ci74_mg', 'w74', 'p74', 'a74', app_private.workspace_today('w74'), 'Msg note',    'message');

insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id, created_by) values
  ('tsk74_a', 'w74', 'p74', 'Call Pat', 'a74', 'a74'),
  ('tsk74_n', 'w74', 'p74', 'With notif', 'b74', 'a74');

insert into public.card_notes (id, workspace_id, person_id, author_id, body) values
  ('nte74_a', 'w74', 'p74', 'a74', 'Alex wrote this'),
  ('nte74_l', 'w74', 'p74', 'l74', 'Lena wrote this');

insert into public.sales (id, workspace_id, customer_id, person_id, product, amount, pv, date) values
  ('sal74_u', 'w74', 'u74', 'a74', 'Initial Pack', 90, 30, app_private.workspace_today('w74'));

select pg_temp.pretend_connector_session();

-- ============================================================================================================
-- 1. A1: 3-tier access ('read' | 'write' | 'delete'), OAuth crm:delete, live RPC, whoami
-- ============================================================================================================
select pg_temp.as_ordinary(2); -- Alex
select is((public.create_agent_pairing('delete') ->> 'access'), 'delete', 'A1: create_agent_pairing supports delete');
select throws_ok($$select public.create_agent_pairing('admin')$$, '22023', null, 'A1: invalid pairing access rejected');
select is((public.create_agent_oauth_code('crmoc_test74_abcdefghijklmnop', 'https://claude.ai/api/mcp/auth_callback',
  'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM', 'S256', 'delete') ->> 'access'), 'delete',
  'A1: create_agent_oauth_code supports delete');

-- Candidates cannot manage connections or pairing
select pg_temp.as_ordinary(5); -- Dana candidate
select throws_ok($$select public.set_agent_connection_access(pg_temp.conn(1), 'delete')$$, '42501', null, 'A1: candidate cannot call set_agent_connection_access');
select throws_ok($$select public.set_agent_connection_downline_grant(pg_temp.conn(1), 60)$$, '42501', null, 'A4: candidate cannot call set_agent_connection_downline_grant');

-- Non-owner / revoked / invalid access checks on live RPC
select pg_temp.as_ordinary(1); -- Lena
select throws_ok($$select public.set_agent_connection_access(pg_temp.conn(1), 'write')$$, 'PT404', null, 'A1: non-owner cannot change Alex connection access');
select pg_temp.as_ordinary(2); -- Alex
select throws_ok($$select public.set_agent_connection_access(pg_temp.conn(7), 'write')$$, 'PT404', null, 'A1: cannot change revoked connection access');
select throws_ok($$select public.set_agent_connection_access(pg_temp.conn(1), 'super')$$, '22023', null, 'A1: invalid access level rejected on live RPC');

-- Live switch read -> write -> delete -> read
select is((public.set_agent_connection_access(pg_temp.conn(1), 'write') ->> 'access'), 'write', 'A1: live upgrade read -> write');
select pg_temp.as_connector(2, 1);
select is(public.agent_whoami() ->> 'access', 'write', 'A1: whoami reflects live upgrade to write');
select is(jsonb_array_length(public.agent_whoami() -> 'can'), 35, 'A1: write connection lists 35 read+write tools');
select throws_ok($$select public.agent_archive_contact('p74')$$, '42501', 'This connection does not have delete access',
  'A1: write connection still refused delete tools');

select pg_temp.as_ordinary(2);
select is((public.set_agent_connection_access(pg_temp.conn(1), 'delete') ->> 'access'), 'delete', 'A1: live upgrade write -> delete');
select pg_temp.as_connector(2, 1);
select is(jsonb_array_length(public.agent_whoami() -> 'can'), 45, 'A1: delete connection lists all 45 tools');

select pg_temp.as_ordinary(2);
select is((public.set_agent_connection_access(pg_temp.conn(1), 'read') ->> 'access'), 'read', 'A1: live downgrade delete -> read');
select pg_temp.as_connector(2, 1);
select is(jsonb_array_length(public.agent_whoami() -> 'can'), 16, 'A1: read connection lists 16 read-only tools');
select throws_ok($$select public.agent_add_prospect('Blocked')$$, '42501', 'this connection is read-only', 'A1: downgraded read connection refuses writes');
select throws_ok($$select public.agent_delete_sale('sal74_u')$$, '42501', 'This connection does not have delete access', 'A1: read connection refuses deletes');

-- ============================================================================================================
-- 2. A4: 4h-capped downline grant & upline_privacy subordination
-- ============================================================================================================
select pg_temp.as_postgres();
select throws_ok($$update public.agent_connections set downline_write_until = now() + interval '4 hours 10 seconds' where id = pg_temp.conn(4)$$,
  '22023', 'Downline grant cannot exceed 4 hours.', 'A4: DB trigger blocks >4h downline grant');

select pg_temp.as_ordinary(1); -- Lena
select throws_ok($$select public.set_agent_connection_downline_grant(pg_temp.conn(4), -1)$$, '22023', null, 'A4: negative minutes refused');
select throws_ok($$select public.set_agent_connection_downline_grant(pg_temp.conn(4), 241)$$, '22023', null, 'A4: 241 minutes refused (>4h max)');
select throws_ok($$select public.set_agent_connection_downline_grant(pg_temp.conn(3), 60)$$, 'PT404', null, 'A4: non-owner cannot grant downline access');

-- Default OFF: Lena's delete connection CANNOT mutate/archive/delete Alex's records
select pg_temp.as_connector(1, 4);
select is((public.agent_whoami() ->> 'downline_write_active')::boolean, false, 'A4: downline grant defaults OFF');
select throws_ok($$select public.agent_update_prospect('p74', '{"notes": "nope"}'::jsonb)$$, '42501',
  'Downline write permission is not active for this connection', 'A4: default OFF blocks downline update_prospect');
select throws_ok($$select public.agent_archive_contact('p74')$$, '42501',
  'Downline write permission is not active for this connection', 'A4: default OFF blocks downline archive_contact');
select throws_ok($$select public.agent_delete_card_task('tsk74_a')$$, '42501',
  'Downline write permission is not active for this connection', 'A4: default OFF blocks downline delete_card_task');
select throws_ok($$select public.agent_delete_check_in('ci74_m')$$, '42501',
  'Downline write permission is not active for this connection', 'A4: default OFF blocks downline delete_check_in');
select throws_ok($$select public.agent_log_sale('u74', 'Cross', 10, 5)$$, '42501',
  'Downline write permission is not active for this connection', 'A4: default OFF blocks downline log_sale');
select throws_ok($$select public.agent_delete_sale('sal74_u')$$, '42501',
  'Downline write permission is not active for this connection', 'A4: default OFF blocks downline delete_sale');

-- Lena CAN still manage her OWN records while downline grant is OFF
select ok(public.agent_update_my_profile('{"phone": "555-7499"}'::jsonb) ->> 'phone' = '555-7499',
  'A4: own profile update succeeds with downline grant OFF');

-- Expired downline_write_until ALSO refuses
select pg_temp.as_postgres();
update public.agent_connections set downline_write_until = now() - interval '1 second' where id = pg_temp.conn(4);
select pg_temp.as_connector(1, 4);
select is((public.agent_whoami() ->> 'downline_write_active')::boolean, false, 'A4: expired grant reads inactive');
select throws_ok($$select public.agent_update_prospect('p74', '{"notes": "expired"}'::jsonb)$$, '42501',
  'Downline write permission is not active for this connection', 'A4: expired grant refuses downline update');

-- Enable valid 240-min grant (4h): Lena can edit Alex's prospect while privacy is open
select pg_temp.as_ordinary(1);
select ok((public.set_agent_connection_downline_grant(pg_temp.conn(4), 240) ->> 'downline_write_until') is not null,
  'A4: 240-min (4h max) grant accepted');
select pg_temp.as_connector(1, 4);
select is((public.agent_whoami() ->> 'downline_write_active')::boolean, true, 'A4: active grant shows in whoami');
select is(public.agent_update_prospect('p74', '{"notes": "coach update"}'::jsonb) ->> 'notes', 'coach update',
  'A4: active grant permits downline update when privacy is edit');

-- Privacy subordination: Alex sets view/totals_only; Lena's active 4h grant + delete access MUST STILL BE REFUSED
select pg_temp.as_ordinary(2);
insert into public.upline_privacy (person_id, contacts_access, recruiting_access, sales_access)
values ('a74', 'view', 'view', 'totals_only')
on conflict (person_id) do update set contacts_access = 'view', recruiting_access = 'view', sales_access = 'totals_only';

select pg_temp.as_connector(1, 4);
select ok(public.agent_update_prospect('p74', '{"notes": "privacy block"}'::jsonb) ->> 'error' is not null,
  'A4: upline_privacy blocks downline update even under active 4h grant');
select ok(public.agent_archive_contact('p74') ->> 'error' is not null,
  'A4: upline_privacy blocks downline archive even under active 4h delete grant');
select ok(public.agent_delete_card_task('tsk74_a') ->> 'error' is not null,
  'A4: upline_privacy blocks downline delete_card_task even under active 4h grant');
select ok(public.agent_log_sale('u74', 'Privacy', 10, 5) ->> 'error' is not null,
  'A4: upline_privacy blocks downline log_sale even under active 4h grant');
select is((public.agent_list_sales(p_customer_id => 'u74') ->> 'total')::int, 0,
  'A4: sales_access totals_only hides Alex detailed sales from Lena list_sales');

-- Reset privacy & clear downline grant with 0 / null
select pg_temp.as_ordinary(2);
delete from public.upline_privacy where person_id = 'a74';
select pg_temp.as_ordinary(1);
select is((public.set_agent_connection_downline_grant(pg_temp.conn(4), 0) ->> 'downline_write_until'), null,
  'A4: 0 minutes clears downline grant');

-- ============================================================================================================
-- 3. A5 & F17: Reversible Contact Archive, Safety Floor, PV preservation, Unified Fields
-- ============================================================================================================
select pg_temp.as_connector(2, 3); -- Alex delete
select is(public.agent_get_person('p74') ->> 'list_tier', 'A', 'F17: get_person includes list_tier');
select is(public.agent_get_person('p74') ->> 'rating', 'hot', 'F17: get_person includes rating');
select is(public.agent_get_person('p74') ->> 'how_known', 'Gym', 'F17: get_person includes how_known');

-- Safety floor: never archive self, team members, or contacts with logins
select ok(public.agent_archive_contact('a74') ->> 'error' like '%yourself%', 'A5: refuses archiving self');
select ok(public.agent_archive_contact('b74') ->> 'error' like '%Registered team members%', 'A5: refuses archiving team member');
select pg_temp.as_connector(1, 4); -- Lena (Dana d74 is her prospect with a login in members)
select ok(public.agent_delete_contact('d74') ->> 'error' like '%account login%', 'A5: refuses archiving contact with account login');

-- Archive u74 (customer with sale sal74_u) & p74 (prospect with card tasks/check-in)
select pg_temp.as_connector(2, 3);
select ok((public.agent_archive_contact('u74') ->> 'archived_at') is not null, 'A5: archive_contact sets archived_at');
select is(pg_temp.q($$select count(*)::text from public.sales where id = 'sal74_u'$$), '1', 'A5: historical sale row preserved on archive');
select is(pg_temp.q($$select count(*)::text from public.people where id = 'u74'$$), '1', 'A5: people row preserved on archive');
select is((public.agent_list_customers() ->> 'total')::int, 0, 'F17: archived customer excluded from list_customers');
select is((public.agent_list_archived_contacts() ->> 'total')::int, 1, 'A5: archived customer appears in list_archived_contacts');

select ok((public.agent_delete_contact('p74') ->> 'archived_at') is not null, 'A5: delete_contact alias archives contact');
select is((public.agent_list_prospects() ->> 'total')::int, 0, 'F17: archived prospect excluded from list_prospects');
select ok(public.agent_get_card('p74') ->> 'error' is not null, 'F17: archived contact excluded from card_lookup');
select is((public.agent_whoami() ->> 'open_tasks')::int, 0, 'F17: archived contact open tasks excluded from whoami.open_tasks');

-- Restore u74 & p74
select is((public.agent_restore_contact('u74') ->> 'restored')::boolean, true, 'A5: restore_contact restores customer');
select is((public.agent_restore_contact('p74') ->> 'restored')::boolean, true, 'A5: restore_contact restores prospect');
select is((public.agent_list_customers() ->> 'total')::int, 1, 'A5: restored customer returns to list_customers');
select is((public.agent_list_archived_contacts() ->> 'total')::int, 0, 'A5: restored contacts leave list_archived_contacts');

-- ============================================================================================================
-- 4. A2 & A3: Full-parity CRUD, Delete boundaries, Dual-board undo, Zero secret leaks
-- ============================================================================================================
-- Task delete + inbox cleanup
select is((public.agent_delete_card_task('tsk74_n') ->> 'deleted')::boolean, true, 'A3: delete_card_task deletes task');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tsk74_n'$$), '0',
  'A3: delete_card_task cleans up task_assigned notification');

-- Card note delete: STRICTLY author-only (even with downline grant!)
select is((public.agent_delete_card_note('nte74_a') ->> 'deleted')::boolean, true, 'A3: author deletes own card note');
select ok(public.agent_delete_card_note('nte74_l') ->> 'error' like '%author%', 'A3: Alex cannot delete Lena note on Alex card');
select pg_temp.as_ordinary(1);
select ok((public.set_agent_connection_downline_grant(pg_temp.conn(4), 60) ->> 'downline_write_until') is not null, 'grant active for note/learning checks');
select pg_temp.as_connector(1, 4);
-- Re-add a note as Alex first? Use nte74_l (Lena owns it) vs add_card_note as Alex, check Lena cannot delete Alex's note
select pg_temp.as_connector(2, 3);
select ok((public.agent_add_card_note('p74', 'Alex second note') -> 'note' ->> 'id') is not null, 'Alex adds note');
select pg_temp.as_connector(1, 4);
select ok((select public.agent_delete_card_note(pg_temp.q($$select id from public.card_notes where body = 'Alex second note'$$)) ->> 'error') like '%author%',
  'A3: Lena with active 4h grant + delete access STILL cannot delete Alex card note (author-only RLS)');

-- Check-in delete: manual ONLY
select pg_temp.as_connector(2, 3);
select is((public.agent_delete_check_in('ci74_m') ->> 'deleted')::boolean, true, 'A3: deletes manual check-in');
select ok(public.agent_delete_check_in('ci74_ev') ->> 'error' like '%manual%', 'A3: refuses deleting event check-in');
select ok(public.agent_delete_check_in('ci74_mg') ->> 'error' like '%manual%', 'A3: refuses deleting message check-in');

-- Learning delete: own ONLY (even with 4h grant!)
select pg_temp.as_connector(1, 4);
select ok(public.agent_delete_learning('lrn74_a') ->> 'error' is not null, 'A3: upline with 4h grant cannot delete downline learning entry');
select pg_temp.as_connector(2, 3);
select is((public.agent_delete_learning('lrn74_a') ->> 'deleted')::boolean, true, 'A3: caller deletes own learning entry');

-- Sales CRUD
select is((public.agent_log_sale('u74', 'Starter Bundle', 150.5, 50) ->> 'pv')::numeric, 50::numeric, 'A2: log_sale creates sale');
select is((public.agent_list_sales(p_customer_id => 'u74') ->> 'total')::int, 2, 'A2: list_sales lists both sales');
select is((public.agent_update_sale('sal74_u', '{"pv": 35}'::jsonb) ->> 'pv')::numeric, 35::numeric, 'A2: update_sale updates pv');
select is((public.agent_delete_sale('sal74_u') ->> 'deleted')::boolean, true, 'A3: delete_sale deletes sale');
select ok(public.agent_log_sale('cx74', 'Cross', 10, 5) ->> 'error' is not null, 'A2: cross-line customer sale refused');

-- Events CRUD (organizer vs non-organizer/leader)
select ok((public.agent_create_event('Alex Meetup', app_private.workspace_today('w74') + 10, null, 'Room 1', 'cat74', 'in_person') ->> 'id') is not null,
  'A2: create_event creates event');
select is((public.agent_update_event('ev74_a', '{"notes": "Bring notebook"}'::jsonb) ->> 'notes'), 'Bring notebook',
  'A2: organizer updates own event');
select pg_temp.as_connector(3, 6); -- Bea (not organizer, not mod, not leader/deputy)
select ok(public.agent_update_event('ev74_a', '{"notes": "Hijack"}'::jsonb) ->> 'error' is not null,
  'A2: non-organizer non-leader member cannot update Alex event');
select ok(public.agent_delete_event('ev74_a') ->> 'error' is not null,
  'A3: non-organizer non-leader member cannot delete Alex event');
select pg_temp.as_connector(2, 3);
select is((public.agent_delete_event('ev74_a') ->> 'deleted')::boolean, true, 'A3: organizer deletes own event');

-- Dual-board customer move + revisit + 1h undo, and recruiting undo safety floor
select ok(jsonb_array_length(public.agent_list_customer_columns() -> 'columns') >= 4, 'A2: list_customer_columns returns columns');
select is((public.agent_move_customer_card('u74', 'not_now', app_private.workspace_today('w74') + 14, 'Follow up') -> 'column' ->> 'id'), 'not_now',
  'A2: move_customer_card moves to outcome column with revisit');
select is((select public.agent_undo_customer_move(
  pg_temp.q($$select id from public.customer_moves where entry_id = 'u74' order by moved_at desc limit 1$$)) ->> 'undone')::boolean, true,
  'A3: undo_customer_move reverts recent move');

-- Recruiting move undo refuses >1h old & never demotes registered member
select is((public.agent_move_pipeline_card('p74', 'not_now', app_private.workspace_today('w74') + 7, 'Wait') -> 'column' ->> 'id'), 'not_now',
  'A2: move_pipeline_card moves with revisit fields');
select pg_temp.as_postgres();
update public.pipeline_moves set moved_at = now() - interval '61 minutes' where person_id = 'p74';
select pg_temp.as_connector(2, 3);
select ok((select public.agent_undo_pipeline_move(
  pg_temp.q($$select id from public.pipeline_moves where person_id = 'p74' order by moved_at desc limit 1$$)) ->> 'error') like '%1 hour%',
  'A3: undo_pipeline_move refuses moves older than 1 hour');

-- Seed a recruiting move referencing registered team member b74 -> safety floor STILL refuses undoing
select pg_temp.as_postgres();
insert into public.pipeline_moves (id, workspace_id, person_id, milestone, from_column, to_column, moved_by, moved_at)
values ('pm_reg_74', 'w74', 'b74', 'registered', 'first_plan', 'registered', 'a74', now());
select pg_temp.as_connector(2, 3);
select ok(public.agent_undo_pipeline_move('pm_reg_74') ->> 'error' like '%Registered team member%',
  'A3 safety floor: undo_pipeline_move NEVER demotes registered team member');

-- Zero IBO#/LTD# leaks in audit table!
select pg_temp.as_postgres();
select is((select count(*)::int from public.agent_audit
            where (coalesce(arguments::text, '') || coalesce(result, '') || coalesce(old_values::text, '') || coalesce(new_values::text, '')) ~ '(IBO|LTD)-74-'),
  0, 'Safety floor: zero IBO#/LTD# values leaked into agent_audit');

select * from finish();
rollback;
